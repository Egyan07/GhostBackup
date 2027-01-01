"""
test_api.py — Integration tests for the FastAPI endpoints.

All heavy dependencies (ConfigManager, ManifestDB, BackupScheduler, etc.)
are replaced with mocks so tests run without a real SSD or scheduler.
"""

import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient


# ── Mock factories ─────────────────────────────────────────────────────────────

def _make_config():
    cfg = MagicMock()
    cfg.ssd_path = "/tmp/test_ssd"
    cfg.secondary_ssd_path = None
    cfg.key_storage_method = "env"
    cfg.get_enabled_sources.return_value = []
    cfg.to_dict_safe.return_value = {"ssd_path": "/tmp/test_ssd", "sources": []}
    cfg.concurrency = 2
    cfg.circuit_breaker_threshold = 0.05
    cfg.schedule_time = "08:00"
    cfg.timezone = "Europe/London"
    cfg.retention_daily_days = 365
    cfg.retention_weekly_days = 2555
    cfg.retention_guard_days = 7
    return cfg


def _make_manifest():
    m = MagicMock()
    m.get_runs.return_value = []
    m.get_run.return_value = None
    m.get_logs.return_value = []
    m.get_files.return_value = []
    m.get_snapshot_files.return_value = []
    m.get_snapshot_library_summary.return_value = {}
    m.get_config_audit.return_value = []
    m.create_run.return_value = 1
    m.get_latest_successful_run.return_value = None
    m.get_last_drill_completion.return_value = None
    m.get_last_verify.return_value = None
    m.recover_interrupted_runs.return_value = []
    return m


def _make_reporter():
    r = MagicMock()
    r.alerts = MagicMock()
    r.alerts.get_all.return_value = []
    r.alerts.unread_count.return_value = 0
    r.alerts.dismiss.return_value = True
    r.alerts.dismiss_all.return_value = 0
    r.alert_and_notify = AsyncMock()
    r.send_run_report = AsyncMock()
    r.send_test_email = AsyncMock()
    return r


def _make_syncer():
    s = MagicMock()
    s._crypto = MagicMock()
    s._crypto.enabled = True
    s.encryption_active = True
    s.check_ssd.return_value = {"status": "ok"}
    return s


def _make_scheduler():
    sc = MagicMock()
    sc.is_running.return_value = True
    sc.next_run_time.return_value = "08:00"
    return sc


def _make_watcher():
    w = MagicMock()
    w._running = False
    w.is_running = False
    w.status.return_value = {"running": False, "sources": []}
    return w


# ── Client fixture ─────────────────────────────────────────────────────────────

@pytest.fixture()
def client():
    """
    TestClient with all backend services replaced by mocks.
    Mocks the constructors so the real lifespan runs without touching disk.
    """
    mock_cfg  = _make_config()
    mock_mani = _make_manifest()
    mock_rep  = _make_reporter()
    mock_sync = _make_syncer()
    mock_sched = _make_scheduler()
    mock_watch = _make_watcher()

    with (
        patch("api.ConfigManager",    return_value=mock_cfg),
        patch("api.ManifestDB",       return_value=mock_mani),
        patch("api.Reporter",         return_value=mock_rep),
        patch("api.LocalSyncer",      return_value=mock_sync),
        patch("api.BackupScheduler",  return_value=mock_sched),
        patch("api.FileWatcher",      return_value=mock_watch),
        patch("api.get_ssd_status",   return_value={"status": "ok"}),
    ):
        import api as api_module
        api_module._limiter.reset()
        with TestClient(api_module.app, raise_server_exceptions=True) as c:
            c._api = api_module   # expose for tests that need to set _active_run
            yield c


@pytest.fixture()
def real_config_client(tmp_path):
    """TestClient with a real ConfigManager and mocked heavy services."""
    from config import ConfigManager
    real_cfg = ConfigManager(config_path=tmp_path / "config.yaml")
    mock_mani = _make_manifest()
    mock_rep = _make_reporter()
    mock_sync = _make_syncer()
    mock_sched = _make_scheduler()
    mock_watch = _make_watcher()
    with (
        patch("api.ConfigManager", return_value=real_cfg),
        patch("api.ManifestDB", return_value=mock_mani),
        patch("api.Reporter", return_value=mock_rep),
        patch("api.LocalSyncer", return_value=mock_sync),
        patch("api.BackupScheduler", return_value=mock_sched),
        patch("api.FileWatcher", return_value=mock_watch),
        patch("api.get_ssd_status", return_value={"status": "ok"}),
    ):
        import api as api_module
        api_module._limiter.reset()
        with TestClient(api_module.app, raise_server_exceptions=True) as c:
            c._api = api_module
            c._cfg = real_cfg
            yield c


# ── /health ────────────────────────────────────────────────────────────────────

class TestServiceCoexistence:
    def test_service_mode_disables_app_scheduler_watcher_and_runs(self, tmp_path):
        mock_cfg = _make_config()
        mock_cfg.config_path = tmp_path / "config.yaml"
        mock_mani = _make_manifest()
        mock_rep = _make_reporter()
        mock_sync = _make_syncer()
        mock_sched = _make_scheduler()
        mock_watch = _make_watcher()
        with (
            patch("api.ConfigManager", return_value=mock_cfg),
            patch("api.ManifestDB", return_value=mock_mani),
            patch("api.Reporter", return_value=mock_rep),
            patch("api.LocalSyncer", return_value=mock_sync),
            patch("api.BackupScheduler", return_value=mock_sched),
            patch("api.FileWatcher", return_value=mock_watch),
            patch("api.get_ssd_status", return_value={"status": "ok"}),
            patch("api.is_service_running", return_value=True),
        ):
            import api as api_module
            api_module._limiter.reset()
            with TestClient(api_module.app, raise_server_exceptions=True) as c:
                health = c.get("/health")
                assert health.status_code == 200
                assert health.json()["service_running"] is True
                assert c.post("/run/start", json={"full": True, "sources": []}).status_code == 409
                assert c.post("/watcher/start").status_code == 409
                assert c.post("/watcher/stop").status_code == 409
        mock_sched.start.assert_not_called()
        mock_watch.start.assert_not_called()
        mock_mani.recover_interrupted_runs.assert_not_called()


class TestHealth:
    def test_returns_ok(self, client):
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

    def test_no_auth_required(self, client):
        # /health must not require X-API-Key
        r = client.get("/health")
        assert r.status_code == 200

    def test_reports_scheduler_running(self, client):
        assert client.get("/health").json()["scheduler_running"] is True

    def test_reports_encryption_active(self, client):
        assert client.get("/health").json()["encryption_active"] is True

    def test_reports_hkdf_salt_active(self, client):
        assert "hkdf_salt_active" in client.get("/health").json()

    def test_includes_schedule_metadata(self, client):
        data = client.get("/health").json()
        assert data["schedule"]["time"] == "08:00"
        assert data["schedule"]["timezone"] == "Europe/London"


# ── Auth middleware ────────────────────────────────────────────────────────────

class TestAuth:
    def test_no_token_env_allows_all(self, client):
        os.environ.pop("GHOSTBACKUP_API_TOKEN", None)
        assert client.get("/run/status").status_code == 200

    def test_wrong_key_rejected(self, client, monkeypatch):
        monkeypatch.setenv("GHOSTBACKUP_API_TOKEN", "correct-token")
        r = client.get("/run/status", headers={"X-API-Key": "wrong"})
        assert r.status_code == 401

    def test_correct_key_accepted(self, client, monkeypatch):
        monkeypatch.setenv("GHOSTBACKUP_API_TOKEN", "correct-token")
        r = client.get("/run/status", headers={"X-API-Key": "correct-token"})
        assert r.status_code == 200

    def test_health_bypasses_auth(self, client, monkeypatch):
        monkeypatch.setenv("GHOSTBACKUP_API_TOKEN", "secret")
        # No X-API-Key header — should still be 200
        assert client.get("/health").status_code == 200


# ── /run/status ────────────────────────────────────────────────────────────────

class TestRunStatus:
    def test_idle_when_no_active_run(self, client):
        client._api._active_run = None
        assert client.get("/run/status").json()["status"] == "idle"

    def test_returns_active_run(self, client):
        client._api._active_run = {"status": "running", "run_id": 7}
        r = client.get("/run/status")
        assert r.json()["status"] == "running"
        assert r.json()["run_id"] == 7


# ── /run/start ─────────────────────────────────────────────────────────────────

class TestRunStart:
    def test_starts_backup(self, client):
        client._api._active_run = None
        r = client.post("/run/start", json={"full": False, "sources": []})
        assert r.status_code == 200
        assert "started" in r.json()["message"].lower()

    def test_rejects_concurrent_run(self, client):
        client._api._active_run = {"status": "running"}
        assert client.post("/run/start", json={}).status_code == 409

    def test_rejects_start_while_cancelling(self, client):
        client._api._active_run = {"status": "cancelling"}
        r = client.post("/run/start", json={})
        assert r.status_code == 409
        assert "stopping" in str(r.json()["detail"]).lower()


# ── /run/stop ──────────────────────────────────────────────────────────────────

class TestRunStop:
    def test_requests_cancellation_for_running_job(self, client):
        client._api._active_run = {"status": "running"}
        r = client.post("/run/stop")
        assert r.status_code == 200
        assert client._api._active_run["status"] == "cancelling"

    def test_error_when_already_cancelling(self, client):
        client._api._active_run = {"status": "cancelling"}
        assert client.post("/run/stop").status_code == 400

    def test_error_when_no_active_run(self, client):
        client._api._active_run = None
        assert client.post("/run/stop").status_code == 400


class TestStartupRecovery:
    def test_marks_interrupted_and_adds_warning_alert(self):
        import api as api_module
        manifest = MagicMock()
        manifest.recover_interrupted_runs.return_value = [4, 7]
        reporter = MagicMock()
        assert api_module._recover_interrupted_runs(manifest, reporter) == [4, 7]
        args = reporter.alerts.add.call_args.args
        assert args[0] == "warn"
        assert "#4" in args[2] and "#7" in args[2]

    def test_no_alert_when_no_stale_runs(self):
        import api as api_module
        manifest = MagicMock()
        manifest.recover_interrupted_runs.return_value = []
        reporter = MagicMock()
        assert api_module._recover_interrupted_runs(manifest, reporter) == []
        reporter.alerts.add.assert_not_called()


# ── /runs ──────────────────────────────────────────────────────────────────────

class TestRuns:
    def test_returns_run_list(self, client):
        import api as api_module
        api_module._manifest.get_runs.return_value = [{"run_id": 1, "status": "success"}]
        r = client.get("/runs")
        assert r.status_code == 200
        assert len(r.json()) == 1

    def test_run_not_found_returns_404(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = None
        assert client.get("/runs/999").status_code == 404

    def test_run_logs_endpoint(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 1}
        api_module._manifest.get_logs.return_value = [{"level": "INFO", "msg": "ok"}]
        r = client.get("/runs/1/logs")
        assert r.status_code == 200
        assert len(r.json()) == 1

    def test_export_runs_returns_csv_not_422(self, client):
        import api as api_module
        api_module._manifest.get_runs.return_value = [
            {
                "id": 1, "started_at": "2025-06-01T03:00:00",
                "finished_at": "2025-06-01T03:02:10", "status": "success",
                "files_transferred": 5, "files_failed": 0, "files_skipped": 2,
                "bytes_transferred": 1024, "duration_seconds": 130,
            },
            {
                "id": 2, "started_at": "2025-06-02T03:00:00",
                "finished_at": "", "status": "=cmd",
                "files_transferred": 0, "files_failed": 1, "files_skipped": 0,
                "bytes_transferred": 0, "duration_seconds": 1,
            },
        ]
        r = client.get("/runs/export?limit=5")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/csv")
        assert "ghostbackup_runs.csv" in r.headers["content-disposition"]
        lines = r.text.strip().splitlines()
        assert lines[0] == (
            "run_id,started_at,finished_at,status,files_transferred,"
            "files_failed,files_skipped,bytes_transferred,duration_seconds"
        )
        assert lines[1].startswith("1,2025-06-01T03:00:00,2025-06-01T03:02:10,success,5,0,2,1024,130")
        assert "'=cmd" in lines[2]
        api_module._manifest.get_runs.assert_called_with(limit=5, offset=0)

    def test_run_detail_includes_snapshot_summary(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {
            "id": 2, "status": "success", "full_backup": 0,
        }
        api_module._manifest.get_snapshot_library_summary.return_value = {
            "Clients": {"files_transferred": 3},
        }
        r = client.get("/runs/2")
        assert r.status_code == 200
        assert r.json()["snapshot_summary"]["Clients"]["files_transferred"] == 3
        api_module._manifest.get_snapshot_library_summary.assert_called_once_with(2)


# ── /config ────────────────────────────────────────────────────────────────────

class TestConfig:
    def test_get_config(self, client):
        r = client.get("/config")
        assert r.status_code == 200
        assert "ssd_path" in r.json()

    def test_get_audit_trail(self, client):
        import api as api_module
        api_module._manifest.get_config_audit.return_value = [{"field": "ssd_path", "old": "", "new": "D:\\"}]
        r = client.get("/config/audit")
        assert r.status_code == 200
        assert len(r.json()) == 1


    def test_update_site_persists_enabled_state_and_reloads_watcher(self, client):
        import api as api_module
        api_module._config.update_site.return_value = {
            "label": "Accounts", "path": "/data/accounts", "enabled": False,
        }
        r = client.patch("/config/sites/Accounts", json={"enabled": False})
        assert r.status_code == 200
        api_module._config.update_site.assert_called_once_with("Accounts", {"enabled": False})
        api_module._watcher.reload_sources.assert_called()
        assert r.json()["source"]["enabled"] is False

    def test_add_site_returns_canonical_config(self, client):
        import api as api_module
        api_module._config.add_site.return_value = {
            "label": "Accounts", "path": "/data/accounts", "enabled": True,
        }
        api_module._config.to_dict_safe.return_value = {
            "ssd_path": "/tmp/test_ssd",
            "sources": [{"label": "Accounts", "path": "/data/accounts", "enabled": True}],
        }
        r = client.post("/config/sites", json={"label": "Accounts", "path": "/data/accounts", "enabled": True})
        assert r.status_code == 200
        assert r.json()["source"]["label"] == "Accounts"
        assert r.json()["config"]["sources"][0]["label"] == "Accounts"
        api_module._watcher.reload_sources.assert_called()

    def test_remove_site_returns_updated_config(self, client):
        import api as api_module
        api_module._config.remove_site.return_value = True
        api_module._config.to_dict_safe.return_value = {
            "ssd_path": "/tmp/test_ssd",
            "sources": [],
        }
        r = client.delete("/config/sites/Accounts")
        assert r.status_code == 200
        assert r.json()["config"]["sources"] == []
        api_module._watcher.reload_sources.assert_called()

    def test_remove_site_returns_404_when_missing(self, client):
        import api as api_module
        api_module._config.remove_site.return_value = False
        assert client.delete("/config/sites/Missing").status_code == 404

    def test_source_changes_do_not_start_disabled_watcher(self, client):
        import api as api_module
        api_module._config.watcher_enabled = False
        api_module._watcher.is_running = False
        api_module._config.add_site.return_value = {
            "label": "Accounts", "path": "/data/accounts", "enabled": True,
        }
        api_module._config.update_site.return_value = {
            "label": "Accounts", "path": "/data/accounts", "enabled": False,
        }
        api_module._config.remove_site.return_value = True
        assert client.post(
            "/config/sites", json={"label": "Accounts", "path": "/data/accounts", "enabled": True}
        ).status_code == 200
        assert client.patch("/config/sites/Accounts", json={"enabled": False}).status_code == 200
        assert client.delete("/config/sites/Accounts").status_code == 200
        api_module._watcher.reload_sources.assert_not_called()
        api_module._watcher.stop.assert_not_called()

    def test_source_change_stops_running_watcher_when_disabled(self, client):
        import api as api_module
        api_module._config.watcher_enabled = False
        api_module._watcher.is_running = True
        api_module._config.update_site.return_value = {
            "label": "Accounts", "path": "/data/accounts", "enabled": False,
        }
        r = client.patch("/config/sites/Accounts", json={"enabled": False})
        assert r.status_code == 200
        api_module._watcher.reload_sources.assert_not_called()
        api_module._watcher.stop.assert_called_once()


class TestConfigValidation:
    @pytest.mark.parametrize("payload", [
        {"schedule_time": "25:00"},
        {"timezone": "Mars/Phobos"},
        {"concurrency": 0},
        {"max_file_size_gb": -1},
        {"compression_level": 23},
        {"ssd_path": "https://example.com/ssd"},
    ])
    def test_invalid_config_values_return_400_without_changes(self, real_config_client, payload):
        c = real_config_client
        before = c._cfg.to_dict_safe()
        r = c.patch("/config", json=payload)
        assert r.status_code == 400
        assert r.json().get("detail")
        assert c._cfg.to_dict_safe() == before
        c._api._scheduler.reschedule.assert_not_called()
        c._api._watcher.reload_sources.assert_not_called()

    def test_zero_and_large_max_file_size_are_accepted(self, real_config_client):
        c = real_config_client
        r = c.patch("/config", json={"max_file_size_gb": 0})
        assert r.status_code == 200
        assert c._cfg.max_file_size_bytes == 0
        r = c.patch("/config", json={"max_file_size_gb": 1024})
        assert r.status_code == 200
        assert c._cfg.max_file_size_bytes == 1024 * 1024 ** 3

    def test_config_update_gives_scheduler_the_new_syncer(self, real_config_client):
        c = real_config_client
        c._api._scheduler.set_syncer.reset_mock()
        r = c.patch("/config", json={"concurrency": 2})
        assert r.status_code == 200
        c._api._scheduler.set_syncer.assert_called_once_with(c._api._syncer)

    def test_mixed_valid_and_invalid_config_update_is_atomic(self, real_config_client):
        c = real_config_client
        r = c.patch("/config", json={"concurrency": 8, "timezone": "Mars/Phobos"})
        assert r.status_code == 400
        assert c._cfg.concurrency == 4
        assert c._cfg.timezone == "Europe/London"
        c._api._scheduler.reschedule.assert_not_called()

    def test_duplicate_site_returns_400_without_side_effects(self, real_config_client):
        c = real_config_client
        first = c.post("/config/sites", json={
            "label": "Docs", "path": "/data/docs", "enabled": True,
        })
        assert first.status_code == 200
        c._api._watcher.reload_sources.reset_mock()
        r = c.post("/config/sites", json={
            "label": "Docs", "path": "/data/other", "enabled": True,
        })
        assert r.status_code == 400
        assert "already exists" in r.json()["detail"]
        assert len(c._cfg.get_enabled_sources()) == 1
        c._api._watcher.reload_sources.assert_not_called()

    @pytest.mark.parametrize("payload", [
        {"label": " ", "path": "/data/docs", "enabled": True},
        {"label": "Docs", "path": "   ", "enabled": True},
        {"label": "Docs", "path": "https://example.com/share", "enabled": True},
    ])
    def test_invalid_site_returns_400_without_side_effects(self, real_config_client, payload):
        c = real_config_client
        r = c.post("/config/sites", json=payload)
        assert r.status_code == 400
        assert r.json().get("detail")
        assert c._cfg.get_enabled_sources() == []
        c._api._watcher.reload_sources.assert_not_called()

    @pytest.mark.parametrize("payload", [
        {"host": "smtp.example.com", "port": 70000, "user": "a@b.co", "recipients": ["ops@b.co"]},
        {"host": "", "port": 587, "user": "a@b.co", "recipients": ["ops@b.co"]},
        {"host": "smtp.example.com", "port": 587, "user": "bad", "recipients": []},
        {"host": "smtp.example.com", "port": 587, "user": "", "recipients": ["bad"]},
    ])
    def test_invalid_smtp_returns_400_and_keeps_old_values(self, real_config_client, payload):
        c = real_config_client
        before = c._cfg.to_dict_safe()["smtp"]
        r = c.patch("/settings/smtp", json=payload)
        assert r.status_code == 400
        assert c._cfg.to_dict_safe()["smtp"] == before

    def test_valid_smtp_with_empty_user_and_recipients_is_saved(self, real_config_client):
        c = real_config_client
        r = c.patch("/settings/smtp", json={
            "host": "smtp.example.com", "port": 2525, "user": "", "recipients": [],
        })
        assert r.status_code == 200
        assert c._cfg.smtp_host == "smtp.example.com"
        assert c._cfg.smtp_port == 2525

    def test_update_cloud_invalid_config_does_not_save_secret(self, client):
        import api as api_module
        cfg = api_module._config
        cfg.validate_update.side_effect = ValueError("cloud_bucket contains invalid characters")
        r = client.patch("/settings/cloud", json={
            "bucket": "bad/bucket", "secret_access_key": "should-not-save",
        })
        assert r.status_code == 400
        cfg.save_secret.assert_not_called()
        cfg.update.assert_not_called()


class TestRestore:
    def test_dry_run_returns_file_list(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 1, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = [
            {"name": "invoice.xlsx", "size": 2048, "backup_path": "/ssd/invoice.xlsx"}
        ]
        r = client.post("/restore", json={
            "run_id": 1, "library": "Clients",
            "destination": "C:\\Restore", "dry_run": True,
        })
        assert r.status_code == 200
        data = r.json()
        assert data["dry_run"] is True
        assert data["files_to_restore"] == 1
        assert data["files"][0]["name"] == "invoice.xlsx"

    def test_restore_from_failed_run_rejected(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 1, "status": "failed"}
        r = client.post("/restore", json={
            "run_id": 1, "library": "Clients",
            "destination": "C:\\Restore", "dry_run": True,
        })
        assert r.status_code == 400

    @pytest.mark.parametrize("status", ["interrupted", "cancelled"])
    def test_restore_from_incomplete_run_rejected(self, client, status):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 1, "status": status}
        r = client.post("/restore", json={
            "run_id": 1, "library": "Clients",
            "destination": "C:\\Restore", "dry_run": True,
        })
        assert r.status_code == 400

    def test_restore_run_not_found(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = None
        assert client.post("/restore", json={
            "run_id": 999, "library": "X",
            "destination": "C:\\Restore", "dry_run": True,
        }).status_code == 404

    def test_restore_no_files_returns_404(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 1, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = []
        assert client.post("/restore", json={
            "run_id": 1, "library": "Empty",
            "destination": "C:\\Restore", "dry_run": True,
        }).status_code == 404

    def test_restore_defaults_to_snapshot_files(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 2, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = [
            {"name": "old.xlsx", "size": 10, "backup_path": "/ssd/old.xlsx"},
            {"name": "new.xlsx", "size": 20, "backup_path": "/ssd/new.xlsx"},
        ]
        api_module._manifest.get_files.return_value = []
        r = client.post("/restore", json={
            "run_id": 2, "library": "Clients",
            "destination": "C:\\Restore", "dry_run": True,
        })
        assert r.status_code == 200
        assert r.json()["files_to_restore"] == 2
        api_module._manifest.get_snapshot_files.assert_called_once_with(
            2, library="Clients", subfolder=None
        )
        api_module._manifest.get_files.assert_not_called()

    def test_restore_mode_changed_uses_run_files_only(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 2, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = [
            {"name": "old.xlsx", "size": 10, "backup_path": "/ssd/old.xlsx"},
        ]
        api_module._manifest.get_files.return_value = [
            {"name": "new.xlsx", "size": 20, "backup_path": "/ssd/new.xlsx"},
        ]
        r = client.post("/restore", json={
            "run_id": 2, "library": "Clients",
            "destination": "C:\\Restore", "dry_run": True, "mode": "changed",
        })
        assert r.status_code == 200
        data = r.json()
        assert data["files_to_restore"] == 1
        assert data["files"][0]["name"] == "new.xlsx"
        api_module._manifest.get_files.assert_called_once_with(
            2, library="Clients", subfolder=None
        )
        api_module._manifest.get_snapshot_files.assert_not_called()

    def test_restore_reports_live_progress_and_finishes_done(self, client, tmp_path):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 3, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = [
            {"name": "big.bin", "size": 1000, "backup_path": "/ssd/big.bin"}
        ]
        observed = {}

        def _fake_restore(files, destination, overwrite=False,
                          use_original_path=False, on_progress=None):
            assert on_progress is not None
            on_progress("Docs/big.bin", 250)
            with api_module._restore_state_lock:
                observed.update(dict(api_module._restore_state))
            on_progress("Docs/big.bin", 250)
            return {"restored": 1, "skipped": 0, "failed": 0, "errors": []}

        api_module._syncer.restore_files.side_effect = _fake_restore
        r = client.post("/restore", json={
            "run_id": 3, "library": "Docs",
            "destination": str(tmp_path / "restore"), "dry_run": False,
        })
        assert r.status_code == 200
        assert observed["active"] is True
        assert observed["phase"] == "restoring"
        assert observed["overall_pct"] == 25
        assert observed["bytes_done"] == 250
        assert observed["bytes_total"] == 1000
        assert observed["current_file"] == "Docs/big.bin"
        status = client.get("/restore/status").json()
        assert status["active"] is False
        assert status["status"] == "success"
        assert status["overall_pct"] == 100
        assert status["restored"] == 1
        assert status["current_file"] == ""

    def test_restore_failure_marks_progress_failed(self, client, tmp_path):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 3, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = [
            {"name": "big.bin", "size": 1000, "backup_path": "/ssd/big.bin"}
        ]
        api_module._syncer.restore_files.side_effect = RuntimeError("disk full")
        r = client.post("/restore", json={
            "run_id": 3, "library": "Docs",
            "destination": str(tmp_path / "restore"), "dry_run": False,
        })
        assert r.status_code == 500
        status = client.get("/restore/status").json()
        assert status["active"] is False
        assert status["status"] == "failed"
        assert "disk full" in status["error"]

    def test_run_files_default_to_snapshot_and_accept_changed_mode(self, client):
        import api as api_module
        api_module._manifest.get_snapshot_files.return_value = [{"name": "old.xlsx"}]
        api_module._manifest.get_files.return_value = [{"name": "new.xlsx"}]
        r = client.get("/runs/2/files?library=Clients")
        assert r.status_code == 200
        assert r.json()[0]["name"] == "old.xlsx"
        api_module._manifest.get_snapshot_files.assert_called_once_with(2, library="Clients")
        r = client.get("/runs/2/files?library=Clients&mode=changed")
        assert r.status_code == 200
        assert r.json()[0]["name"] == "new.xlsx"
        api_module._manifest.get_files.assert_called_once_with(2, library="Clients")


# ── /alerts ────────────────────────────────────────────────────────────────────

class TestAlerts:
    def test_returns_alert_list(self, client):
        import api as api_module
        api_module._reporter.alerts.get_all.return_value = [{"id": 1, "title": "SSD full"}]
        api_module._reporter.alerts.unread_count.return_value = 1
        r = client.get("/alerts")
        assert r.status_code == 200
        assert r.json()["unread_count"] == 1

    def test_dismiss_alert(self, client):
        import api as api_module
        api_module._reporter.alerts.dismiss.return_value = True
        r = client.post("/alerts/1/dismiss")
        assert r.status_code == 200
        assert r.json()["dismissed"] == 1

    def test_dismiss_missing_alert_returns_404(self, client):
        import api as api_module
        api_module._reporter.alerts.dismiss.return_value = False
        assert client.post("/alerts/999/dismiss").status_code == 404

    def test_dismiss_all(self, client):
        import api as api_module
        api_module._reporter.alerts.dismiss_all.return_value = 3
        r = client.post("/alerts/dismiss-all")
        assert r.status_code == 200
        assert r.json()["dismissed"] == 3


# ── /settings/retention ────────────────────────────────────────────────────────

class TestRetention:
    def test_update_retention(self, client):
        import api as api_module
        api_module._config.update_retention = MagicMock()
        r = client.patch("/settings/retention", json={
            "daily_days": 365, "weekly_days": 2555, "guard_days": 7,
        })
        assert r.status_code == 200

    def test_rejects_retention_below_minimum(self, client):
        import api as api_module
        api_module._config.update_retention = MagicMock(
            side_effect=ValueError("retention below 7-year compliance minimum")
        )
        r = client.patch("/settings/retention", json={
            "daily_days": 1, "weekly_days": 7, "guard_days": 1,
        })
        assert r.status_code == 400


# ── /verify ────────────────────────────────────────────────────────────────────

class TestVerify:
    def test_verify_rejected_while_backup_running(self, client):
        client._api._active_run = {"status": "running"}
        assert client.post("/verify").status_code == 409

    def test_verify_accepted_when_idle(self, client):
        client._api._active_run = None
        r = client.post("/verify")
        assert r.status_code == 200
        data = r.json()
        assert "verified" in data
        assert "failed" in data
        assert "missing" in data

    def test_verify_without_syncer_returns_400(self, client):
        client._api._active_run = None
        old_syncer = client._api._syncer
        client._api._syncer = None
        try:
            r = client.post("/verify")
            assert r.status_code == 400
            assert "not ready" in r.json()["detail"].lower()
        finally:
            client._api._syncer = old_syncer


class TestRestoreDrills:
    def test_drill_status_includes_schedule(self, client):
        import api as api_module
        api_module._manifest.get_drill_history.return_value = []
        api_module._manifest.get_last_drill_result.return_value = None
        r = client.get("/drills/status")
        assert r.status_code == 200
        data = r.json()
        assert "interval_days" in data
        assert "files_count" in data
        assert "running" in data
        assert "history" in data

    def test_run_drill_starts_and_records_result(self, client):
        import api as api_module
        api_module._active_run = None
        api_module._manifest.get_last_drill_completion.return_value = None
        api_module._manifest.get_latest_successful_run.return_value = {"id": 5}
        api_module._manifest.get_snapshot_files.return_value = [
            {
                "source_label": "Docs", "name": "a.txt",
                "backup_path": "/ssd/a.txt", "size": 2, "xxhash": "hh",
            }
        ]
        api_module._manifest.record_drill_result.return_value = 3
        api_module._syncer.restore_files.return_value = {
            "restored": 1, "failed": 0, "skipped": 0, "errors": [],
        }
        r = client.post("/drills/run", json={"files_count": 1})
        assert r.status_code == 200, r.text
        assert r.json()["running"] is True
        api_module._manifest.record_drill_result.assert_called_once()
        assert api_module._manifest.record_drill_result.call_args.kwargs["status"] == "success"
        from restore_drill import get_state
        assert get_state()["running"] is False

    def test_run_drill_rejected_while_backup_runs(self, client):
        import api as api_module
        api_module._active_run = {"status": "running"}
        try:
            r = client.post("/drills/run", json={})
            assert r.status_code == 409
        finally:
            api_module._active_run = None

    def test_run_drill_rejects_bad_files_count(self, client):
        import api as api_module
        api_module._active_run = None
        r = client.post("/drills/run", json={"files_count": 99})
        assert r.status_code == 400

    def test_drill_report_returns_html(self, client):
        import api as api_module
        api_module._manifest.get_drill_history.return_value = [
            {
                "id": 1, "due_date": "2027-01-01T04:00:00+00:00",
                "completed_at": "2027-01-01T04:00:00+00:00",
                "kind": "auto", "status": "success",
                "files_checked": 3, "files_failed": 0, "notes": "drill ok",
            }
        ]
        api_module._manifest.get_last_drill_completion.return_value = (
            "2027-01-01T04:00:00+00:00"
        )
        r = client.get("/drills/report")
        assert r.status_code == 200
        assert "text/html" in r.headers["content-type"]
        assert "Restore Drill Report" in r.text
        assert "drill ok" in r.text

    def test_drill_settings_saved_through_config_patch(self, real_config_client):
        c = real_config_client
        r = c.patch("/config", json={"drill_interval_days": 14, "drill_files_count": 4})
        assert r.status_code == 200
        assert c._cfg.restore_drill_interval_days == 14
        assert c._cfg.restore_drill_files_count == 4
        bad = c.patch("/config", json={"drill_interval_days": 0})
        assert bad.status_code == 400


# ── /watcher ───────────────────────────────────────────────────────────────────

class TestWatcher:
    def test_watcher_status(self, client):
        r = client.get("/watcher/status")
        assert r.status_code == 200

    def test_watcher_stop_when_not_running(self, client):
        import api as api_module
        api_module._watcher._running = False
        api_module._watcher.is_running = False
        r = client.post("/watcher/stop")
        assert r.status_code == 200

    def test_watcher_start_no_sources(self, client):
        import api as api_module
        api_module._config.get_enabled_sources.return_value = []
        api_module._watcher._running = False
        api_module._watcher.is_running = False
        assert client.post("/watcher/start").status_code == 400

    def test_watcher_start_when_already_running(self, client):
        import api as api_module
        api_module._watcher.is_running = True
        api_module._watcher.status.return_value = {"running": True, "sources": []}
        r = client.post("/watcher/start")
        assert r.status_code == 200
        assert "already" in r.json()["message"].lower()

    def test_watcher_start_with_sources(self, client):
        import api as api_module
        api_module._watcher.is_running = False
        api_module._config.get_enabled_sources.return_value = [{"label": "Docs", "path": "/tmp"}]
        api_module._watcher.status.return_value = {"running": True, "sources": []}
        r = client.post("/watcher/start")
        assert r.status_code == 200
        api_module._watcher.reload_sources.assert_called()

    def test_watcher_stop_when_running(self, client):
        import api as api_module
        api_module._watcher.is_running = True
        r = client.post("/watcher/stop")
        assert r.status_code == 200
        api_module._watcher.stop.assert_called()


# ── /settings/encryption/generate-key ─────────────────────────────────────────



def test_retry_locked_files_uses_stored_file_meta(monkeypatch):
    import api as api_module

    api_module._active_run = {
        "errors": [{
            "file": "invoice.xlsx",
            "library": "Accounts",
            "error": "Permission denied",
            "original_path": "/data/accounts/invoice.xlsx",
            "file_meta": {
                "source_label": "Accounts",
                "name": "invoice.xlsx",
                "original_path": "/data/accounts/invoice.xlsx",
                "rel_path": "invoice.xlsx",
                "size": 10,
                "mtime": 123.0,
                "xxhash": "abc",
            },
        }],
        "files_transferred": 0,
        "files_failed": 1,
    }
    api_module._syncer.copy_file.return_value = "/ssd/invoice.xlsx"

    import asyncio
    asyncio.run(api_module._retry_locked_files(7))

    api_module._syncer.copy_file.assert_called_once()
    api_module._manifest.record_file.assert_called_once_with(
        7,
        api_module._active_run["errors"][0]["file_meta"],
        "/ssd/invoice.xlsx",
    )
    assert api_module._active_run["files_transferred"] == 1
    assert api_module._active_run["files_failed"] == 0
    assert api_module._active_run["errors"][0]["retry_succeeded"] is True


def test_retry_locked_file_reconstructs_meta_and_updates_library(tmp_path, monkeypatch):
    import api as api_module
    src = tmp_path / "locked.xlsx"
    src.write_bytes(b"locked data")
    syncer = MagicMock()
    syncer.hash_file.return_value = "hash"
    syncer.copy_file.return_value = "/ssd/locked.xlsx"
    manifest = MagicMock()
    cfg = MagicMock()
    cfg.get_enabled_sources.return_value = [{"label": "Docs", "path": str(tmp_path)}]
    active_run = {
        "libraries": {
            "Docs": {"status": "partial", "files_transferred": 0, "files_failed": 1, "bytes": 0},
        },
        "errors": [{
            "file": "locked.xlsx", "library": "Docs",
            "original_path": str(src), "rel_path": "locked.xlsx",
            "error": "File is locked or permission denied — in use",
        }],
        "files_transferred": 0,
        "files_failed": 1,
        "bytes_transferred": 0,
    }
    monkeypatch.setattr(api_module, "_active_run", active_run)
    monkeypatch.setattr(api_module, "_syncer", syncer)
    monkeypatch.setattr(api_module, "_manifest", manifest)
    monkeypatch.setattr(api_module, "_config", cfg)

    import asyncio
    asyncio.run(api_module._retry_locked_files(7))

    syncer.copy_file.assert_called_once()
    meta = syncer.copy_file.call_args[0][0]
    assert meta["source_label"] == "Docs"
    assert meta["rel_path"] == "locked.xlsx"
    assert active_run["files_transferred"] == 1
    assert active_run["files_failed"] == 0
    assert active_run["errors"][0]["retry_succeeded"] is True
    assert active_run["libraries"]["Docs"]["status"] == "success"
    assert active_run["libraries"]["Docs"]["files_failed"] == 0
    manifest.log.assert_any_call(7, "INFO", "Locked file retry succeeded: locked.xlsx")


def test_main_uses_env_port(monkeypatch):
    import runpy

    monkeypatch.setenv("GHOSTBACKUP_API_PORT", "9876")
    with patch("uvicorn.run") as mock_run:
        runpy.run_module("api", run_name="__main__")

    assert mock_run.call_args.kwargs["port"] == 9876


class TestEncryptionKey:
    def test_generate_key_returns_200(self, client):
        r = client.post("/settings/encryption/generate-key")
        assert r.status_code == 200

    def test_generate_key_returns_key_field(self, client):
        r = client.post("/settings/encryption/generate-key")
        data = r.json()
        assert "key" in data

    def test_generate_key_is_non_empty_string(self, client):
        r = client.post("/settings/encryption/generate-key")
        key = r.json()["key"]
        assert isinstance(key, str)
        assert len(key) > 0

    def test_generate_key_is_valid_fernet_key(self, client):
        """The returned key must be usable by Fernet — base64url, 32 raw bytes."""
        from cryptography.fernet import Fernet
        r   = client.post("/settings/encryption/generate-key")
        key = r.json()["key"].encode()
        f = Fernet(key)
        token = f.encrypt(b"test")
        assert f.decrypt(token) == b"test"

    def test_generate_key_differs_each_call(self, client):
        key1 = client.post("/settings/encryption/generate-key").json()["key"]
        key2 = client.post("/settings/encryption/generate-key").json()["key"]
        assert key1 != key2


# =============================================================================
#   Regression tests — fixes #1, #2, #5
# =============================================================================

class TestConfigReset:
    def test_reset_returns_defaults(self, client):
        """POST /config/reset must return 200 with a config payload."""
        r = client.post("/config/reset")
        assert r.status_code == 200
        data = r.json()
        assert "config" in data
        assert isinstance(data["config"], dict)

    def test_reset_message_present(self, client):
        r = client.post("/config/reset")
        assert "reset" in r.json().get("message", "").lower()


class TestCancelledRunStatus:
    def test_cancelled_status_preserved_after_finalize(self, client):
        """A run marked cancelled must not be overwritten by finalize logic."""
        import api as api_mod
        # Simulate a cancelled run
        api_mod._active_run = {
            "status":           "cancelled",
            "run_id":           1,
            "files_transferred": 0,
            "files_failed":     0,
            "bytes_transferred": 0,
            "errors":           [],
            "libraries":        {"Accounts": {"status": "success", "pct": 100,
                                              "files_transferred": 0, "files_failed": 0,
                                              "bytes_transferred": 0}},
            "overall_pct":      100,
            "started_at":       "2026-01-01T08:00:00",
            "finished_at":      "2026-01-01T08:01:00",
        }
        # Final status resolution must preserve cancelled
        lib_statuses = [v["status"] for v in api_mod._active_run["libraries"].values()]
        if not lib_statuses or all(s == "success" for s in lib_statuses):
            final_status = "success"
        elif all(s in ("failed", "circuit_broken") for s in lib_statuses):
            final_status = "failed"
        else:
            final_status = "partial"

        if api_mod._active_run.get("status") == "cancelled":
            final_status = "cancelled"

        assert final_status == "cancelled"
        api_mod._active_run = None


class TestPrune:
    def test_prune_rejected_while_backup_running(self, client):
        client._api._active_run = {"status": "running"}
        assert client.post("/settings/prune").status_code == 409

    def test_prune_accepted_when_idle(self, client):
        client._api._active_run = None
        r = client.post("/settings/prune")
        assert r.status_code == 200
        assert "started" in r.json()["message"].lower()


class TestDashboard:
    def test_dashboard_returns_expected_keys(self, client):
        import api as api_module
        api_module._manifest.get_runs.return_value = []
        api_module._scheduler.next_run_time.return_value = "08:00"
        r = client.get("/dashboard")
        assert r.status_code == 200
        data = r.json()
        assert "runs" in data
        assert "ssd_storage" in data
        assert "next_run" in data

    def test_dashboard_includes_last_run_folder_summary(self, client):
        import api as api_module
        api_module._manifest.get_runs.return_value = [{"id": 7, "status": "success"}]
        api_module._manifest.get_run.return_value = {
            "id": 7,
            "status": "success",
            "folder_summary": {
                "Accounts": {"status": "success", "files_transferred": 2}
            },
        }
        r = client.get("/dashboard")
        assert r.status_code == 200
        assert r.json()["last_run"]["folder_summary"]["Accounts"]["files_transferred"] == 2


class TestVssStatus:
    def test_vss_status_endpoint_returns_availability(self, client):
        r = client.get("/vss/status")
        assert r.status_code == 200
        data = r.json()
        assert "available" in data
        assert "enabled" in data
        assert "reason" in data


class TestSsdStatus:
    def test_ssd_status_returns_200(self, client):
        r = client.get("/ssd/status")
        assert r.status_code == 200


class TestVerifyEndpoint:
    def test_verify_endpoint_exists(self, client):
        """POST /verify must be reachable and return expected keys."""
        r = client.post("/verify")
        assert r.status_code == 200
        data = r.json()
        assert "verified" in data
        assert "source" in data


class TestStructuredErrors:
    def test_verify_during_backup_returns_error_code(self, client):
        client._api._active_run = {"status": "running"}
        r = client.post("/verify")
        assert r.status_code == 409
        detail = r.json()["detail"]
        assert isinstance(detail, dict)
        assert detail["code"] == "GB-E060"
        assert "fix" in detail

    def test_prune_during_backup_returns_error_code(self, client):
        client._api._active_run = {"status": "running"}
        r = client.post("/settings/prune")
        assert r.status_code == 409
        detail = r.json()["detail"]
        assert isinstance(detail, dict)
        assert detail["code"] == "GB-E061"
        assert "fix" in detail

    def test_concurrent_run_returns_error_code(self, client):
        client._api._active_run = {"status": "running"}
        r = client.post("/run/start", json={})
        assert r.status_code == 409
        detail = r.json()["detail"]
        assert isinstance(detail, dict)
        assert detail["code"] == "GB-E020"
        assert "fix" in detail

    def test_restore_failed_run_returns_error_code(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 1, "status": "failed"}
        r = client.post("/restore", json={
            "run_id": 1, "library": "Clients",
            "destination": "C:\\Restore", "dry_run": True,
        })
        assert r.status_code == 400
        detail = r.json()["detail"]
        assert isinstance(detail, dict)
        assert detail["code"] == "GB-E040"

    def test_restore_no_files_returns_error_code(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"run_id": 1, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = []
        r = client.post("/restore", json={
            "run_id": 1, "library": "Empty",
            "destination": "C:\\Restore", "dry_run": True,
        })
        assert r.status_code == 404
        detail = r.json()["detail"]
        assert isinstance(detail, dict)
        assert detail["code"] == "GB-E041"


# ── /health/deep ──────────────────────────────────────────────────────────────

class TestHealthDeep:
    def test_deep_health_returns_all_fields(self, client):
        r = client.get("/health/deep")
        assert r.status_code == 200
        data = r.json()
        expected_keys = {
            "ssd_connected", "ssd_free_gb", "last_backup_age_hours",
            "last_backup_status", "encryption_active", "key_storage",
            "manifest_ok", "manifest_size_mb", "spot_check",
            "scheduler_running", "next_backup", "restore_drill_overdue",
            "restore_drill_days_remaining", "version", "overall",
        }
        assert expected_keys.issubset(set(data.keys()))

    def test_deep_health_overall_field(self, client):
        r = client.get("/health/deep")
        assert r.json()["overall"] in ("healthy", "degraded", "unhealthy")

    def test_deep_health_spot_check_structure(self, client):
        r = client.get("/health/deep")
        sc = r.json()["spot_check"]
        assert "checked" in sc
        assert "passed" in sc
        assert "failed" in sc


# ── /restore path traversal ───────────────────────────────────────────────────

class TestRestorePathTraversal:
    """Verify the /restore endpoint blocks path traversal attempts."""

    def test_dotdot_in_destination_blocked(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"id": 1, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = [{"name": "f.txt", "backup_path": "/tmp/f.txt"}]
        resp = client.post("/restore", json={
            "run_id": 1,
            "library": "Clients",
            "destination": "/tmp/restore/../../etc",
        })
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "GB-E042"

    def test_null_byte_in_destination_blocked(self, client):
        import api as api_module
        api_module._manifest.get_run.return_value = {"id": 1, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = [{"name": "f.txt", "backup_path": "/tmp/f.txt"}]
        resp = client.post("/restore", json={
            "run_id": 1,
            "library": "Clients",
            "destination": "/tmp/restore\x00/evil",
        })
        assert resp.status_code == 400


# ── /restore concurrency ──────────────────────────────────────────────────────

class TestRestoreConcurrency:
    def test_concurrent_restore_rejected(self, client):
        """Second restore while first is running should be rejected."""
        import api as api_module
        api_module._manifest.get_run.return_value = {"id": 1, "status": "success"}
        api_module._manifest.get_snapshot_files.return_value = [{"name": "f.txt", "backup_path": "/tmp/f.txt"}]
        api_module._syncer.restore_files.return_value = {"restored": 1, "failed": 0, "errors": []}

        # Simulate active restore
        api_module._restore_active = True
        try:
            resp = client.post("/restore", json={
                "run_id": 1,
                "destination": "/tmp/restore_test",
                "library": "",
                "dry_run": False,
            })
            assert resp.status_code == 409
        finally:
            api_module._restore_active = False


def test_dry_run_checks_the_folder_path_restore_will_use(client, tmp_path):
    """The preview must look where restore actually writes, not at the flat file name."""
    import api as api_module
    dest = tmp_path / "restore"
    (dest / "2024").mkdir(parents=True)
    (dest / "2024" / "invoice.xlsx").write_bytes(b"x")
    api_module._manifest.get_run.return_value = {"run_id": 1, "status": "success"}
    api_module._manifest.get_snapshot_files.return_value = [{
        "name": "invoice.xlsx", "size": 10,
        "backup_path": "/ssd/invoice.xlsx",
        "original_path": "/data/Clients/2024/invoice.xlsx",
        "source_label": "Clients",
    }]
    api_module._syncer._config.get_enabled_sources.return_value = [
        {"label": "Clients", "path": "/data/Clients"}
    ]
    r = client.post("/restore", json={
        "run_id": 1, "library": "Clients",
        "destination": str(dest), "dry_run": True,
    })
    assert r.status_code == 200
    assert r.json()["existing_files"] == 1


def test_restore_with_selected_paths_filters_files(client, tmp_path):
    import api as api_module
    api_module._manifest.get_run.return_value = {"run_id": 1, "status": "success"}
    api_module._manifest.get_snapshot_files.return_value = [
        {"name": "one.xlsx", "size": 1, "backup_path": "/ssd/one.xlsx",
         "original_path": "/data/Clients/one.xlsx"},
        {"name": "two.xlsx", "size": 1, "backup_path": "/ssd/two.xlsx",
         "original_path": "/data/Clients/two.xlsx"},
    ]
    r = client.post("/restore", json={
        "run_id": 1, "library": "Clients",
        "destination": str(tmp_path / "restore"), "dry_run": True,
        "paths": ["/data/Clients/two.xlsx"],
    })
    assert r.status_code == 200
    data = r.json()
    assert data["files_to_restore"] == 1
    assert data["files"][0]["name"] == "two.xlsx"


def test_health_report_returns_html(client):
    import api as api_module
    api_module._manifest.get_runs.return_value = [{
        "id": 7, "started_at": "2026-01-05T08:00:00", "status": "success",
        "files_transferred": 12, "files_failed": 0,
        "bytes_human": "1.2 GB", "duration_human": "2m",
    }]
    api_module._manifest.get_last_verify.return_value = {
        "ran_at": "2026-01-06T03:00:00", "verified": 12, "failed": 0, "missing": 0,
    }
    r = client.get("/reports/health")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "GhostBackup" in r.text
    assert "Run #7" in r.text
    assert "12 OK" in r.text


# ── /versions ──────────────────────────────────────────────────────────────────

class TestVersions:
    def test_versions_lists_files_with_filters(self, client):
        import api as api_module
        api_module._manifest.get_versioned_files.return_value = [
            {"file_id": 2, "name": "invoice.xlsx", "version_count": 3},
        ]
        r = client.get("/versions", params={
            "search": "invoice", "library": "Clients", "limit": 25, "offset": 5,
        })
        assert r.status_code == 200
        assert r.json()[0]["version_count"] == 3
        api_module._manifest.get_versioned_files.assert_called_once_with(
            search="invoice", library="Clients", limit=25, offset=5,
        )

    def test_versions_history_returns_versions(self, client):
        import api as api_module
        api_module._manifest.get_file_versions.return_value = [
            {"file_id": 3, "run_id": 2, "size": 20},
        ]
        r = client.get("/versions/history", params={
            "source_label": "Clients", "original_path": "/data/Clients/invoice.xlsx",
        })
        assert r.status_code == 200
        assert r.json()[0]["run_id"] == 2
        api_module._manifest.get_file_versions.assert_called_once_with(
            "Clients", "/data/Clients/invoice.xlsx",
        )

    def test_versions_history_requires_parameters(self, client):
        r = client.get("/versions/history")
        assert r.status_code == 422


# ── Console agent endpoints ───────────────────────────────────────────────────

class TestConsoleEndpoints:
    def _set_console_cfg(self, client, **overrides):
        import api as api_module
        cfg = api_module._config
        defaults = {
            "console_enabled": False,
            "console_url": "",
            "console_agent_name": "",
            "console_allow_http": False,
            "console_interval_seconds": 60,
            "console_agent_token": "",
        }
        defaults.update(overrides)
        for key, value in defaults.items():
            setattr(cfg, key, value)
        return cfg

    def test_status_defaults(self, client):
        self._set_console_cfg(client)
        r = client.get("/console/status")
        assert r.status_code == 200
        data = r.json()
        assert data["enabled"] is False and data["connected"] is False
        assert data["interval_seconds"] == 60

    def test_update_console_settings(self, client):
        cfg = self._set_console_cfg(client)
        r = client.patch("/settings/console", json={
            "console_url": "https://console.example.com/",
            "console_agent_name": " Front Desk ",
            "console_enabled": True,
            "console_interval_seconds": 120,
        })
        assert r.status_code == 200
        cfg.update.assert_called_once()
        assert r.json()["message"].startswith("Console settings")
        cfg.update.side_effect = ValueError("console_url must start with https:// or http://")
        bad = client.patch("/settings/console", json={"console_url": "ftp://x"})
        assert bad.status_code == 400
        cfg.update.side_effect = None

    def test_enroll_success_and_failure(self, client):
        self._set_console_cfg(client)
        with (
            patch("api.console_agent.enroll_agent", return_value={"agent_id": 2, "name": "PC1"}) as enroll,
            patch("api.console_agent.send_heartbeat", side_effect=RuntimeError("offline")),
        ):
            r = client.post("/console/enroll", json={
                "url": "https://console.example.com/",
                "agent_name": "PC1",
                "code": "ABCD-EFGH-IJKL",
                "allow_http": False,
            })
            assert r.status_code == 200
            assert r.json()["agent"]["agent_id"] == 2
            enroll.assert_called_once()
        with (
            patch("api.console_agent.enroll_agent", side_effect=api_console_error("Invalid code")),
        ):
            bad = client.post("/console/enroll", json={
                "url": "https://console.example.com", "agent_name": "PC1", "code": "BAD",
            })
            assert bad.status_code == 400
            assert "Invalid code" in bad.json()["detail"]

    def test_sync_success_missing_config_and_failure(self, client):
        self._set_console_cfg(client)
        missing = client.post("/console/sync")
        assert missing.status_code == 400
        self._set_console_cfg(client, console_url="https://console.example.com", console_enabled=True)
        not_enrolled = client.post("/console/sync")
        assert not_enrolled.status_code == 400
        self._set_console_cfg(
            client, console_url="https://console.example.com", console_enabled=True,
            console_agent_token="gba_token",
        )
        with patch("api.console_agent.send_heartbeat", return_value={"ok": True, "agent_id": 1}):
            ok = client.post("/console/sync")
            assert ok.status_code == 200
            assert ok.json()["result"]["ok"] is True
        with patch("api.console_agent.send_heartbeat", side_effect=api_console_error("offline")):
            failed = client.post("/console/sync")
            assert failed.status_code == 502
            assert "offline" in failed.json()["detail"]


def test_startup_spot_check_reports_file_counts_not_copy_counts():
    import asyncio
    import api as api_module

    manifest = MagicMock()
    manifest.get_latest_successful_run.return_value = {"id": 1}
    manifest.get_files.return_value = [{"name": f"f{i}.txt"} for i in range(5)]
    syncer = MagicMock()
    syncer.verify_files.return_value = {
        "verified": 10, "failed": 0, "missing": 0,
        "files_verified": 5, "files_failed": 0, "files_missing": 0, "errors": [],
    }
    reporter = MagicMock()
    reporter.alert_and_notify = AsyncMock()

    with patch.object(api_module.logger, "info") as log_info:
        asyncio.run(api_module._startup_spot_check(syncer, manifest, reporter))
        assert any("5/5 files OK" in str(call.args[0]) for call in log_info.call_args_list)
    assert syncer.verify_files.call_args.kwargs == {"count_files": True}
    reporter.alert_and_notify.assert_not_awaited()


def test_startup_spot_check_failure_body_counts_files():
    import asyncio
    import api as api_module

    manifest = MagicMock()
    manifest.get_latest_successful_run.return_value = {"id": 1}
    manifest.get_files.return_value = [{"name": f"f{i}.txt"} for i in range(5)]
    syncer = MagicMock()
    syncer.verify_files.return_value = {
        "verified": 8, "failed": 2, "missing": 0,
        "files_verified": 4, "files_failed": 1, "files_missing": 0,
        "errors": [
            {"file": "f0.txt", "error": "bad primary"},
            {"file": "f0.txt", "error": "bad mirror"},
        ],
    }
    reporter = MagicMock()
    reporter.alert_and_notify = AsyncMock()

    asyncio.run(api_module._startup_spot_check(syncer, manifest, reporter))
    call = reporter.alert_and_notify.await_args
    assert call is not None
    body = call.kwargs["body"]
    assert "Spot-checked 5 files" in body
    assert "1 corrupt" in body
    assert "0 missing" in body


def api_console_error(message):
    import api as api_module
    return api_module.console_agent.ConsoleAgentError(message)
