"""API integration tests for cloud settings, sync and restore endpoints."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import api as api_module
import syncer as syncer_mod
from chunk_store import storage_available
from config import ConfigManager
from manifest import ManifestDB
from syncer import LocalSyncer

from tests.fake_s3 import FakeS3Server

pytestmark = pytest.mark.skipif(
    not storage_available(), reason="Rust storage engine is not built"
)


def _set_secrets(monkeypatch, key: bytes | None, cloud_secret: str = "test-secret"):
    def fake_get_secret(username: str, env_var: str) -> str:
        if username == "encryption_key":
            return key.decode() if key else ""
        if username == "hkdf_salt":
            return "cloud-api-test-salt"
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
def cloud_env(tmp_path, monkeypatch, s3):
    monkeypatch.setattr(syncer_mod, "AVG_CHUNK_BYTES", 4096)
    root = tmp_path / "env"
    root.mkdir()
    source = root / "source"
    source.mkdir()
    ssd = root / "ssd"
    ssd.mkdir()
    key = Fernet.generate_key()
    _set_secrets(monkeypatch, key)
    config_data = {
        "ssd_path": str(ssd),
        "encryption": {"enabled": True},
        "schedule": {
            "time": "08:00", "timezone": "Europe/London",
            "max_job_minutes": 240, "retry_count": 3, "retry_delay_minutes": 30,
        },
        "performance": {"concurrency": 1, "max_file_size_gb": 5, "chunk_size_mb": 4},
        "backup": {
            "verify_checksums": True, "vss_enabled": False,
            "dedup_enabled": True, "compression_level": 3, "exclude_patterns": [],
        },
        "retention": {
            "daily_days": 0, "weekly_days": 0, "guard_days": 0,
            "immutable_days": 0, "auto_prune": False,
        },
        "cloud": {
            "enabled": True, "endpoint": s3.url, "region": "auto",
            "bucket": "test-bucket", "prefix": "ghostbackup",
            "access_key_id": "AKID", "path_style": True,
            "allow_http": True, "sync_after_backup": True,
        },
        "sources": [{"label": "Docs", "path": str(source), "enabled": True}],
    }
    config_path = root / "config.yaml"
    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    cfg = ConfigManager(config_path=config_path)
    manifest = ManifestDB(root / "manifest.db")
    syncer = LocalSyncer(cfg, manifest)
    yield SimpleNamespace(
        root=root, source=source, ssd=ssd, cfg=cfg, manifest=manifest,
        syncer=syncer, s3=s3, key=key,
    )
    try:
        manifest.close()
    except Exception:
        pass


def _backup(env, force_full: bool = True) -> int:
    changed, skipped = env.syncer.scan_source(
        {"label": "Docs", "path": str(env.source)}, force_full=force_full
    )
    run_id = env.manifest.create_run(full_backup=force_full)
    assert run_id is not None
    for file_meta in changed:
        backup_path = env.syncer.copy_file(file_meta, run_id)
        env.manifest.record_file(
            run_id, file_meta, backup_path,
            key_fingerprint=env.syncer.key_fingerprint,
        )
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
    return run_id


def _backup_and_sync(env) -> int:
    (env.source / "client.txt").write_bytes(b"client data " * 800)
    nested = env.source / "nested"
    nested.mkdir()
    (nested / "ledger.csv").write_bytes(b"row,value\n1,2\n" * 400)
    run_id = _backup(env)
    from cloud import CloudSyncer
    CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
    return run_id


@pytest.fixture()
def client(cloud_env, monkeypatch):
    env = cloud_env
    monkeypatch.delenv("GHOSTBACKUP_API_TOKEN", raising=False)
    mock_reporter = MagicMock()
    mock_reporter.send_run_report = AsyncMock()
    mock_reporter.alert_and_notify = AsyncMock()
    mock_reporter.alerts.get_all.return_value = []
    mock_reporter.alerts.unread_count.return_value = 0
    mock_scheduler = MagicMock()
    mock_scheduler.is_running.return_value = True
    mock_scheduler.next_run_time.return_value = "08:00"
    mock_watcher = MagicMock()
    mock_watcher.is_running = False
    with (
        patch("api.ConfigManager", return_value=env.cfg),
        patch("api.ManifestDB", return_value=env.manifest),
        patch("api.Reporter", return_value=mock_reporter),
        patch("api.LocalSyncer", return_value=env.syncer),
        patch("api.BackupScheduler", return_value=mock_scheduler),
        patch("api.FileWatcher", return_value=mock_watcher),
        patch("api._startup_spot_check", new=AsyncMock()),
    ):
        api_module._limiter.reset()
        api_module._cloud_state.update({
            "syncing": False, "started_at": None, "last_sync": None,
            "last_result": None, "last_error": None,
        })
        api_module._offline_state.update({
            "copying": False, "started_at": None, "last_copy": None,
            "last_result": None, "last_error": None,
        })
        api_module._restore_active = False
        with TestClient(api_module.app, raise_server_exceptions=True) as c:
            c._api = api_module
            c.env = env
            yield c


class TestCloudStatusAndSettings:
    def test_status_shows_config_without_secret(self, client):
        r = client.get("/cloud/status")
        assert r.status_code == 200
        data = r.json()
        assert data["enabled"] is True
        assert data["configured"] is True
        assert data["available"] is True
        assert data["encryption_ok"] is True
        assert data["has_secret"] is True
        assert data["bucket"] == "test-bucket"
        assert data["syncing"] is False
        assert "test-secret" not in r.text

    def test_patch_settings_saves_secret_and_config(self, client, monkeypatch):
        saved = {}
        monkeypatch.setattr(
            ConfigManager, "save_secret",
            staticmethod(lambda name, value: saved.update({name: value}) or True),
        )
        r = client.patch("/settings/cloud", json={
            "prefix": "firm-backups",
            "sync_after_backup": False,
            "secret_access_key": "new-secret-key",
        })
        assert r.status_code == 200
        body = r.json()
        assert body["cloud"]["prefix"] == "firm-backups"
        assert body["cloud"]["sync_after_backup"] is False
        assert saved == {"cloud_secret_access_key": "new-secret-key"}
        assert "new-secret-key" not in r.text
        assert client.env.cfg.cloud_prefix == "firm-backups"

    def test_patch_settings_rejects_invalid_endpoint(self, client):
        r = client.patch("/settings/cloud", json={"endpoint": "ftp://bad"})
        assert r.status_code == 400

    def test_patch_settings_saves_lock_days(self, client):
        r = client.patch("/settings/cloud", json={"lock_days": 45})
        assert r.status_code == 200
        assert r.json()["cloud"]["lock_days"] == 45
        assert client.env.cfg.cloud_lock_days == 45
        bad = client.patch("/settings/cloud", json={"lock_days": -1})
        assert bad.status_code == 400
        too_big = client.patch("/settings/cloud", json={"lock_days": 4000})
        assert too_big.status_code == 400

    def test_patch_settings_reports_keyring_failure(self, client, monkeypatch):
        monkeypatch.setattr(ConfigManager, "save_secret", staticmethod(lambda n, v: False))
        r = client.patch("/settings/cloud", json={"secret_access_key": "abc"})
        assert r.status_code == 400
        assert "GHOSTBACKUP_CLOUD_SECRET_ACCESS_KEY" in r.json()["detail"]

    def test_test_connection_ok(self, client):
        r = client.post("/cloud/test")
        assert r.status_code == 200
        assert r.json()["ok"] is True
        assert any(req["method"] == "GET" for req in client.env.s3.requests)

    def test_test_connection_failure_returns_400(self, client):
        client.env.cfg.update({"cloud_endpoint": "http://127.0.0.1:1"})
        r = client.post("/cloud/test")
        assert r.status_code == 400


class TestCloudSyncEndpoints:
    def test_manual_sync_runs_and_updates_status(self, client):
        env = client.env
        (env.source / "client.txt").write_bytes(b"data " * 500)
        _backup(env)
        r = client.post("/cloud/sync")
        assert r.status_code == 200
        assert r.json()["syncing"] is True
        status = client.get("/cloud/status").json()
        assert status["syncing"] is False
        assert status["last_error"] is None
        assert status["last_sync"] is not None
        assert status["last_result"]["uploaded_files"] == 1
        assert "ghostbackup/manifest/ghostbackup.db" in env.s3.objects

    def test_sync_when_disabled_returns_400(self, client):
        client.env.cfg.update({"cloud_enabled": False})
        r = client.post("/cloud/sync")
        assert r.status_code == 400
        assert "turned off" in r.json()["detail"].lower()

    def test_sync_while_running_returns_409(self, client):
        with client._api._cloud_state_lock:
            client._api._cloud_state["syncing"] = True
        r = client.post("/cloud/sync")
        assert r.status_code == 409


class TestCloudRestoreEndpoints:
    def test_list_runs_details_and_files(self, client):
        run_id = _backup_and_sync(client.env)
        r = client.get("/cloud/runs")
        assert r.status_code == 200
        runs = r.json()
        assert any(run["id"] == run_id for run in runs)

        detail = client.get(f"/cloud/runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["files_transferred"] == 2

        files = client.get(f"/cloud/runs/{run_id}/files")
        assert files.status_code == 200
        assert {f["name"] for f in files.json()} == {"client.txt", "ledger.csv"}

        filtered = client.get(f"/cloud/runs/{run_id}/files?library=Docs")
        assert filtered.status_code == 200
        assert len(filtered.json()) == 2

        missing = client.get("/cloud/runs/9999")
        assert missing.status_code == 404

    def test_list_runs_without_cloud_manifest_returns_400(self, client):
        r = client.get("/cloud/runs")
        assert r.status_code == 400
        assert "not found" in r.json()["detail"].lower()

    def test_restore_dry_run_preview(self, client, tmp_path):
        run_id = _backup_and_sync(client.env)
        dest = tmp_path / "restore"
        r = client.post("/cloud/restore", json={
            "run_id": run_id, "destination": str(dest), "dry_run": True,
        })
        assert r.status_code == 200
        data = r.json()
        assert data["dry_run"] is True
        assert data["files_to_restore"] == 2
        assert data["existing_files"] == 0
        assert {f["name"] for f in data["files"]} == {"client.txt", "ledger.csv"}

    def test_restore_writes_files_from_cloud(self, client, tmp_path):
        run_id = _backup_and_sync(client.env)
        dest = tmp_path / "restore"
        r = client.post("/cloud/restore", json={
            "run_id": run_id, "destination": str(dest), "dry_run": False,
        })
        assert r.status_code == 200
        data = r.json()
        assert data["files_count"] == 2
        assert data["files_failed"] == 0
        assert "Cloud restore complete" in data["message"]
        assert (dest / "client.txt").read_bytes() == b"client data " * 800
        assert (dest / "nested" / "ledger.csv").read_bytes() == b"row,value\n1,2\n" * 400

    def test_incremental_restore_includes_unchanged_files(self, client, tmp_path):
        env = client.env
        run_1 = _backup_and_sync(env)
        (env.source / "client.txt").write_bytes(b"updated client " * 300)
        run_2 = _backup(env, force_full=False)
        assert run_2 > run_1
        from cloud import CloudSyncer
        CloudSyncer(env.cfg, env.manifest, env.syncer).sync()

        detail = client.get(f"/cloud/runs/{run_2}")
        assert detail.status_code == 200
        assert detail.json()["full_backup"] == 0
        assert detail.json()["snapshot_summary"]["Docs"]["files_transferred"] == 2

        files = client.get(f"/cloud/runs/{run_2}/files")
        assert files.status_code == 200
        assert {f["name"] for f in files.json()} == {"client.txt", "ledger.csv"}
        changed = client.get(f"/cloud/runs/{run_2}/files?mode=changed")
        assert changed.status_code == 200
        assert [f["name"] for f in changed.json()] == ["client.txt"]

        dest = tmp_path / "restore-inc"
        r = client.post("/cloud/restore", json={
            "run_id": run_2, "destination": str(dest), "dry_run": False,
        })
        assert r.status_code == 200
        assert r.json()["files_count"] == 2
        assert (dest / "client.txt").read_bytes() == b"updated client " * 300
        assert (dest / "nested" / "ledger.csv").read_bytes() == b"row,value\n1,2\n" * 400

        changed_dest = tmp_path / "restore-changed"
        r_changed = client.post("/cloud/restore", json={
            "run_id": run_2, "destination": str(changed_dest), "dry_run": False,
            "mode": "changed",
        })
        assert r_changed.status_code == 200
        assert r_changed.json()["files_count"] == 1
        assert (changed_dest / "client.txt").exists()
        assert not (changed_dest / "nested" / "ledger.csv").exists()

    def test_restore_validates_destination_and_missing_run(self, client, tmp_path):
        run_id = _backup_and_sync(client.env)
        bad = client.post("/cloud/restore", json={
            "run_id": run_id, "destination": "relative/../up", "dry_run": True,
        })
        assert bad.status_code in (400, 422)
        missing = client.post("/cloud/restore", json={
            "run_id": 9999, "destination": str(tmp_path / "x"), "dry_run": True,
        })
        assert missing.status_code == 404

    def test_dashboard_includes_cloud_protection(self, client):
        r = client.get("/dashboard")
        assert r.status_code == 200
        cloud = r.json()["protection"]["cloud"]
        assert cloud["enabled"] is True
        assert cloud["bucket"] == "test-bucket"
        assert cloud["encryption_required"] is True


class TestAutoCloudSync:
    def test_auto_sync_after_successful_backup(self, cloud_env, monkeypatch):
        env = cloud_env
        (env.source / "client.txt").write_bytes(b"auto sync data " * 400)
        mock_reporter = MagicMock()
        mock_reporter.send_run_report = AsyncMock()
        mock_reporter.alert_and_notify = AsyncMock()
        mock_reporter.send_circuit_breaker_alert = AsyncMock()
        mock_scheduler = MagicMock()
        api_module._active_run = None
        api_module._cloud_state.update({
            "syncing": False, "started_at": None, "last_sync": None,
            "last_result": None, "last_error": None,
        })
        monkeypatch.setattr(api_module, "_backup_manifest_to_ssd", AsyncMock())
        monkeypatch.setattr(api_module, "_retry_locked_files", AsyncMock())
        asyncio.run(api_module.run_backup_job(
            full=True, sources=None, cfg=env.cfg, manifest=env.manifest,
            reporter=mock_reporter, syncer=env.syncer, scheduler=mock_scheduler,
        ))
        assert "ghostbackup/manifest/ghostbackup.db" in env.s3.objects
        assert api_module._cloud_state["last_sync"] is not None
        assert api_module._cloud_state["last_error"] is None
        assert api_module._cloud_state["last_result"]["uploaded_files"] == 1
        mock_reporter.send_run_report.assert_awaited_once()

    def test_auto_sync_skipped_when_sync_after_backup_off(self, cloud_env, monkeypatch):
        env = cloud_env
        env.cfg.update({"cloud_sync_after_backup": False})
        (env.source / "client.txt").write_bytes(b"data " * 100)
        mock_reporter = MagicMock()
        mock_reporter.send_run_report = AsyncMock()
        mock_reporter.alert_and_notify = AsyncMock()
        mock_reporter.send_circuit_breaker_alert = AsyncMock()
        api_module._active_run = None
        monkeypatch.setattr(api_module, "_backup_manifest_to_ssd", AsyncMock())
        monkeypatch.setattr(api_module, "_retry_locked_files", AsyncMock())
        asyncio.run(api_module.run_backup_job(
            full=True, sources=None, cfg=env.cfg, manifest=env.manifest,
            reporter=mock_reporter, syncer=env.syncer, scheduler=MagicMock(),
        ))
        assert env.s3.objects == {}
