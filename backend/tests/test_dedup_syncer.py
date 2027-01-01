"""Integration tests for deduplicated, zstd-compressed backups."""

import hashlib
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from cryptography.fernet import Fernet

import syncer as syncer_mod
from chunk_store import chunk_rel_path, storage_available
from config import ConfigManager
from manifest import ManifestDB
from syncer import LocalSyncer

pytestmark = pytest.mark.skipif(
    not storage_available(), reason="Rust storage engine is not built"
)


def _data(size: int, seed: int = 1) -> bytes:
    return random.Random(seed).randbytes(size)


def _set_secret(monkeypatch, key: bytes | None) -> None:
    def fake_get_secret(username: str, env_var: str) -> str:
        if username == "encryption_key":
            return key.decode() if key else ""
        if username == "hkdf_salt":
            return "dedup-test-salt"
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get_secret))


@pytest.fixture()
def env_factory(tmp_path, monkeypatch):
    monkeypatch.setattr(syncer_mod, "AVG_CHUNK_BYTES", 4096)
    opened: list[ManifestDB] = []

    def _make(
        *,
        encryption: bool = False,
        dedup: bool = True,
        compression_level: int = 3,
        secondary: bool = False,
    ) -> SimpleNamespace:
        root = tmp_path / f"env_{len(opened)}"
        root.mkdir()
        source = root / "source"
        source.mkdir()
        ssd = root / "ssd"
        ssd.mkdir()
        mirror = root / "mirror"
        mirror.mkdir() if secondary else None
        config_path = root / "config.yaml"
        key = Fernet.generate_key() if encryption else None
        _set_secret(monkeypatch, key)
        config_data = {
            "ssd_path": str(ssd),
            "secondary_ssd_path": str(mirror) if secondary else "",
            "encryption": {"enabled": encryption},
            "schedule": {
                "time": "08:00", "timezone": "Europe/London",
                "max_job_minutes": 240, "retry_count": 3, "retry_delay_minutes": 30,
            },
            "performance": {
                "concurrency": 1, "max_file_size_gb": 5, "chunk_size_mb": 4,
            },
            "backup": {
                "verify_checksums": True,
                "dedup_enabled": dedup,
                "compression_level": compression_level,
                "exclude_patterns": [],
            },
            "retention": {
                "daily_days": 0, "weekly_days": 0, "guard_days": 0,
                "immutable_days": 0, "auto_prune": False,
            },
            "sources": [{"label": "Docs", "path": str(source), "enabled": True}],
        }
        config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
        cfg = ConfigManager(config_path=config_path)
        manifest = ManifestDB(root / "manifest.db")
        opened.append(manifest)
        syncer = LocalSyncer(cfg, manifest)
        return SimpleNamespace(
            root=root, source=source, ssd=ssd, mirror=mirror,
            config_path=config_path, cfg=cfg, manifest=manifest,
            syncer=syncer, key=key,
        )

    yield _make
    for manifest in opened:
        manifest.close()


def _backup(env, *, force_full: bool = True, label: str = "Docs"):
    changed, skipped = env.syncer.scan_source(
        {"label": label, "path": str(env.source)}, force_full=force_full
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
    return run_id, changed, paths, skipped


def _chunk_files(root: Path) -> list[Path]:
    base = root / ".ghostbackup" / "chunks"
    return list(base.rglob("*.gbc")) if base.exists() else []


def _restore_row(env, row: dict, dest: Path, *, overwrite: bool = True) -> dict:
    return env.syncer.restore_files([row], str(dest), overwrite=overwrite)


class TestChunkedBackup:
    def test_copy_restore_and_verify(self, env_factory):
        env = env_factory()
        data = _data(120_000, 2)
        (env.source / "report.bin").write_bytes(data)
        run_id, changed, paths, _ = _backup(env)

        assert changed[0]["storage_format"] == "chunked"
        recipe_path = Path(paths[0])
        assert recipe_path.exists()
        recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
        assert recipe["format"] == "gbchunk1"
        assert recipe["size"] == len(data)
        assert len(recipe["chunks"]) > 1
        assert len(_chunk_files(env.ssd)) == len(set(c["hash"] for c in recipe["chunks"]))

        rows = env.manifest.get_files(run_id)
        assert rows[0]["storage_format"] == "chunked"
        assert env.manifest.get_chunk(
            recipe["chunks"][0]["hash"], recipe["chunks"][0]["key_fingerprint"]
        ) is not None

        dest = env.root / "restored"
        result = _restore_row(env, rows[0], dest)
        assert result["restored"] == 1
        assert (dest / "report.bin").read_bytes() == data

        verify = env.syncer.verify_files(rows)
        assert verify == {"verified": 1, "failed": 0, "missing": 0, "errors": []}
        verify_all = env.syncer.verify_backups()
        assert verify_all["verified"] == 1
        assert verify_all["failed"] == 0 and verify_all["missing"] == 0

    def test_empty_and_small_files(self, env_factory):
        env = env_factory()
        (env.source / "empty.bin").write_bytes(b"")
        (env.source / "small.txt").write_bytes(b"hello accounting")
        run_id, changed, _, _ = _backup(env)
        assert len(changed) == 2
        rows = env.manifest.get_files(run_id)
        dest = env.root / "restored"
        result = env.syncer.restore_files(rows, str(dest))
        assert result["restored"] == 2
        assert (dest / "empty.bin").read_bytes() == b""
        assert (dest / "small.txt").read_bytes() == b"hello accounting"
        assert env.syncer.verify_files(rows)["verified"] == 2
        empty_recipe = json.loads(
            (Path(rows[0]["backup_path"] if rows[0]["name"] == "empty.bin" else rows[1]["backup_path"])).read_text()
        )
        assert empty_recipe["chunks"] == []

    def test_dedup_across_files_and_changed_versions(self, env_factory):
        env = env_factory()
        shared = _data(90_000, 3)
        (env.source / "a.bin").write_bytes(shared)
        (env.source / "b.bin").write_bytes(shared)
        run1, changed1, _, _ = _backup(env)
        refs1 = [c["hash"] for fm in changed1 for c in fm["chunks"]]
        unique1 = set(refs1)
        assert len(refs1) == 2 * len(unique1)
        assert len(_chunk_files(env.ssd)) == len(unique1)
        files_after_run1 = len(_chunk_files(env.ssd))

        modified = bytearray(shared)
        modified[len(modified) // 2] ^= 0xFF
        (env.source / "a.bin").write_bytes(bytes(modified))
        run2, changed2, _, _ = _backup(env, force_full=False)
        assert len(changed2) == 1
        assert changed2[0]["name"] == "a.bin"
        files_after_run2 = len(_chunk_files(env.ssd))
        assert files_after_run1 < files_after_run2 < files_after_run1 + len(changed2[0]["chunks"])
        new_unique = {c["hash"] for c in changed2[0]["chunks"]}
        assert new_unique != unique1
        assert new_unique & unique1, "most chunks must be reused"
        assert files_after_run2 == len(unique1 | new_unique)

        rows1 = {r["name"]: r for r in env.manifest.get_files(run1)}
        rows2 = {r["name"]: r for r in env.manifest.get_files(run2)}
        dest1 = env.root / "r1"
        assert _restore_row(env, rows1["a.bin"], dest1)["restored"] == 1
        assert (dest1 / "a.bin").read_bytes() == shared
        dest2 = env.root / "r2"
        assert _restore_row(env, rows2["a.bin"], dest2)["restored"] == 1
        assert (dest2 / "a.bin").read_bytes() == bytes(modified)
        assert _restore_row(env, rows1["b.bin"], dest2)["restored"] == 1
        assert (dest2 / "b.bin").read_bytes() == shared
        assert env.syncer.verify_files([rows2["a.bin"], rows1["b.bin"]])["verified"] == 2

    def test_secondary_mirror_and_restore_fallback(self, env_factory):
        env = env_factory(secondary=True)
        data = _data(70_000, 4)
        (env.source / "invoice.bin").write_bytes(data)
        run_id, changed, paths, _ = _backup(env)
        rows = env.manifest.get_files(run_id)
        secondary_recipe = Path(str(rows[0]["secondary_path"]))
        assert secondary_recipe.exists()
        assert Path(paths[0]).exists()
        chunks = changed[0]["chunks"]
        for entry in chunks:
            rel = chunk_rel_path(entry["hash"], entry["key_fingerprint"])
            assert (env.ssd / rel).exists()
            assert (env.mirror / rel).exists()
        verify = env.syncer.verify_files(rows)
        assert verify["verified"] == 2
        assert verify["failed"] == 0 and verify["missing"] == 0

        first_rel = chunk_rel_path(chunks[0]["hash"], chunks[0]["key_fingerprint"])
        (env.ssd / first_rel).unlink()
        verify_missing = env.syncer.verify_files(rows)
        assert verify_missing["verified"] == 1
        assert verify_missing["missing"] == 1
        dest = env.root / "restored"
        result = _restore_row(env, rows[0], dest)
        assert result["restored"] == 1
        assert (dest / "invoice.bin").read_bytes() == data

        (env.mirror / first_rel).unlink()
        dest2 = env.root / "restored2"
        result2 = _restore_row(env, rows[0], dest2)
        assert result2["failed"] == 1 and result2["restored"] == 0

    def test_encryption_and_key_mismatch(self, env_factory, monkeypatch):
        env = env_factory(encryption=True)
        data = b"SECRET-ACCOUNTING-MARKER " * 2000
        (env.source / "secret.txt").write_bytes(data)
        run_id, changed, paths, _ = _backup(env)
        rows = env.manifest.get_files(run_id)
        fp = env.syncer.key_fingerprint
        assert fp is not None
        for entry in changed[0]["chunks"]:
            path = env.ssd / chunk_rel_path(entry["hash"], entry["key_fingerprint"])
            assert path.exists()
            assert entry["key_fingerprint"] == fp
            assert b"SECRET-ACCOUNTING-MARKER" not in path.read_bytes()
        recipe_bytes = Path(paths[0]).read_bytes()
        assert b"SECRET-ACCOUNTING-MARKER" not in recipe_bytes
        assert json.loads(recipe_bytes)["format"] == "gbchunk1"

        dest = env.root / "restored"
        assert _restore_row(env, rows[0], dest)["restored"] == 1
        assert (dest / "secret.txt").read_bytes() == data
        assert env.syncer.verify_files(rows)["verified"] == 1

        new_key = Fernet.generate_key()
        _set_secret(monkeypatch, new_key)
        new_syncer = LocalSyncer(env.cfg, env.manifest)
        result = new_syncer.restore_files(rows, str(env.root / "restored2"))
        assert result["failed"] == 1
        assert result["restored"] == 0
        verify = new_syncer.verify_files(rows)
        assert verify["failed"] == 1

    def test_legacy_backup_stays_restorable_next_to_chunked(self, env_factory):
        env = env_factory(encryption=True, dedup=False)
        original = b"first version data" * 50
        (env.source / "file.bin").write_bytes(original)
        run1, changed1, paths1, _ = _backup(env)
        assert changed1[0].get("storage_format") in (None, "file")
        assert Path(paths1[0]).read_bytes()[:6] == b"GBENC1"
        rows1 = env.manifest.get_files(run1)
        assert rows1[0]["storage_format"] == "file"

        env.cfg.update({"dedup_enabled": True})
        assert env.cfg.dedup_enabled is True
        new_syncer = LocalSyncer(env.cfg, env.manifest)
        env.syncer = new_syncer
        updated = bytearray(original)
        updated[-1] ^= 0xFF
        (env.source / "file.bin").write_bytes(bytes(updated))
        run2, changed2, paths2, _ = _backup(env)
        assert changed2[0]["storage_format"] == "chunked"
        assert json.loads(Path(paths2[0]).read_text())["format"] == "gbchunk1"
        rows2 = env.manifest.get_files(run2)

        dest1 = env.root / "legacy_restore"
        assert _restore_row(env, rows1[0], dest1)["restored"] == 1
        assert (dest1 / "file.bin").read_bytes() == original
        dest2 = env.root / "chunked_restore"
        assert _restore_row(env, rows2[0], dest2)["restored"] == 1
        assert (dest2 / "file.bin").read_bytes() == bytes(updated)
        verify = env.syncer.verify_files(rows1 + rows2)
        assert verify["verified"] == 2
        assert verify["failed"] == 0 and verify["missing"] == 0

    def test_storage_missing_falls_back_to_legacy(self, env_factory, monkeypatch, caplog):
        env = env_factory()
        (env.source / "file.bin").write_bytes(b"plain legacy data" * 20)
        monkeypatch.setattr(syncer_mod, "storage_available", lambda: False)
        run_id, changed, paths, _ = _backup(env)
        assert "storage engine is not built" in caplog.text
        assert changed[0].get("storage_format") in (None, "file")
        assert Path(paths[0]).exists()
        assert not (Path(paths[0]).read_bytes().startswith(b"{"))

    def test_shadow_path_is_read_not_live_file(self, env_factory, monkeypatch):
        env = env_factory()
        original = b"LIVE" * 200
        snapshot = b"SNAP" * 200
        live_path = env.source / "open.dat"
        live_path.write_bytes(original)
        snap_path = env.root / "snapshot" / "open.dat"
        snap_path.parent.mkdir()
        snap_path.write_bytes(snapshot)
        monkeypatch.setattr(env.syncer, "_read_path", lambda p: snap_path)
        file_meta = {
            "source_label": "Docs",
            "name": "open.dat",
            "original_path": str(live_path),
            "rel_path": "open.dat",
            "size": len(snapshot),
            "mtime": 1700000000.0,
            "xxhash": hashlib.sha256(b"").hexdigest(),  # replaced below
        }
        import xxhash
        file_meta["xxhash"] = xxhash.xxh64(snapshot).hexdigest()
        run_id = env.manifest.create_run(full_backup=True)
        assert run_id is not None
        bp = env.syncer.copy_file(file_meta, run_id)
        env.manifest.record_file(run_id, file_meta, bp)
        env.manifest.flush()
        rows = env.manifest.get_files(run_id)
        dest = env.root / "restored"
        result = env.syncer.restore_files(rows, str(dest))
        assert result["restored"] == 1
        assert (dest / "open.dat").read_bytes() == snapshot
        assert live_path.read_bytes() == original

    def test_source_changed_after_scan_fails(self, env_factory):
        env = env_factory()
        path = env.source / "changing.bin"
        path.write_bytes(b"AAAA" * 1000)
        changed, _ = env.syncer.scan_source(
            {"label": "Docs", "path": str(env.source)}, force_full=True
        )
        run_id = env.manifest.create_run(full_backup=True)
        assert run_id is not None
        path.write_bytes(b"BBBBBB" * 2000)
        with pytest.raises(RuntimeError, match="Source file changed"):
            env.syncer.copy_file(changed[0], run_id)

        changed, _ = env.syncer.scan_source(
            {"label": "Docs", "path": str(env.source)}, force_full=True
        )
        path.write_bytes(b"CCCC" * 1000)
        with pytest.raises(RuntimeError, match="Source file changed"):
            env.syncer.copy_file(changed[0], run_id)


class TestChunkedFailureModes:
    def test_restore_failures(self, env_factory):
        env = env_factory()
        data = _data(40_000, 5)
        (env.source / "doc.bin").write_bytes(data)
        run_id, changed, paths, _ = _backup(env)
        rows = env.manifest.get_files(run_id)
        recipe_path = Path(paths[0])
        recipe = json.loads(recipe_path.read_text())

        first_chunk = recipe["chunks"][0]
        chunk_path = env.ssd / chunk_rel_path(first_chunk["hash"], first_chunk["key_fingerprint"])
        chunk_path.unlink()
        result = _restore_row(env, rows[0], env.root / "r1")
        assert result["failed"] == 1 and result["restored"] == 0
        assert any("missing" in e["error"].lower() for e in result["errors"])

        bad_recipe = env.root / "bad_recipe"
        bad_recipe.write_text("not json", encoding="utf-8")
        row_bad_recipe = dict(rows[0], backup_path=str(bad_recipe))
        result = _restore_row(env, row_bad_recipe, env.root / "r2")
        assert result["failed"] == 1

        recipe_path.unlink()
        result = _restore_row(env, rows[0], env.root / "r3")
        assert result["failed"] == 1
        assert "not found" in result["errors"][0]["error"].lower()

    def test_verify_corrupt_and_missing(self, env_factory):
        env = env_factory()
        data = _data(50_000, 6)
        (env.source / "doc.bin").write_bytes(data)
        run_id, changed, paths, _ = _backup(env)
        rows = env.manifest.get_files(run_id)
        recipe = json.loads(Path(paths[0]).read_text())
        first_chunk = recipe["chunks"][0]
        chunk_path = env.ssd / chunk_rel_path(first_chunk["hash"], first_chunk["key_fingerprint"])

        blob = bytearray(chunk_path.read_bytes())
        blob[-1] ^= 0xFF
        chunk_path.write_bytes(bytes(blob))
        verify = env.syncer.verify_files(rows)
        assert verify["failed"] == 1
        verify_all = env.syncer.verify_backups()
        assert verify_all["failed"] == 1

        chunk_path.unlink()
        verify = env.syncer.verify_files(rows)
        assert verify["missing"] == 1

        Path(paths[0]).unlink()
        verify = env.syncer.verify_files(rows)
        assert verify["missing"] == 1
        assert "Backup file missing" in verify["errors"][0]["error"]


class TestChunkedPrune:
    def test_prune_removes_old_recipe_and_unreferenced_chunks(self, env_factory):
        env = env_factory(secondary=True)
        original = _data(80_000, 7)
        path = env.source / "ledger.bin"
        path.write_bytes(original)
        run1, changed1, paths1, _ = _backup(env)
        old_secondary = env.manifest.get_files(run1)[0]["secondary_path"]
        old_started = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        env.manifest._conn.execute(
            "UPDATE runs SET started_at = ? WHERE id = ?", (old_started, run1)
        )
        env.manifest._conn.commit()

        updated = bytearray(original)
        updated[len(updated) // 2] ^= 0xFF
        path.write_bytes(bytes(updated))
        run2, changed2, paths2, _ = _backup(env, force_full=False)
        assert Path(paths1[0]).exists()
        chunks1 = {c["hash"] for c in changed1[0]["chunks"]}
        chunks2 = {c["hash"] for c in changed2[0]["chunks"]}
        old_only = chunks1 - chunks2
        assert old_only, "test data must create at least one old-only chunk"

        result = env.syncer.prune_old_backups(daily_days=1, weekly_days=1, guard_days=0)
        assert result["removed"] == 1
        assert not Path(paths1[0]).exists()
        assert not Path(str(old_secondary)).exists()
        assert Path(paths2[0]).exists()
        assert env.manifest.get_run(run1)["pruned"] == 1
        primary_left = {
            p.stem for p in _chunk_files(env.ssd)
        }
        mirror_left = {p.stem for p in _chunk_files(env.mirror)}
        assert primary_left == chunks2
        assert mirror_left == chunks2
        assert not (primary_left & old_only)
        assert env.manifest.get_unreferenced_chunks() == []
        assert env.manifest.get_chunk(next(iter(old_only)), "plain") is None

        dest = env.root / "restored"
        rows2 = env.manifest.get_files(run2)
        assert env.syncer.restore_files(rows2, str(dest))["restored"] == 1
        assert (dest / "ledger.bin").read_bytes() == bytes(updated)
        assert env.syncer.verify_files(rows2)["verified"] == 2
        old_dest = env.root / "old_restore"
        old_row = dict(env.manifest.get_files(run1)[0])
        assert env.syncer.restore_files([old_row], str(old_dest))["failed"] == 1


    def test_garbage_collection_resolves_network_target_path(
        self, env_factory, monkeypatch, tmp_path
    ):
        env = env_factory()
        (env.source / "doc.bin").write_bytes(_data(50_000, 3))
        _, _, paths, _ = _backup(env)
        env.manifest.remove_file_chunks_by_backup_path(paths[0])
        mapped = tmp_path / "mapped_ssd"
        env.ssd.rename(mapped)
        unc = r"\\server\share\Backup"
        env.cfg._data["ssd_path"] = unc
        mapper = lambda value: str(mapped) if value == unc else value
        monkeypatch.setattr(syncer_mod, "local_target_path", mapper)
        monkeypatch.setattr(__import__("chunk_store"), "local_target_path", mapper)
        assert env.syncer._collect_garbage_chunks() > 0
        assert _chunk_files(mapped) == []


class TestConfigDedupSettings:
    def test_defaults_update_and_validation(self, tmp_path):
        config_path = tmp_path / "config.yaml"
        config_path.write_text("sources: []\n", encoding="utf-8")
        cfg = ConfigManager(config_path=config_path)
        assert cfg.dedup_enabled is True
        assert cfg.compression_level == 3
        cfg.update({"dedup_enabled": False, "compression_level": 0})
        assert cfg.dedup_enabled is False
        assert cfg.compression_level == 0
        with pytest.raises(ValueError, match="compression_level"):
            cfg.update({"compression_level": 23})
        assert cfg.compression_level == 0
        cfg.update({"compression_level": 19})
        assert cfg.compression_level == 19

    def test_invalid_loaded_values_fall_back(self, tmp_path):
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            "backup:\n  dedup_enabled: false\n  compression_level: nope\n",
            encoding="utf-8",
        )
        cfg = ConfigManager(config_path=config_path)
        assert cfg.compression_level == 3
        assert cfg.dedup_enabled is False
