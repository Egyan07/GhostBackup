"""Tests for UNC/SMB target validation, config, API and Windows helpers."""

import sys
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from config import ConfigManager
import network_target
from network_target import (
    NetworkTargetError,
    is_unc_path,
    normalize_unc_path,
    probe_target_writable,
    smb_connect,
    unc_share_root,
    validate_unc_path,
)
import syncer
from syncer import _extended_path, get_ssd_status
import config as config_module


@pytest.fixture(autouse=True)
def _assume_windows_for_unc_tests(monkeypatch):
    if sys.platform != "win32":
        monkeypatch.setattr(config_module, "_supports_smb", lambda: True)


class TestUncPaths:
    @pytest.mark.parametrize("path, expected", [
        ("\\\\server\\share", True),
        ("//server/share", True),
        ("\\\\server\\share\\folder", True),
        ("C:\\Backup", False),
        ("/mnt/backup", False),
        ("", False),
        (None, False),
    ])
    def test_is_unc_path(self, path, expected):
        assert is_unc_path(path) is expected

    def test_normalize_and_validate_unc_path(self):
        assert normalize_unc_path("//server/share/folder/") == "\\\\server\\share\\folder"
        assert validate_unc_path("//server/share/folder/") == "\\\\server\\share\\folder"
        assert validate_unc_path("\\\\server\\share\\My Folder") == "\\\\server\\share\\My Folder"
        assert unc_share_root("\\\\server\\share\\folder\\sub") == "\\\\server\\share"

    @pytest.mark.parametrize("path", [
        "\\\\server",
        "\\\\server\\",
        "\\\\server\\share\\\\folder",
        "\\\\server\\share\\..\\folder",
        "\\\\server\\share\\bad:name",
        "\\\\server\\share\\bad?name",
        "\\\\?\\UNC\\server\\share",
        "\\\\server\\share\\bad\x00name",
    ])
    def test_rejects_invalid_unc_paths(self, path):
        with pytest.raises(ValueError):
            validate_unc_path(path)


class TestSmbConnect:
    def test_blank_credentials_use_windows_session(self, monkeypatch):
        def fail(*_args):
            raise AssertionError("WNet must not be called for blank credentials")

        monkeypatch.setattr(network_target, "_wnet_add_connection", fail)
        smb_connect("\\\\server\\share\\folder", "", "")

    def test_connects_with_saved_credentials(self, monkeypatch):
        calls = []

        def fake_wnet(remote, username, password):
            calls.append((remote, username, password))
            return 0

        monkeypatch.setattr(network_target, "IS_WINDOWS", True)
        monkeypatch.setattr(network_target, "_wnet_add_connection", fake_wnet)
        smb_connect("//server/share/folder", "CORP\\alice", "secret")
        assert calls == [("\\\\server\\share", "CORP\\alice", "secret")]

    def test_requires_password_for_a_username(self, monkeypatch):
        monkeypatch.setattr(network_target, "IS_WINDOWS", True)
        with pytest.raises(NetworkTargetError, match="password is not saved"):
            smb_connect("\\\\server\\share", "alice", "")
        # A blank username always uses the current Windows session.
        smb_connect("\\\\server\\share", "", "stale-secret")

    def test_reports_wnet_error(self, monkeypatch):
        monkeypatch.setattr(network_target, "IS_WINDOWS", True)
        monkeypatch.setattr(network_target, "_wnet_add_connection", lambda *_: 86)
        with pytest.raises(NetworkTargetError, match="86"):
            smb_connect("\\\\server\\share", "alice", "wrong")

    def test_existing_accessible_connection_conflict_is_ok(self, monkeypatch):
        monkeypatch.setattr(network_target, "IS_WINDOWS", True)
        monkeypatch.setattr(network_target, "_wnet_add_connection", lambda *_: 1219)
        monkeypatch.setattr(network_target.os.path, "exists", lambda _path: True)
        smb_connect("\\\\server\\share", "alice", "secret")
        monkeypatch.setattr(network_target.os.path, "exists", lambda _path: False)
        with pytest.raises(NetworkTargetError, match="1219"):
            smb_connect("\\\\server\\share", "alice", "secret")

    def test_non_supported_platform_rejects_saved_credentials(self, monkeypatch):
        monkeypatch.setattr(network_target, "IS_WINDOWS", False)
        monkeypatch.setattr(network_target, "IS_MAC", False)
        with pytest.raises(NetworkTargetError, match="Windows and macOS only"):
            smb_connect("\\\\server\\share", "alice", "secret")

    def test_macos_mounts_with_saved_credentials(self, monkeypatch):
        monkeypatch.setattr(network_target, "IS_WINDOWS", False)
        monkeypatch.setattr(network_target, "IS_MAC", True)
        monkeypatch.setattr(network_target, "_MAC_MOUNTS", {})

        def fake_mount(root, user, pw):
            network_target._MAC_MOUNTS[root] = "/Volumes/Backup"

        monkeypatch.setattr(network_target, "_mac_mount_share", fake_mount)
        smb_connect("//server/Backup/folder", "alice", "secret")
        assert network_target._MAC_MOUNTS["\\\\server\\Backup"] == "/Volumes/Backup"
        assert (
            network_target.local_target_path("//server/Backup/folder")
            == "/Volumes/Backup/folder"
        )

    def test_macos_mount_passes_password_in_environment(self, monkeypatch):
        monkeypatch.setattr(network_target, "IS_WINDOWS", False)
        monkeypatch.setattr(network_target, "IS_MAC", True)
        monkeypatch.setattr(network_target, "_MAC_MOUNTS", {})
        captured = {}

        def fake_run(command, **kwargs):
            captured.update(command=command, **kwargs)
            return MagicMock(returncode=0, stdout="/Volumes/Backup/\n", stderr="")

        monkeypatch.setattr(network_target.subprocess, "run", fake_run)
        network_target._mac_mount_share("\\\\server\\Backup", "alice", "s3cr\"et")
        assert captured["command"] == ["/usr/bin/osascript", "-"]
        assert "s3cr" not in captured["input"]
        assert captured["env"]["GHOSTBACKUP_MAC_SMB_PASSWORD"] == "s3cr\"et"
        assert "with password smbPassword" in captured["input"]
        assert network_target.local_target_path("//server/Backup/Sub") == "/Volumes/Backup/Sub"

    def test_macos_maps_unmounted_share_to_volume_or_errors(self, monkeypatch):
        monkeypatch.setattr(network_target, "IS_WINDOWS", False)
        monkeypatch.setattr(network_target, "IS_MAC", True)
        monkeypatch.setattr(network_target, "_MAC_MOUNTS", {})
        monkeypatch.setattr(network_target.os.path, "isdir", lambda _path: True)
        assert network_target.local_target_path("//server/Share/Folder") == "/Volumes/Share/Folder"
        monkeypatch.setattr(network_target.os.path, "isdir", lambda _path: False)
        with pytest.raises(NetworkTargetError, match="not mounted"):
            network_target.local_target_path("//server/Share/Folder")
        assert network_target.local_target_path("C:/local") == "C:/local"

    def test_probe_target_writable(self, tmp_path):
        probe_target_writable(str(tmp_path))
        assert list(tmp_path.iterdir()) == []
        with pytest.raises(NetworkTargetError, match="does not exist"):
            probe_target_writable(str(tmp_path / "missing"))
        file_target = tmp_path / "file.txt"
        file_target.write_text("x", encoding="utf-8")
        with pytest.raises(NetworkTargetError, match="not a folder"):
            probe_target_writable(str(file_target))


class TestNetworkSyncer:
    def test_get_ssd_status_uses_mapped_macos_mount(self, monkeypatch, tmp_path):
        monkeypatch.setattr(syncer, "smb_connect", lambda *a: None)
        monkeypatch.setattr(syncer, "local_target_path", lambda _path: str(tmp_path))
        status = get_ssd_status("\\\\server\\share\\backup", "alice", "secret")
        assert status["status"] == "ok"
        assert status["network"] is True
        assert status["fs_type"] == "smb"
        assert status["path"] == "\\\\server\\share\\backup"

    def test_get_ssd_status_reports_connection_error(self, monkeypatch):
        def fail(*_args):
            raise NetworkTargetError("SMB login failed")

        monkeypatch.setattr(syncer, "smb_connect", fail)
        status = get_ssd_status("\\\\server\\share\\backup", "alice", "wrong")
        assert status["status"] == "disconnected"
        assert status["network"] is True
        assert "SMB login failed" in status["error"]

    def test_authenticate_targets_requires_encryption(self, tmp_path):
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        cfg._data["encryption"]["enabled"] = False
        cfg._data["ssd_path"] = "\\\\server\\share\\backup"
        manifest = MagicMock()
        manager = syncer.LocalSyncer(cfg, manifest)
        assert manager.encryption_active is False
        with pytest.raises(RuntimeError, match="Encryption must be enabled"):
            manager._authenticate_targets()

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows extended UNC paths only")
    def test_extended_unc_path(self):
        assert _extended_path(type(__import__("pathlib").Path())(
            "\\\\server\\share\\folder"
        )) == "\\\\?\\UNC\\server\\share\\folder"


class TestConfigNetworkTarget:
    def _config(self, tmp_path, *, encryption: bool = True) -> ConfigManager:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            yaml.safe_dump({"encryption": {"enabled": encryption}}),
            encoding="utf-8",
        )
        return ConfigManager(config_path=config_path)

    def test_saves_unc_paths_and_usernames_without_password(self, tmp_path):
        cfg = self._config(tmp_path)
        ignored = cfg.update({
            "ssd_path": "//server/share/Backup",
            "secondary_ssd_path": "\\\\server2\\share2\\Backup2",
            "smb_primary_username": " alice ",
            "smb_secondary_username": "bob",
        })
        assert ignored == []
        assert cfg.ssd_path == "\\\\server\\share\\Backup"
        assert cfg.secondary_ssd_path == "\\\\server2\\share2\\Backup2"
        assert cfg.smb_primary_username == "alice"
        assert cfg.smb_secondary_username == "bob"
        saved = (tmp_path / "config.yaml").read_text(encoding="utf-8")
        assert "password" not in saved.lower()

    def test_rejects_bad_unc_and_control_chars(self, tmp_path):
        cfg = self._config(tmp_path)
        with pytest.raises(ValueError, match="ssd_path"):
            cfg.update({"ssd_path": "\\\\server"})
        with pytest.raises(ValueError, match="smb_primary_username"):
            cfg.update({"smb_primary_username": "bad\nname"})

    def test_requires_encryption_for_unc_targets(self, tmp_path):
        cfg = self._config(tmp_path, encryption=False)
        with pytest.raises(ValueError, match="Encryption must be enabled"):
            cfg.update({"ssd_path": "\\\\server\\share\\Backup"})
        with pytest.raises(ValueError, match="Encryption must be enabled"):
            cfg.update({"secondary_ssd_path": "\\\\server\\share\\Backup2"})
        cfg.update({"ssd_path": "D:\\Backup"})

    def test_rejects_unc_targets_on_unsupported_platform(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config_module, "_supports_smb", lambda: False)
        cfg = self._config(tmp_path)
        with pytest.raises(ValueError, match="Windows and macOS only"):
            cfg.update({"ssd_path": "\\\\server\\share\\Backup"})
        config_path = tmp_path / "loaded-on-linux.yaml"
        config_path.write_text(
            yaml.safe_dump({
                "encryption": {"enabled": True},
                "ssd_path": "\\\\server\\share\\Backup",
            }),
            encoding="utf-8",
        )
        loaded = ConfigManager(config_path=config_path)
        assert loaded.ssd_path == ""

    def test_load_clears_unc_target_when_encryption_is_off(self, tmp_path):
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            yaml.safe_dump({
                "encryption": {"enabled": False},
                "ssd_path": "\\\\server\\share\\Backup",
            }),
            encoding="utf-8",
        )
        cfg = ConfigManager(config_path=config_path)
        assert cfg.ssd_path == ""

    def test_exports_password_presence_not_secret(self, tmp_path, monkeypatch):
        secrets: dict[str, str] = {}

        def fake_get(username: str, _env_var: str) -> str:
            return secrets.get(username, "")

        monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get))
        cfg = self._config(tmp_path)
        assert cfg.to_dict_safe()["has_smb_primary_password"] is False
        secrets["smb_primary_password"] = "secret-value"
        safe = cfg.to_dict_safe()
        assert safe["has_smb_primary_password"] is True
        assert safe["has_smb_secondary_password"] is False
        assert "secret-value" not in str(safe)


def _make_mock_services():
    manifest = MagicMock()
    manifest.get_runs.return_value = []
    manifest.get_run.return_value = None
    manifest.get_logs.return_value = []
    manifest.get_files.return_value = []
    manifest.get_snapshot_files.return_value = []
    manifest.get_snapshot_library_summary.return_value = {}
    manifest.get_config_audit.return_value = []
    manifest.create_run.return_value = 1
    manifest.get_latest_successful_run.return_value = None
    manifest.get_last_drill_completion.return_value = None
    manifest.get_last_verify.return_value = None
    manifest.recover_interrupted_runs.return_value = []
    reporter = MagicMock()
    reporter.alerts = MagicMock()
    reporter.alerts.get_all.return_value = []
    reporter.alerts.unread_count.return_value = 0
    reporter.alerts.dismiss.return_value = True
    reporter.alerts.dismiss_all.return_value = 0
    reporter.alert_and_notify = AsyncMock()
    reporter.send_run_report = AsyncMock()
    reporter.send_test_email = AsyncMock()
    sync = MagicMock()
    sync._crypto = MagicMock()
    sync._crypto.enabled = True
    sync.encryption_active = True
    sync.check_ssd.return_value = {"status": "ok"}
    scheduler = MagicMock()
    scheduler.is_running.return_value = True
    scheduler.next_run_time.return_value = "08:00"
    watcher = MagicMock()
    watcher._running = False
    watcher.is_running = False
    watcher.status.return_value = {"running": False, "sources": []}
    return manifest, reporter, sync, scheduler, watcher


@contextmanager
def _api_client(tmp_path, monkeypatch):
    secrets: dict[str, str] = {"encryption_key": Fernet.generate_key().decode()}

    def fake_get(username: str, _env_var: str) -> str:
        return secrets.get(username, "")

    def fake_save(username: str, value: str) -> bool:
        secrets[username] = value
        return True

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get))
    monkeypatch.setattr(ConfigManager, "save_secret", staticmethod(fake_save))
    cfg = ConfigManager(config_path=tmp_path / "config.yaml")
    manifest, reporter, sync, scheduler, watcher = _make_mock_services()
    with (
        patch("api.ConfigManager", return_value=cfg),
        patch("api.ManifestDB", return_value=manifest),
        patch("api.Reporter", return_value=reporter),
        patch("api.LocalSyncer", return_value=sync),
        patch("api.BackupScheduler", return_value=scheduler),
        patch("api.FileWatcher", return_value=watcher),
        patch("api.get_ssd_status", return_value={"status": "ok"}),
    ):
        import api as api_module
        api_module._limiter.reset()
        with TestClient(api_module.app, raise_server_exceptions=True) as client:
            yield client, cfg, secrets


class TestNetworkApi:
    def test_patch_config_saves_separate_smb_passwords(self, tmp_path, monkeypatch):
        with _api_client(tmp_path, monkeypatch) as (client, cfg, secrets):
            r = client.patch("/config", json={
                "ssd_path": "//server/share/Backup",
                "secondary_ssd_path": "\\\\server2\\share2\\Backup2",
                "smb_primary_username": "alice",
                "smb_primary_password": "secret1",
                "smb_secondary_username": "bob",
                "smb_secondary_password": "secret2",
            })
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["config"]["ssd_path"] == "\\\\server\\share\\Backup"
            assert body["config"]["smb_primary_username"] == "alice"
            assert body["config"]["smb_secondary_username"] == "bob"
            assert body["config"]["has_smb_primary_password"] is True
            assert body["config"]["has_smb_secondary_password"] is True
            assert "secret1" not in r.text and "secret2" not in r.text
            assert cfg.smb_primary_password == "secret1"
            assert cfg.smb_secondary_password == "secret2"
            assert secrets == {
                "encryption_key": secrets["encryption_key"],
                "smb_primary_password": "secret1",
                "smb_secondary_password": "secret2",
            }

            # A later save without passwords keeps the saved secrets.
            r2 = client.patch("/config", json={
                "ssd_path": "\\\\server\\share\\Backup",
                "smb_primary_username": "alice",
                "smb_secondary_username": "bob",
            })
            assert r2.status_code == 200, r2.text
            assert cfg.smb_primary_password == "secret1"
            assert cfg.smb_secondary_password == "secret2"

    def test_new_smb_username_requires_password(self, tmp_path, monkeypatch):
        with _api_client(tmp_path, monkeypatch) as (client, _cfg, _secrets):
            r = client.patch("/config", json={
                "ssd_path": "\\\\server\\share\\Backup",
                "smb_primary_username": "alice",
            })
            assert r.status_code == 400
            assert "SMB password is required" in r.json()["detail"]
            r2 = client.patch("/config", json={
                "ssd_path": "\\\\server\\share\\Backup",
                "smb_primary_password": "secret",
            })
            assert r2.status_code == 400
            assert "username is required" in r2.json()["detail"]

    def test_patch_config_rejects_unc_when_encryption_off(self, tmp_path, monkeypatch):
        with _api_client(tmp_path, monkeypatch) as (client, cfg, _secrets):
            cfg._data["encryption"]["enabled"] = False
            r = client.patch("/config", json={"ssd_path": "\\\\server\\share\\Backup"})
            assert r.status_code == 400
            assert "Encryption must be enabled" in r.json()["detail"]

    def test_ssd_status_supports_secondary_and_credentials(self, tmp_path, monkeypatch):
        with _api_client(tmp_path, monkeypatch) as (client, _cfg, _secrets):
            r = client.patch("/config", json={
                "ssd_path": "\\\\server\\share\\Backup",
                "smb_primary_username": "alice",
                "smb_primary_password": "secret1",
                "secondary_ssd_path": "\\\\server2\\share2\\Backup2",
                "smb_secondary_username": "bob",
                "smb_secondary_password": "secret2",
            })
            assert r.status_code == 200, r.text
            with patch("api.get_ssd_status", return_value={"status": "ok"}) as status_mock:
                r1 = client.get("/ssd/status")
                assert r1.status_code == 200
                status_mock.assert_called_with(
                    "\\\\server\\share\\Backup", username="alice", password="secret1"
                )
                r2 = client.get("/ssd/status?target=secondary")
                assert r2.status_code == 200
                status_mock.assert_called_with(
                    "\\\\server2\\share2\\Backup2", username="bob", password="secret2"
                )

            client.patch("/config", json={"secondary_ssd_path": ""})
            with patch("api.get_ssd_status", return_value={"status": "ok"}) as status_mock:
                r3 = client.get("/ssd/status?target=secondary")
                assert r3.status_code == 200
                assert r3.json()["status"] == "not_configured"
                status_mock.assert_not_called()

    def test_ssd_test_endpoint_checks_connection_and_write(self, tmp_path, monkeypatch):
        with _api_client(tmp_path, monkeypatch) as (client, _cfg, _secrets):
            r = client.patch("/config", json={
                "ssd_path": str(tmp_path),
            })
            assert r.status_code == 200, r.text
            with patch("api.get_ssd_status", return_value={"status": "ok"}) as status_mock:
                r = client.post("/ssd/test", json={"target": "primary"})
                assert r.status_code == 200, r.text
                assert r.json()["ok"] is True
                status_mock.assert_called_with(
                    str(tmp_path), username="", password=""
                )
            with patch("api.get_ssd_status", return_value={
                "status": "disconnected", "error": "Network share is not reachable"
            }):
                r = client.post("/ssd/test", json={"target": "primary"})
                assert r.status_code == 400
                assert "not reachable" in r.json()["detail"]
            with patch("api.probe_target_writable", side_effect=NetworkTargetError("read only")), \
                 patch("api.get_ssd_status", return_value={"status": "ok"}):
                r = client.post("/ssd/test", json={"target": "primary"})
                assert r.status_code == 400
                assert "read only" in r.json()["detail"]
            r = client.post("/ssd/test", json={"target": "secondary"})
            assert r.status_code == 400
            assert "No secondary target" in r.json()["detail"]
