"""Tests for S3-compatible cloud sync and direct cloud restore."""

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from cryptography.fernet import Fernet

import syncer as syncer_mod
from cloud import CloudError, CloudSyncer, cloud_status
from config import ConfigManager
from manifest import ManifestDB
from syncer import LocalSyncer

from tests.fake_s3 import FakeS3Server

pytestmark = pytest.mark.skipif(
    not __import__("chunk_store").storage_available(),
    reason="Rust storage engine is not built",
)


def _set_secrets(monkeypatch, key: bytes | None, cloud_secret: str = "test-secret"):
    def fake_get_secret(username: str, env_var: str) -> str:
        if username == "encryption_key":
            return key.decode() if key else ""
        if username == "hkdf_salt":
            return "cloud-test-salt"
        if username == "cloud_secret_access_key":
            return cloud_secret
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get_secret))


@pytest.fixture()
def s3():
    server = FakeS3Server("test-bucket").start()
    yield server
    server.stop()


@pytest.fixture()
def env_factory(tmp_path, monkeypatch, s3):
    monkeypatch.setattr(syncer_mod, "AVG_CHUNK_BYTES", 4096)
    opened: list[ManifestDB] = []

    def _make(*, encryption: bool = True, dedup: bool = True) -> SimpleNamespace:
        root = tmp_path / f"env_{len(opened)}"
        root.mkdir()
        source = root / "source"
        source.mkdir()
        ssd = root / "ssd"
        ssd.mkdir()
        config_path = root / "config.yaml"
        key = Fernet.generate_key() if encryption else None
        _set_secrets(monkeypatch, key)
        config_data = {
            "ssd_path": str(ssd),
            "encryption": {"enabled": encryption},
            "schedule": {
                "time": "08:00", "timezone": "Europe/London",
                "max_job_minutes": 240, "retry_count": 3, "retry_delay_minutes": 30,
            },
            "performance": {"concurrency": 1, "max_file_size_gb": 5, "chunk_size_mb": 4},
            "backup": {
                "verify_checksums": True,
                "vss_enabled": False,
                "dedup_enabled": dedup,
                "compression_level": 3,
                "exclude_patterns": [],
            },
            "retention": {
                "daily_days": 0, "weekly_days": 0, "guard_days": 0,
                "immutable_days": 0, "auto_prune": False,
            },
            "cloud": {
                "enabled": True,
                "endpoint": s3.url,
                "region": "auto",
                "bucket": "test-bucket",
                "prefix": "ghostbackup",
                "access_key_id": "AKID",
                "path_style": True,
                "allow_http": True,
                "sync_after_backup": True,
            },
            "sources": [{"label": "Docs", "path": str(source), "enabled": True}],
        }
        config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
        cfg = ConfigManager(config_path=config_path)
        manifest = ManifestDB(root / "manifest.db")
        opened.append(manifest)
        syncer = LocalSyncer(cfg, manifest)
        return SimpleNamespace(
            root=root, source=source, ssd=ssd, config_path=config_path,
            cfg=cfg, manifest=manifest, syncer=syncer, key=key,
        )

    yield _make
    for manifest in opened:
        manifest.close()


def _backup(env, *, force_full: bool = True) -> tuple[int, list[dict], list[str]]:
    changed, skipped = env.syncer.scan_source(
        {"label": "Docs", "path": str(env.source)}, force_full=force_full
    )
    run_id = env.manifest.create_run(full_backup=True)
    assert run_id is not None
    paths = []
    for file_meta in changed:
        backup_path = env.syncer.copy_file(file_meta, run_id)
        env.manifest.record_file(
            run_id, file_meta, backup_path,
            key_fingerprint=env.syncer.key_fingerprint,
        )
        paths.append(backup_path)
    env.manifest.flush()
    started = str(env.manifest.get_run(run_id)["started_at"])
    env.manifest.finalize_run(run_id, {
        "started_at": started,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "status": "success",
        "files_transferred": len(changed),
        "files_skipped": skipped,
        "files_failed": 0,
        "bytes_transferred": sum(int(f["size"]) for f in changed),
    })
    return run_id, changed, paths


def _write_source(env, name: str, data: bytes) -> Path:
    path = env.source / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class TestCloudStatus:
    def test_status_reports_missing_settings_and_encryption(self, tmp_path, monkeypatch):
        _set_secrets(monkeypatch, None, cloud_secret="")
        cfg = ConfigManager(tmp_path / "config.yaml")
        status = cloud_status(cfg)
        assert status["engine_available"] is True
        assert status["configured"] is False
        assert status["available"] is False
        assert status["enabled"] is False
        assert "encryption" in status["reason"].lower()

    def test_status_ready_when_configured_and_encrypted(self, tmp_path, monkeypatch):
        _set_secrets(monkeypatch, Fernet.generate_key())
        cfg = ConfigManager(tmp_path / "config.yaml")
        cfg.update({
            "cloud_enabled": True,
            "cloud_bucket": "bucket",
            "cloud_access_key_id": "AKID",
            "cloud_region": "auto",
        })
        status = cloud_status(cfg)
        assert status["configured"] is True
        assert status["encryption_ok"] is True
        assert status["available"] is True
        assert status["ready"] is True
        assert status["reason"] == ""
        assert status["has_secret"] is True
        assert "test-secret" not in str(status)

    def test_config_rejects_http_without_allow_http(self, tmp_path, monkeypatch):
        _set_secrets(monkeypatch, Fernet.generate_key())
        cfg = ConfigManager(tmp_path / "config.yaml")
        with pytest.raises(ValueError, match="allow_http"):
            cfg.update({"cloud_endpoint": "http://127.0.0.1:9000"})
        with pytest.raises(ValueError, match="invalid path"):
            cfg.update({"cloud_prefix": "../escape"})
        cfg.update({"cloud_endpoint": "http://127.0.0.1:9000", "cloud_allow_http": True})
        assert cfg.cloud_endpoint == "http://127.0.0.1:9000"
        assert cfg.cloud_allow_http is True


class TestCloudSync:
    def test_sync_uploads_encrypted_objects_and_manifest(self, env_factory, s3):
        env = env_factory()
        _write_source(env, "client.txt", b"accounting data " * 900)
        _write_source(env, "nested/ledger.csv", b"date,amount\n2026-01-01,100\n" * 500)
        _backup(env)

        result = CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert result["uploaded_files"] == 2
        assert result["uploaded_chunks"] > 0
        assert result["uploaded_manifest"] is True
        assert result["deleted"] == 0

        keys = set(s3.objects)
        assert "ghostbackup/manifest/ghostbackup.db" in keys
        manifest_blob = s3.objects["ghostbackup/manifest/ghostbackup.db"]
        assert manifest_blob.startswith(b"GBENC1")
        assert not manifest_blob.startswith(b"SQLite format 3")
        assert any(k.startswith("ghostbackup/chunks/") for k in keys)
        assert any(k.startswith("ghostbackup/files/run_1/") for k in keys)
        # Every stored chunk/file object is encrypted, never raw source content.
        for key, blob in s3.objects.items():
            if key.startswith(("ghostbackup/chunks/", "ghostbackup/files/")):
                assert b"accounting data" not in blob

    def test_sync_streams_large_file_via_multipart_and_restores(
        self, env_factory, s3, tmp_path
    ):
        env = env_factory(dedup=False)
        data = os.urandom(9 * 1024 * 1024)
        _write_source(env, "large.bin", data)
        _backup(env)

        result = CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert result["uploaded_files"] == 1
        remote_key = next(
            key
            for key in s3.objects
            if key.startswith("ghostbackup/files/") and key.endswith(".bin")
        )
        assert len(s3.objects[remote_key]) > 8 * 1024 * 1024
        assert any(
            req["method"] == "POST" and "uploads" in req["path"]
            for req in s3.requests
        )
        assert s3.multipart == {}

        cloud = CloudSyncer(env.cfg, env.manifest, env.syncer)
        files = cloud.get_files(1)
        dest = tmp_path / "cloud-restore"
        restored = cloud.restore_files(files, str(dest))
        assert restored["restored"] == 1
        assert (dest / "large.bin").read_bytes() == data

    def test_sync_is_incremental_and_prunes_stale_objects(self, env_factory, s3):
        env = env_factory()
        _write_source(env, "client.txt", b"same content " * 1000)
        _write_source(env, "other.txt", b"other content " * 1000)
        _backup(env)
        first = CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert first["uploaded_files"] == 2

        # Second sync with no changes uploads only a fresh manifest snapshot.
        second = CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert second["uploaded_chunks"] == 0
        assert second["uploaded_files"] == 0
        assert second["uploaded_manifest"] is True
        assert second["deleted"] == 0

        # Remove one local backup file as prune would; with the lock off, cloud
        # sync drops it.
        env.cfg.update({"cloud_lock_days": 0})
        rows = env.manifest.get_files(1)
        removed_row = next(r for r in rows if r["name"] == "other.txt")
        Path(removed_row["backup_path"]).unlink()
        stale_key = f"files/run_1/{removed_row['id']}.json"
        assert f"ghostbackup/{stale_key}" in s3.objects
        third = CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert third["deleted"] >= 1
        assert third["locked_kept"] == 0
        assert f"ghostbackup/{stale_key}" not in s3.objects
        cloud = CloudSyncer(env.cfg, env.manifest, env.syncer)
        assert [f["name"] for f in cloud.get_files(1)] == ["client.txt"]

    def test_sync_keeps_deleted_object_until_lock_window_ends(self, env_factory, s3):
        import time

        env = env_factory()
        _write_source(env, "client.txt", b"same content " * 1000)
        _write_source(env, "other.txt", b"other content " * 1000)
        _backup(env)
        CloudSyncer(env.cfg, env.manifest, env.syncer).sync()

        rows = env.manifest.get_files(1)
        removed_row = next(r for r in rows if r["name"] == "other.txt")
        Path(removed_row["backup_path"]).unlink()
        stale_key = f"ghostbackup/files/run_1/{removed_row['id']}.json"
        assert stale_key in s3.objects

        locked = CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert locked["deleted"] == 0
        assert locked["locked_kept"] >= 1
        assert stale_key in s3.objects

        # Once the object is older than the 30-day lock, the next sync removes it.
        old = time.time() - 31 * 86400
        for key in list(s3.timestamps):
            if key.startswith("ghostbackup/"):
                s3.set_object_time(key, old)
        cleared = CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert cleared["deleted"] >= 1
        assert stale_key not in s3.objects

    def test_sync_requires_encryption(self, env_factory, s3):
        env = env_factory(encryption=False, dedup=False)
        _write_source(env, "client.txt", b"plain data")
        _backup(env)
        with pytest.raises(CloudError, match="encryption"):
            CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert s3.objects == {}

    def test_sync_rejects_file_encrypted_with_other_key(self, env_factory):
        env = env_factory()
        _write_source(env, "client.txt", b"data " * 100)
        _backup(env)
        # Simulate an old unencrypted legacy row in the manifest.
        env.manifest._conn.execute("UPDATE files SET key_fingerprint = NULL")
        env.manifest._conn.commit()
        with pytest.raises(CloudError, match="current key"):
            CloudSyncer(env.cfg, env.manifest, env.syncer).sync()

    def test_sync_disabled_raises(self, env_factory, s3):
        env = env_factory()
        _write_source(env, "client.txt", b"data")
        _backup(env)
        env.cfg.update({"cloud_enabled": False})
        with pytest.raises(CloudError, match="turned off"):
            CloudSyncer(env.cfg, env.manifest, env.syncer).sync()

    def test_cloud_backend_missing_manifest(self, env_factory):
        env = env_factory()
        cloud = CloudSyncer(env.cfg, env.manifest, env.syncer)
        with pytest.raises(CloudError, match="not found"):
            cloud.list_runs()

    def test_sync_blocked_when_ransomware_paused(self, env_factory, s3):
        env = env_factory()
        _write_source(env, "client.txt", b"data " * 100)
        _backup(env)
        env.manifest.set_security_state("ransomware_pause", {"paused": True})
        with pytest.raises(CloudError, match="paused"):
            CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert s3.objects == {}


class TestCloudRestore:
    @pytest.mark.skipif(sys.platform != "win32", reason="NTFS sparse extent detection is Windows-only")
    @pytest.mark.parametrize("dedup", [True, False])
    def test_restore_sparse_files_directly_from_cloud(self, env_factory, s3, tmp_path, dedup):
        from chunk_store import open_sparse_writer, sparse_available

        assert sparse_available()
        env = env_factory(dedup=dedup)
        size = 4 * 1024 * 1024
        blocks = [(0, b"start-data" * 100), (2 * 1024 * 1024, b"end-data" * 120)]
        source_file = env.source / "sparse.bin"
        writer = open_sparse_writer(str(source_file), size)
        if not writer.sparse:
            del writer
            pytest.skip("The test disk cannot create sparse files")
        for offset, data in blocks:
            writer.write(offset, data)
        writer.finish()
        del writer

        run_id, changed, _paths = _backup(env)
        assert changed[0]["xxhash"].startswith("sparse1:")
        CloudSyncer(env.cfg, env.manifest, env.syncer).sync()

        cloud = CloudSyncer(env.cfg, env.manifest, env.syncer)
        files = cloud.get_files(run_id)
        dest = tmp_path / "restore_sparse"
        result = cloud.restore_files(files, str(dest))
        assert result["restored"] == 1
        assert result["failed"] == 0
        restored = dest / "sparse.bin"
        assert restored.stat().st_size == size
        with open(restored, "rb") as handle:
            handle.seek(size // 4)
            assert handle.read(16) == b"\x00" * 16
            for offset, data in blocks:
                handle.seek(offset)
                assert handle.read(len(data)) == data

    def test_restore_chunked_files_directly_from_cloud(self, env_factory, s3, tmp_path):
        env = env_factory(dedup=True)
        _write_source(env, "client.txt", b"client data " * 1200)
        _write_source(env, "nested/ledger.csv", b"row,value\n1,2\n" * 800)
        _backup(env)
        CloudSyncer(env.cfg, env.manifest, env.syncer).sync()

        cloud = CloudSyncer(env.cfg, env.manifest, env.syncer)
        runs = cloud.list_runs(force=True)
        assert len(runs) == 1
        assert runs[0]["status"] == "success"
        assert "bytes_human" in runs[0] and "duration_human" in runs[0]
        run = cloud.get_run(1)
        assert run is not None
        assert run["files_transferred"] == 2
        assert isinstance(run["folder_summary"], dict)
        files = cloud.get_files(1)
        assert {f["name"] for f in files} == {"client.txt", "ledger.csv"}

        dest = tmp_path / "restore"
        result = cloud.restore_files(files, str(dest))
        assert result["restored"] == 2
        assert result["failed"] == 0
        assert (dest / "client.txt").read_bytes() == b"client data " * 1200
        assert (dest / "nested" / "ledger.csv").read_bytes() == b"row,value\n1,2\n" * 800

        # Existing destination files are skipped unless overwrite is requested.
        skipped = cloud.restore_files(files, str(dest))
        assert skipped["restored"] == 0
        assert skipped["skipped"] == 2
        (dest / "client.txt").write_bytes(b"old")
        overwritten = cloud.restore_files(files, str(dest), overwrite=True)
        assert overwritten["restored"] == 2
        assert (dest / "client.txt").read_bytes() == b"client data " * 1200

    def test_restore_legacy_whole_file_backups(self, env_factory, s3, tmp_path):
        env = env_factory(dedup=False)
        _write_source(env, "legacy.txt", b"legacy file content " * 500)
        _backup(env)
        CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        assert any(k.endswith(".bin") for k in s3.objects if k.startswith("ghostbackup/files/"))

        cloud = CloudSyncer(env.cfg, env.manifest, env.syncer)
        files = cloud.get_files(1)
        dest = tmp_path / "restore_legacy"
        result = cloud.restore_files(files, str(dest))
        assert result["restored"] == 1
        assert (dest / "legacy.txt").read_bytes() == b"legacy file content " * 500

    def test_restore_corrupt_chunk_fails_without_partial_file(self, env_factory, s3, tmp_path):
        env = env_factory()
        _write_source(env, "client.txt", b"client data " * 1200)
        _backup(env)
        CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        chunk_keys = [k for k in s3.objects if k.startswith("ghostbackup/chunks/")]
        assert chunk_keys
        good = s3.objects[chunk_keys[0]]
        s3.objects[chunk_keys[0]] = good[:-1] + bytes([good[-1] ^ 0xFF])

        cloud = CloudSyncer(env.cfg, env.manifest, env.syncer)
        dest = tmp_path / "corrupt"
        result = cloud.restore_files(cloud.get_files(1), str(dest))
        assert result["failed"] == 1
        assert result["restored"] == 0
        assert any("decrypt" in e["error"].lower() or "chunk" in e["error"].lower()
                   for e in result["errors"])
        assert not (dest / "client.txt").exists()
        assert not list(dest.rglob("*.ghostrestore"))

    def test_restore_requires_encryption_key(self, env_factory, s3, monkeypatch):
        env = env_factory()
        _write_source(env, "client.txt", b"client data")
        _backup(env)
        CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
        # Drop the encryption key from the process.
        _set_secrets(monkeypatch, None, cloud_secret="test-secret")
        cloud = CloudSyncer(env.cfg, env.manifest)
        with pytest.raises(CloudError, match="encryption"):
            cloud.get_files(1)
