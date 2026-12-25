"""Tests for the ransomware guard, pause state, and offline drive copy."""

import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from cryptography.fernet import Fernet

import ransomware as ransomware_mod
import syncer as syncer_mod
from chunk_store import storage_available
from config import CANARY_FILENAME, ConfigManager
from manifest import ManifestDB
from ransomware import (
    activate_pause,
    check_source_canaries,
    clear_guard_skip,
    copy_to_offline,
    evaluate_source_guard,
    get_pause_state,
    guard_is_skipped,
    is_backups_paused,
    refresh_canaries,
    resume_backups,
)
from scheduler import BackupScheduler
from snapshots import read_manifest_snapshot
from syncer import LocalSyncer
from watcher import _SourceHandler

pytestmark = pytest.mark.skipif(
    not storage_available(),
    reason="Rust storage engine is not built",
)


def _set_secrets(monkeypatch, key: bytes | None):
    def fake_get_secret(username: str, env_var: str) -> str:
        if username == "encryption_key":
            return key.decode() if key else ""
        if username == "hkdf_salt":
            return "ransomware-test-salt"
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get_secret))


@pytest.fixture()
def env_factory(tmp_path, monkeypatch):
    monkeypatch.setattr(syncer_mod, "AVG_CHUNK_BYTES", 4096)
    opened: list[ManifestDB] = []

    def _make(*, offline_auto_eject: bool = False) -> SimpleNamespace:
        root = tmp_path / f"env_{len(opened)}"
        root.mkdir()
        source = root / "source"
        source.mkdir()
        ssd = root / "ssd"
        ssd.mkdir()
        offline = root / "offline"
        offline.mkdir()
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
                "daily_days": 365, "weekly_days": 2555, "guard_days": 7,
                "immutable_days": 7, "auto_prune": False,
            },
            "offline": {
                "enabled": False,
                "path": str(offline),
                "auto_eject": offline_auto_eject,
            },
            "sources": [{"label": "Docs", "path": str(source), "enabled": True}],
        }
        config_path = root / "config.yaml"
        config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
        cfg = ConfigManager(config_path=config_path)
        manifest = ManifestDB(root / "manifest.db")
        opened.append(manifest)
        syncer = LocalSyncer(cfg, manifest)
        return SimpleNamespace(
            root=root, source=source, ssd=ssd, offline=offline,
            config_path=config_path, cfg=cfg, manifest=manifest, syncer=syncer,
            key=key,
        )

    yield _make
    for manifest in opened:
        manifest.close()


def _backup(env) -> tuple[int, list[dict]]:
    changed, skipped = env.syncer.scan_source(
        {"label": "Docs", "path": str(env.source)}, force_full=True
    )
    run_id = env.manifest.create_run(full_backup=True)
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
    return run_id, changed


def _source_dict(env) -> dict:
    return {"label": "Docs", "path": str(env.source)}


class TestCanaryGuard:
    def test_canary_creates_then_detects_change_and_missing(self, env_factory):
        env = env_factory()
        source = _source_dict(env)
        assert check_source_canaries(env.cfg, env.manifest, source) is None
        canary = env.source / CANARY_FILENAME
        assert canary.is_file()
        record = env.manifest.get_canary("Docs")
        assert record and record["expected_hash"]
        assert check_source_canaries(env.cfg, env.manifest, source) is None

        canary.write_text("changed by malware", encoding="utf-8")
        hit = check_source_canaries(env.cfg, env.manifest, source)
        assert hit is not None
        assert hit["canary_status"] == "changed"
        assert "Canary" in hit["reasons"][0]

        canary.unlink()
        missing = check_source_canaries(env.cfg, env.manifest, source)
        assert missing is not None
        assert missing["canary_status"] == "missing"

        refresh_canaries(env.cfg, env.manifest)
        assert canary.is_file()
        assert check_source_canaries(env.cfg, env.manifest, source) is None

    def test_canary_check_can_be_disabled(self, env_factory):
        env = env_factory()
        source = _source_dict(env)
        assert check_source_canaries(env.cfg, env.manifest, source) is None
        (env.source / CANARY_FILENAME).write_text("tampered", encoding="utf-8")
        env.cfg.update({"canary_files": False})
        assert check_source_canaries(env.cfg, env.manifest, source) is None

    def test_canary_is_excluded_from_backup_scan(self, env_factory):
        env = env_factory()
        source = _source_dict(env)
        check_source_canaries(env.cfg, env.manifest, source)
        (env.source / "invoice.xlsx").write_bytes(b"accounting")
        changed, _skipped = env.syncer.scan_source(source, force_full=True)
        names = [f["name"] for f in changed]
        assert "invoice.xlsx" in names
        assert CANARY_FILENAME not in names

    def test_watcher_ignores_canary_file(self):
        import time as _time

        triggered: list[str] = []
        handler = _SourceHandler(
            label="Docs",
            source_path="/tmp/docs",
            exclude_patterns=[],
            on_trigger=lambda label: triggered.append(label),
            debounce_seconds=0.05,
        )
        event = MagicMock()
        event.is_directory = False
        event.event_type = "modified"
        event.src_path = f"/tmp/docs/{CANARY_FILENAME}"
        handler.on_any_event(event)
        _time.sleep(0.15)
        assert triggered == []
        handler.cancel()


class TestChangeGuard:
    def test_ransom_extension_triggers_guard(self, env_factory):
        env = env_factory()
        source = _source_dict(env)
        changed = [{"original_path": str(env.source / "report.locked")}]
        hit = evaluate_source_guard(env.cfg, env.manifest, source, changed)
        assert hit is not None
        assert hit["suspicious"] is True
        assert "report.locked" in hit["ransom_hits"]
        assert "ransomware extension" in hit["reasons"][0]

        env.cfg.update({"ransom_extensions": False})
        assert evaluate_source_guard(env.cfg, env.manifest, source, changed) is None

    def test_mass_change_triggers_against_last_successful_run(self, env_factory):
        env = env_factory()
        for index in range(30):
            (env.source / f"file_{index:02d}.txt").write_bytes(f"data {index}".encode())
        _backup(env)
        for index in range(15):
            (env.source / f"file_{index:02d}.txt").unlink()
        for index in range(15, 25):
            (env.source / f"file_{index:02d}.txt").write_bytes(
                f"encrypted {index}".encode()
            )
        changed, _skipped = env.syncer.scan_source(
            _source_dict(env), force_full=False
        )
        hit = evaluate_source_guard(env.cfg, env.manifest, _source_dict(env), changed)
        assert hit is not None
        assert hit["mass_change"] is True
        assert hit["deleted"] == 15
        assert hit["total_previous"] == 30
        assert hit["suspicious"] is True

        env.cfg.update({"mass_change_percent": 95})
        assert evaluate_source_guard(
            env.cfg, env.manifest, _source_dict(env), changed
        ) is None

        env.cfg.update({"mass_change_guard": False, "ransom_extensions": False})
        assert evaluate_source_guard(
            env.cfg, env.manifest, _source_dict(env), changed
        ) is None

    def test_guard_disabled_skips_checks(self, env_factory):
        env = env_factory()
        env.cfg.update({"ransomware_guard": False})
        changed = [{"original_path": str(env.source / "report.locked")}]
        assert evaluate_source_guard(
            env.cfg, env.manifest, _source_dict(env), changed
        ) is None

    def test_incremental_backup_keeps_full_baseline(self, env_factory):
        env = env_factory()
        for index in range(30):
            (env.source / f"file_{index:02d}.txt").write_bytes(f"data {index}".encode())
        _backup(env)
        paths = [str(env.source / f"file_{index:02d}.txt") for index in range(30)]
        env.manifest.set_source_baseline("Docs", paths)

        (env.source / "file_00.txt").write_bytes(b"changed content")
        changed, _ = env.syncer.scan_source(_source_dict(env), force_full=False)
        assert [item["name"] for item in changed] == ["file_00.txt"]
        assert evaluate_source_guard(
            env.cfg, env.manifest, _source_dict(env), changed
        ) is None

        for index in range(10):
            (env.source / f"file_{index:02d}.txt").unlink()
        for index in range(10, 25):
            (env.source / f"file_{index:02d}.txt").write_bytes(
                f"encrypted {index}".encode()
            )
        changed, _ = env.syncer.scan_source(_source_dict(env), force_full=False)
        hit = evaluate_source_guard(env.cfg, env.manifest, _source_dict(env), changed)
        assert hit is not None
        assert hit["mass_change"] is True
        assert hit["total_previous"] == 30

    def test_resume_skips_guard_until_cleared_for_source(self, env_factory):
        env = env_factory()
        for index in range(30):
            (env.source / f"file_{index:02d}.txt").write_bytes(f"data {index}".encode())
        _backup(env)
        env.manifest.set_source_baseline(
            "Docs", [str(env.source / f"file_{index:02d}.txt") for index in range(30)]
        )
        activate_pause(env.manifest, ["test signal"], source_label="Docs")
        resume_backups(env.cfg, env.manifest)
        assert guard_is_skipped(env.manifest, "Docs") is True
        (env.source / "evil.locked").write_bytes(b"encrypted")
        changed = [{"original_path": str(env.source / "evil.locked")}]
        assert evaluate_source_guard(
            env.cfg, env.manifest, _source_dict(env), changed
        ) is None
        clear_guard_skip(env.manifest, "Docs")
        assert guard_is_skipped(env.manifest, "Docs") is False
        hit = evaluate_source_guard(env.cfg, env.manifest, _source_dict(env), changed)
        assert hit is not None
        assert hit["ransom_hits"]


class TestPauseState:
    def test_pause_persists_and_resume_clears(self, env_factory):
        env = env_factory()
        assert is_backups_paused(env.manifest) is False
        state = activate_pause(
            env.manifest, ["test signal"], source_label="Docs", run_id=3
        )
        assert state["paused"] is True
        assert is_backups_paused(env.manifest) is True
        stored = get_pause_state(env.manifest)
        assert stored is not None
        assert stored["reasons"] == ["test signal"]
        assert stored["run_id"] == 3

        resume_backups(env.cfg, env.manifest)
        assert is_backups_paused(env.manifest) is False
        assert get_pause_state(env.manifest) is None

    def test_missed_backup_check_skips_while_paused(self):
        cfg = MagicMock()
        cfg.schedule_time = "08:00"
        cfg.timezone = "UTC"
        cfg.retry_count = 0
        cfg.retry_delay_minutes = 0
        cfg.max_job_minutes = 240
        scheduler = BackupScheduler(cfg, AsyncMock())
        manifest = MagicMock()
        manifest.get_security_state.return_value = {"paused": True}
        reporter = MagicMock()
        reporter.alert_and_notify = AsyncMock()
        scheduler.set_manifest(manifest)
        scheduler.set_reporter(reporter)
        asyncio.run(scheduler._missed_backup_check())
        reporter.alert_and_notify.assert_not_called()
        manifest.get_latest_successful_run.assert_not_called()


class TestOfflineCopy:
    def test_copy_mirrors_store_and_snapshots_manifest(self, env_factory):
        env = env_factory()
        env.cfg.update({"offline_enabled": True})
        (env.source / "client.txt").write_bytes(b"client data " * 800)
        _backup(env)

        result = copy_to_offline(env.cfg, env.manifest)
        assert result["copied"] >= 1
        assert result["verified"] == result["copied"]
        assert result["manifest_saved"] is True
        assert result["manifest_encrypted"] is True
        assert result["ejected"] is False
        assert result["eject_error"] is None
        assert (env.offline / ".ghostbackup-offline").is_file()
        assert any((env.offline / ".ghostbackup" / "chunks").rglob("*.gbc"))
        manifest_path = env.offline / ".ghostbackup" / "ghostbackup.db"
        assert manifest_path.is_file()
        assert manifest_path.read_bytes()[:6] == b"GBENC1"
        restored_manifest = env.root / "offline_manifest_check.db"
        assert read_manifest_snapshot(manifest_path, env.cfg, restored_manifest) is True
        conn = sqlite3.connect(str(restored_manifest))
        try:
            assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        finally:
            conn.close()
        assert list((env.offline / "Docs" / "run_1").rglob("*"))

        second = copy_to_offline(env.cfg, env.manifest)
        assert second["copied"] == 0
        assert second["verified"] == 0
        assert second["skipped"] >= 1
        assert second["manifest_encrypted"] is True

        # A file removed from the SSD is removed from the offline copy too.
        chunks = list((env.ssd / ".ghostbackup" / "chunks").rglob("*.gbc"))
        assert chunks
        rel = chunks[0].relative_to(env.ssd)
        chunks[0].unlink()
        third = copy_to_offline(env.cfg, env.manifest)
        assert third["deleted"] >= 1
        assert not (env.offline / rel).exists()

    def test_copy_does_not_eject_when_manifest_check_fails(
        self, env_factory, monkeypatch
    ):
        env = env_factory(offline_auto_eject=True)
        env.cfg.update({"offline_enabled": True})
        (env.source / "client.txt").write_bytes(b"client data " * 100)
        _backup(env)

        class EngineSpy:
            def __init__(self, engine):
                self._engine = engine
                self.ejected = False

            def __getattr__(self, name):
                return getattr(self._engine, name)

            def eject_drive(self, path):
                self.ejected = True
                return self._engine.eject_drive(path)

        spy = EngineSpy(ransomware_mod._engine)
        monkeypatch.setattr(ransomware_mod, "_engine", spy)

        def broken(*_args, **_kwargs):
            raise ValueError("copied manifest is damaged")

        monkeypatch.setattr(ransomware_mod, "read_manifest_snapshot", broken)
        with pytest.raises(RuntimeError, match="manifest verification failed"):
            copy_to_offline(env.cfg, env.manifest)
        assert spy.ejected is False

    def test_copy_rejects_overlap_and_nonempty_folder(self, env_factory):
        env = env_factory()
        env.cfg.update({"offline_enabled": True})
        (env.source / "client.txt").write_bytes(b"data")
        _backup(env)

        env.cfg.update({"offline_path": str(env.ssd)})
        with pytest.raises(RuntimeError, match="must not be"):
            copy_to_offline(env.cfg, env.manifest)

        env.cfg.update({"offline_path": str(env.source / "offline_inside")})
        with pytest.raises(RuntimeError, match="must not be"):
            copy_to_offline(env.cfg, env.manifest)

        elsewhere = env.root / "user_drive"
        elsewhere.mkdir()
        (elsewhere / "important.docx").write_bytes(b"keep me")
        env.cfg.update({"offline_path": str(elsewhere)})
        with pytest.raises(RuntimeError, match="not empty"):
            copy_to_offline(env.cfg, env.manifest)
        assert (elsewhere / "important.docx").read_bytes() == b"keep me"

    def test_eject_failure_keeps_copy_and_reports_error(self, env_factory):
        env = env_factory(offline_auto_eject=True)
        env.cfg.update({"offline_enabled": True})
        (env.source / "client.txt").write_bytes(b"data " * 100)
        _backup(env)
        result = copy_to_offline(env.cfg, env.manifest)
        assert result["copied"] >= 1
        assert result["ejected"] is False
        assert result["eject_error"]
        assert (env.offline / ".ghostbackup-offline").is_file()

    def test_restore_falls_back_to_offline_copy_when_ssd_missing(self, env_factory, tmp_path):
        env = env_factory()
        env.cfg.update({"offline_enabled": True})
        (env.source / "client.txt").write_bytes(b"client data " * 800)
        run_id, _changed = _backup(env)
        rows = env.manifest.get_files(run_id)
        assert rows
        copy_to_offline(env.cfg, env.manifest)
        env.ssd.rename(env.root / "ssd_gone")

        dest = tmp_path / "restore_from_offline"
        result = env.syncer.restore_files(rows, str(dest))
        assert result["restored"] == 1
        assert result["failed"] == 0
        assert (dest / "client.txt").read_bytes() == b"client data " * 800

    def test_copy_requires_configured_paths(self, env_factory):
        env = env_factory()
        env.cfg.update({"offline_path": ""})
        with pytest.raises(RuntimeError, match="not set"):
            copy_to_offline(env.cfg, env.manifest)
