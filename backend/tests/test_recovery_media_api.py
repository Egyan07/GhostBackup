"""API tests for recovery media status and build jobs."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import api as api_module
import recovery_media as recovery_media_mod
from config import ConfigManager
from manifest import ManifestDB
from syncer import LocalSyncer


def _reset_media_state() -> None:
    api_module._media_state.update(
        {
            "running": False,
            "mode": None,
            "drive_letter": None,
            "iso_path": None,
            "phase": None,
            "started_at": None,
            "finished_at": None,
            "last_result": None,
            "last_error": None,
            "log_path": None,
        }
    )


@pytest.fixture()
def client(tmp_path, monkeypatch):
    root = tmp_path / "api"
    root.mkdir()
    ssd = root / "ssd"
    ssd.mkdir()
    key = Fernet.generate_key()

    def fake_get_secret(username: str, env_var: str) -> str:
        if username == "encryption_key":
            return key.decode()
        if username == "hkdf_salt":
            return "media-api-test-salt"
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get_secret))
    config_data = {
        "ssd_path": str(ssd),
        "encryption": {"enabled": True},
        "schedule": {
            "time": "08:00", "timezone": "Europe/London",
            "max_job_minutes": 240, "retry_count": 3, "retry_delay_minutes": 30,
        },
        "performance": {"concurrency": 1, "max_file_size_gb": 5, "chunk_size_mb": 4},
        "backup": {
            "verify_checksums": True, "vss_enabled": True,
            "dedup_enabled": True, "compression_level": 3, "exclude_patterns": [],
        },
        "retention": {
            "daily_days": 0, "weekly_days": 0, "guard_days": 0,
            "immutable_days": 0, "auto_prune": False,
        },
        "sources": [],
    }
    config_path = root / "config.yaml"
    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    cfg = ConfigManager(config_path=config_path)
    manifest = ManifestDB(root / "manifest.db")
    syncer = LocalSyncer(cfg, manifest)
    reporter = MagicMock()
    reporter.send_run_report = AsyncMock()
    reporter.alert_and_notify = AsyncMock()
    reporter.alerts.get_all.return_value = []
    reporter.alerts.unread_count.return_value = 0
    scheduler = MagicMock()
    scheduler.is_running.return_value = True
    scheduler.next_run_time.return_value = "08:00"
    watcher = MagicMock()
    watcher.is_running = False

    monkeypatch.delenv("GHOSTBACKUP_API_TOKEN", raising=False)
    with (
        patch("api.ConfigManager", return_value=cfg),
        patch("api.ManifestDB", return_value=manifest),
        patch("api.Reporter", return_value=reporter),
        patch("api.LocalSyncer", return_value=syncer),
        patch("api.BackupScheduler", return_value=scheduler),
        patch("api.FileWatcher", return_value=watcher),
        patch("api._startup_spot_check", new=AsyncMock()),
    ):
        api_module._limiter.reset()
        api_module._active_run = None
        _reset_media_state()
        with TestClient(api_module.app, raise_server_exceptions=True) as c:
            try:
                yield c
            finally:
                _reset_media_state()
    try:
        manifest.close()
    except Exception:
        pass


def _fake_adk(available: bool = True) -> dict:
    return {
        "available": available,
        "platform_supported": True,
        "root": "C:\\ADK" if available else "",
        "copype": "C:\\ADK\\copype.cmd" if available else "",
        "make_winpe_media": "C:\\ADK\\MakeWinPEMedia.cmd" if available else "",
        "dism": "C:\\ADK\\dism.exe" if available else "",
        "tool_available": available,
        "tool_path": "C:\\tool.exe" if available else "",
        "tool_error": "" if available else "Recovery tool is not built",
        "install_url": "https://learn.microsoft.com/windows-hardware/manufacture/desktop/winpe-install-on-a-running-pc?view=windows-11",
        "message": "Windows ADK and the WinPE add-on are ready." if available else "Windows ADK and the WinPE add-on were not found.",
        "default_iso_path": "C:\\Users\\test\\Documents\\GhostBackup\\RecoveryMedia\\GhostBackupRecovery.iso",
        "min_usb_bytes": 512 * 1024 * 1024,
    }


DRIVE = {
    "disk": 1,
    "drive_letter": "E",
    "model": "USB Stick",
    "size": 8 * 1024**3,
    "partition_size": 8 * 1024**3,
    "label": "USB",
    "bus_type": "USB",
    "is_system": False,
    "is_boot": False,
}


PLAN = {
    "mode": "both",
    "drive_letter": "E",
    "iso_path": "C:\\Out\\media.iso",
    "copype": "C:\\ADK\\copype.cmd",
    "make_winpe_media": "C:\\ADK\\MakeWinPEMedia.cmd",
    "dism": "C:\\ADK\\dism.exe",
    "recovery_tool": "C:\\tool.exe",
    "adk_root": "C:\\ADK",
}


def test_status_returns_adk_drives_tool_and_state(client, monkeypatch, tmp_path):
    tool = tmp_path / "ghostbackup-recovery.exe"
    tool.write_bytes(b"tool")
    monkeypatch.setattr(api_module.recovery_media_mod, "adk_status", lambda: _fake_adk(True))
    monkeypatch.setattr(api_module.recovery_media_mod, "list_removable_drives", lambda: [DRIVE])
    monkeypatch.setattr(api_module.recovery_media_mod, "recovery_tool_path", lambda: tool)

    r = client.get("/recovery-media/status")
    assert r.status_code == 200
    data = r.json()
    assert data["adk"]["available"] is True
    assert data["drives"][0]["drive_letter"] == "E"
    assert data["tool_available"] is True
    assert data["state"]["running"] is False
    assert data["log_tail"] == []


def test_status_reports_drive_and_tool_errors(client, monkeypatch):
    def fail_drives():
        raise recovery_media_mod.RecoveryMediaError("drive query failed")

    def fail_tool():
        raise recovery_media_mod.RecoveryMediaError("tool is missing")

    monkeypatch.setattr(api_module.recovery_media_mod, "adk_status", lambda: _fake_adk(False))
    monkeypatch.setattr(api_module.recovery_media_mod, "list_removable_drives", fail_drives)
    monkeypatch.setattr(api_module.recovery_media_mod, "recovery_tool_path", fail_tool)
    data = client.get("/recovery-media/status").json()
    assert data["adk"]["available"] is False
    assert data["drives"] == []
    assert "drive query failed" in data["drive_error"]
    assert data["tool_available"] is False
    assert "tool is missing" in data["tool_error"]


def test_start_validation_error_returns_400(client, monkeypatch):
    seen = {}

    def fail_validate(mode, drive, confirm, iso):
        seen.update(mode=mode, drive=drive, confirm=confirm, iso=iso)
        raise recovery_media_mod.RecoveryMediaError("Windows ADK is missing")

    monkeypatch.setattr(api_module.recovery_media_mod, "validate_build_request", fail_validate)
    r = client.post(
        "/recovery-media/start",
        json={"mode": "iso", "iso_path": "C:\\Out\\media.iso"},
    )
    assert r.status_code == 400
    assert r.json()["detail"] == "Windows ADK is missing"
    assert seen == {"mode": "iso", "drive": None, "confirm": None, "iso": "C:\\Out\\media.iso"}
    assert api_module._media_state["running"] is False


def test_start_builds_media_and_records_log(client, monkeypatch, tmp_path):
    log = tmp_path / "build.log"
    monkeypatch.setattr(api_module.recovery_media_mod, "validate_build_request", lambda *a: PLAN)

    def fake_build(plan, on_log_path=None):
        log.write_text("[phase] start\n[phase] done\n", encoding="utf-8")
        if on_log_path is not None:
            on_log_path(log)
        return {
            "mode": plan["mode"],
            "drive_letter": plan["drive_letter"],
            "iso_path": plan["iso_path"],
            "work_dir": str(tmp_path),
            "log_path": str(log),
            "log_tail": ["[phase] start", "[phase] done"],
        }

    monkeypatch.setattr(api_module.recovery_media_mod, "build_media", fake_build)
    r = client.post(
        "/recovery-media/start",
        json={"mode": "both", "drive_letter": "E", "confirm_letter": "E"},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"message": "Recovery media build started", "running": True}

    status = client.get("/recovery-media/status").json()
    assert status["state"]["running"] is False
    assert status["state"]["phase"] == "done"
    assert status["state"]["last_result"]["iso_path"] == "C:\\Out\\media.iso"
    assert status["state"]["log_path"] == str(log)
    assert "[phase] done" in status["log_tail"]


def test_build_failure_is_recorded(client, monkeypatch):
    monkeypatch.setattr(api_module.recovery_media_mod, "validate_build_request", lambda *a: PLAN)

    def fail_build(plan, on_log_path=None):
        raise recovery_media_mod.RecoveryMediaError("MakeWinPEMedia /ISO failed")

    monkeypatch.setattr(api_module.recovery_media_mod, "build_media", fail_build)
    r = client.post(
        "/recovery-media/start",
        json={"mode": "both", "drive_letter": "E", "confirm_letter": "E"},
    )
    assert r.status_code == 200
    status = client.get("/recovery-media/status").json()
    assert status["state"]["running"] is False
    assert status["state"]["phase"] == "failed"
    assert "MakeWinPEMedia /ISO failed" in status["state"]["last_error"]


def test_start_rejects_when_build_is_running(client, monkeypatch):
    monkeypatch.setattr(api_module.recovery_media_mod, "validate_build_request", lambda *a: PLAN)
    api_module._media_state["running"] = True
    r = client.post(
        "/recovery-media/start",
        json={"mode": "both", "drive_letter": "E", "confirm_letter": "E"},
    )
    assert r.status_code == 409
    assert "already running" in r.json()["detail"]
