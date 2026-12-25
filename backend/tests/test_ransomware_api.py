"""API integration tests for the ransomware guard and offline drive copy."""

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
from config import CANARY_FILENAME, ConfigManager
from manifest import ManifestDB
from ransomware import (
    activate_pause,
    evaluate_source_guard,
    guard_is_skipped,
    is_backups_paused,
)
from syncer import LocalSyncer

pytestmark = pytest.mark.skipif(
    not storage_available(), reason="Rust storage engine is not built"
)


def _set_secrets(monkeypatch, key: bytes):
    def fake_get_secret(username: str, env_var: str) -> str:
        if username == "encryption_key":
            return key.decode() if key else ""
        if username == "hkdf_salt":
            return "security-api-test-salt"
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get_secret))


@pytest.fixture()
def security_env(tmp_path, monkeypatch):
    monkeypatch.setattr(syncer_mod, "AVG_CHUNK_BYTES", 4096)
    root = tmp_path / "env"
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
            "enabled": False, "path": str(offline), "auto_eject": False,
        },
        "sources": [{"label": "Docs", "path": str(source), "enabled": True}],
    }
    config_path = root / "config.yaml"
    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    cfg = ConfigManager(config_path=config_path)
    manifest = ManifestDB(root / "manifest.db")
    syncer = LocalSyncer(cfg, manifest)
    yield SimpleNamespace(
        root=root, source=source, ssd=ssd, offline=offline,
        config_path=config_path, cfg=cfg, manifest=manifest, syncer=syncer,
        key=key,
    )
    try:
        manifest.close()
    except Exception:
        pass


def _make_reporter() -> MagicMock:
    reporter = MagicMock()
    reporter.send_run_report = AsyncMock()
    reporter.alert_and_notify = AsyncMock()
    reporter.send_circuit_breaker_alert = AsyncMock()
    reporter.alerts = MagicMock()
    reporter.alerts.get_all.return_value = []
    reporter.alerts.unread_count.return_value = 0
    return reporter


@pytest.fixture()
def client(security_env, monkeypatch):
    env = security_env
    monkeypatch.delenv("GHOSTBACKUP_API_TOKEN", raising=False)
    reporter = _make_reporter()
    scheduler = MagicMock()
    scheduler.is_running.return_value = True
    scheduler.next_run_time.return_value = "08:00"
    watcher = MagicMock()
    watcher.is_running = False
    with (
        patch("api.ConfigManager", return_value=env.cfg),
        patch("api.ManifestDB", return_value=env.manifest),
        patch("api.Reporter", return_value=reporter),
        patch("api.LocalSyncer", return_value=env.syncer),
        patch("api.BackupScheduler", return_value=scheduler),
        patch("api.FileWatcher", return_value=watcher),
        patch("api._startup_spot_check", new=AsyncMock()),
    ):
        api_module._limiter.reset()
        api_module._active_run = None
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
            c.reporter = reporter
            c.scheduler = scheduler
            yield c


def _backup(env) -> int:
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
    return run_id


class TestSecurityStatusAndSettings:
    def test_status_shows_defaults(self, client):
        r = client.get("/security/status")
        assert r.status_code == 200
        data = r.json()
        assert data["paused"] is False
        assert data["engine_available"] is True
        assert data["canary_filename"] == CANARY_FILENAME
        guard = data["guard"]
        assert guard["enabled"] is True
        assert guard["mass_change_guard"] is True
        assert guard["ransom_extensions"] is True
        assert guard["canary_files"] is True
        assert guard["mass_change_percent"] == 30
        assert guard["mass_change_min_files"] == 25
        assert data["baseline"] == {"sources": [], "total_files": 0, "updated_at": None}
        offline = data["offline"]
        assert offline["enabled"] is False
        assert offline["path"] == str(client.env.offline)
        assert offline["copying"] is False
        assert offline["last_copy"] is None

    def test_status_shows_saved_baseline_summary(self, client):
        env = client.env
        env.manifest.set_source_baseline("Docs", ["/data/a.txt", "/data/b.txt"])
        data = client.get("/security/status").json()
        assert data["baseline"]["total_files"] == 2
        assert data["baseline"]["sources"][0]["source_label"] == "Docs"
        assert data["baseline"]["sources"][0]["files"] == 2
        assert data["baseline"]["updated_at"] == data["baseline"]["sources"][0]["updated_at"]

    def test_patch_settings_saves_guard_and_offline(self, client):
        r = client.patch("/settings/security", json={
            "ransomware_guard": True,
            "mass_change_guard": False,
            "ransom_extensions": True,
            "canary_files": False,
            "mass_change_percent": 50,
            "mass_change_min_files": 10,
            "offline_enabled": True,
            "offline_auto_eject": False,
        })
        assert r.status_code == 200
        security = r.json()["security"]
        assert security["guard"]["mass_change_guard"] is False
        assert security["guard"]["canary_files"] is False
        assert security["guard"]["mass_change_percent"] == 50
        assert security["guard"]["mass_change_min_files"] == 10
        assert security["offline"]["enabled"] is True
        assert security["offline"]["auto_eject"] is False
        cfg = client.env.cfg
        assert cfg.ransomware_guard_enabled is True
        assert cfg.mass_change_guard_enabled is False
        assert cfg.canary_files_enabled is False
        assert cfg.mass_change_percent == 50
        assert cfg.mass_change_min_files == 10
        assert cfg.offline_enabled is True
        assert cfg.offline_auto_eject is False

    def test_patch_settings_rejects_invalid_values(self, client):
        assert client.patch("/settings/security", json={"mass_change_percent": 0}).status_code == 400
        assert client.patch("/settings/security", json={"mass_change_percent": 101}).status_code == 400
        assert client.patch("/settings/security", json={"mass_change_min_files": 0}).status_code == 400
        assert client.patch("/settings/security", json={
            "offline_enabled": True, "offline_path": "",
        }).status_code == 400
        assert client.patch("/settings/security", json={
            "offline_enabled": True, "offline_path": "https://example.com/share",
        }).status_code == 400
        assert client.patch("/settings/security", json={
            "offline_enabled": True, "offline_path": "relative/offline",
        }).status_code == 400
        assert client.patch("/settings/security", json={"ransomware_guard": "maybe"}).status_code == 422


class TestPauseFlow:
    def test_pause_blocks_runs_cloud_and_prune_until_resume(self, client):
        env = client.env
        (env.source / "invoice.xlsx").write_bytes(b"safe data " * 100)
        activate_pause(env.manifest, ["test signal"], source_label="Docs", run_id=1)

        status = client.get("/security/status").json()
        assert status["paused"] is True
        assert status["pause"]["reason"] == "test signal"

        run = client.post("/run/start", json={"full": True})
        assert run.status_code == 409
        assert "paused" in run.json()["detail"].lower()

        cloud = client.post("/cloud/sync")
        assert cloud.status_code == 409

        prune = client.post("/settings/prune")
        assert prune.status_code == 409

        resume = client.post("/security/resume")
        assert resume.status_code == 200
        assert resume.json()["security"]["paused"] is False
        assert is_backups_paused(env.manifest) is False
        assert guard_is_skipped(env.manifest, "Docs") is True
        assert (env.source / CANARY_FILENAME).is_file()
        client.reporter.alerts.add.assert_called_once()

        started = client.post("/run/start", json={"full": True})
        assert started.status_code == 200

    def test_resume_when_not_paused_returns_400(self, client):
        r = client.post("/security/resume")
        assert r.status_code == 400
        assert "not paused" in r.json()["detail"].lower()

    def test_paused_backup_job_returns_without_creating_run(self, client):
        env = client.env
        activate_pause(env.manifest, ["test signal"])
        before = env.manifest.get_runs(limit=100)
        asyncio.run(api_module.run_backup_job(
            full=True, sources=None, cfg=env.cfg, manifest=env.manifest,
            reporter=client.reporter, syncer=env.syncer, scheduler=client.scheduler,
        ))
        assert len(env.manifest.get_runs(limit=100)) == len(before)
        client.reporter.alert_and_notify.assert_not_called()

    def test_backup_job_saves_baseline_and_resume_skips_once(self, client):
        env = client.env
        for index in range(30):
            (env.source / f"file_{index:02d}.txt").write_bytes(f"data {index}".encode())
        reporter = _make_reporter()

        def run_job(full):
            api_module._active_run = None
            with patch("api._backup_manifest_to_ssd", new=AsyncMock()), \
                 patch("api._retry_locked_files", new=AsyncMock()):
                asyncio.run(api_module.run_backup_job(
                    full=full, sources=None, cfg=env.cfg, manifest=env.manifest,
                    reporter=reporter, syncer=env.syncer, scheduler=client.scheduler,
                ))

        run_job(True)
        baseline = env.manifest.get_source_baseline("Docs")
        assert baseline is not None
        assert len(baseline["paths"]) == 30

        (env.source / "file_00.txt").write_bytes(b"changed content")
        run_job(False)
        baseline = env.manifest.get_source_baseline("Docs")
        assert baseline is not None
        assert len(baseline["paths"]) == 30

        for index in range(10):
            (env.source / f"file_{index:02d}.txt").unlink()
        for index in range(10, 25):
            (env.source / f"file_{index:02d}.txt").write_bytes(b"encrypted")
        run_job(False)
        assert is_backups_paused(env.manifest) is True
        assert env.manifest.get_source_baseline("Docs")["paths"] == baseline["paths"]

        assert client.post("/security/resume").status_code == 200
        assert guard_is_skipped(env.manifest, "Docs") is True
        run_job(False)
        assert is_backups_paused(env.manifest) is False
        assert guard_is_skipped(env.manifest, "Docs") is False
        assert len(env.manifest.get_source_baseline("Docs")["paths"]) == 20

        changed, _ = env.syncer.scan_source(
            {"label": "Docs", "path": str(env.source)}, force_full=False
        )
        assert evaluate_source_guard(
            env.cfg, env.manifest, {"label": "Docs", "path": str(env.source)}, changed
        ) is None

    def test_guard_hit_stops_run_and_pauses_backups(self, client):
        env = client.env
        (env.source / "ledger.locked").write_bytes(b"encrypted bytes")
        api_module._active_run = None
        asyncio.run(api_module.run_backup_job(
            full=True, sources=None, cfg=env.cfg, manifest=env.manifest,
            reporter=client.reporter, syncer=env.syncer, scheduler=client.scheduler,
        ))
        assert is_backups_paused(env.manifest) is True
        state = env.manifest.get_security_state("ransomware_pause")
        assert state is not None
        assert "ransomware extension" in state["reason"].lower()

        runs = env.manifest.get_runs(limit=10)
        assert runs
        assert runs[0]["status"] == "failed"
        assert env.manifest.get_files(runs[0]["id"]) == []
        assert env.manifest.get_latest_successful_run() is None

        client.reporter.alert_and_notify.assert_awaited_once()
        kwargs = client.reporter.alert_and_notify.call_args[1]
        assert kwargs["level"] == "critical"
        assert "ransomware" in kwargs["title"].lower()
        client.reporter.send_run_report.assert_not_awaited()


class TestOfflineCopyApi:
    def test_manual_copy_runs_and_updates_status(self, client):
        env = client.env
        env.cfg.update({"offline_enabled": True})
        (env.source / "client.txt").write_bytes(b"client data " * 500)
        _backup(env)

        r = client.post("/security/offline/copy")
        assert r.status_code == 200
        assert r.json()["copying"] is True

        status = client.get("/security/status").json()["offline"]
        assert status["copying"] is False
        assert status["last_error"] is None
        assert status["last_copy"] is not None
        assert status["last_result"]["copied"] >= 1
        assert (env.offline / ".ghostbackup-offline").is_file()
        assert (env.offline / ".ghostbackup" / "ghostbackup.db").is_file()

    def test_copy_when_disabled_returns_400(self, client):
        r = client.post("/security/offline/copy")
        assert r.status_code == 400
        assert "turned off" in r.json()["detail"].lower()

    def test_copy_while_running_returns_409(self, client):
        client.env.cfg.update({"offline_enabled": True})
        with client._api._offline_state_lock:
            client._api._offline_state["copying"] = True
        r = client.post("/security/offline/copy")
        assert r.status_code == 409
        with client._api._offline_state_lock:
            client._api._offline_state["copying"] = False

    def test_copy_when_drive_not_connected_returns_400(self, client, monkeypatch):
        monkeypatch.setattr(api_module, "offline_status", lambda cfg: {
            "enabled": True, "path": "Z:\\GhostBackupOffline",
            "auto_eject": True, "connected": False,
            "engine_available": True, "reason": "Offline drive is not connected",
            "marker": ".ghostbackup-offline",
        })
        r = client.post("/security/offline/copy")
        assert r.status_code == 400
        assert "not connected" in r.json()["detail"].lower()

    def test_dashboard_includes_ransomware_and_offline(self, client):
        r = client.get("/dashboard")
        assert r.status_code == 200
        protection = r.json()["protection"]
        assert protection["ransomware"]["paused"] is False
        assert protection["ransomware"]["guard"]["enabled"] is True
        assert protection["ransomware"]["offline"]["enabled"] is False

    def test_auto_offline_copy_after_successful_backup(self, security_env, monkeypatch):
        env = security_env
        env.cfg.update({"offline_enabled": True})
        (env.source / "client.txt").write_bytes(b"auto copy data " * 200)
        reporter = _make_reporter()
        api_module._active_run = None
        api_module._offline_state.update({
            "copying": False, "started_at": None, "last_copy": None,
            "last_result": None, "last_error": None,
        })
        monkeypatch.setattr(api_module, "_backup_manifest_to_ssd", AsyncMock())
        monkeypatch.setattr(api_module, "_retry_locked_files", AsyncMock())
        asyncio.run(api_module.run_backup_job(
            full=True, sources=None, cfg=env.cfg, manifest=env.manifest,
            reporter=reporter, syncer=env.syncer, scheduler=MagicMock(),
        ))
        assert (env.offline / ".ghostbackup-offline").is_file()
        assert api_module._offline_state["last_error"] is None
        assert api_module._offline_state["last_result"]["copied"] >= 1
        assert api_module._offline_state["copying"] is False
