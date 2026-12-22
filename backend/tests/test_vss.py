"""
tests/test_vss.py — Tests for the VSS snapshot client and path mapping.
"""

from pathlib import Path

import pytest

import vss
from vss import ShadowSession, VssError, VssUnavailable


# ── Path mapping ──────────────────────────────────────────────────────────────

def test_volume_for_windows_paths():
    assert vss.volume_for_path("C:\\Clients\\2024") == "C:\\"
    assert vss.volume_for_path("d:/Data") == "D:\\"
    assert vss.volume_for_path("\\\\server\\share\\folder") is None
    assert vss.volume_for_path("relative/path") is None


def test_map_to_shadow_replaces_only_the_drive_root():
    shadow_map = {"c:\\": "\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy7"}
    mapped = vss.map_to_shadow("C:\\Clients\\2024\\invoice.xlsx", shadow_map)
    assert mapped == (
        "\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy7"
        "\\Clients\\2024\\invoice.xlsx"
    )
    assert vss.map_to_shadow("Z:\\Other\\file.txt", shadow_map) is None
    assert vss.map_to_shadow("\\\\server\\share\\file.txt", shadow_map) is None


def test_map_to_shadow_handles_device_trailing_slash():
    shadow_map = {"C:\\": "\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy2\\\\"}
    mapped = vss.map_to_shadow("C:\\Data\\a.txt", shadow_map)
    assert mapped == (
        "\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy2\\Data\\a.txt"
    )


# ── Status ────────────────────────────────────────────────────────────────────

def test_status_reports_not_installed_without_token(tmp_path, monkeypatch):
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv("GHOSTBACKUP_VSS_TOKEN_PATH", str(tmp_path / "missing.token"))
    status = vss.vss_status(enabled=True)
    assert status["supported"] is True
    assert status["installed"] is False
    assert status["available"] is False
    assert "not installed" in status["reason"]


def test_status_reports_available_when_token_exists(tmp_path, monkeypatch):
    token = tmp_path / "vss.token"
    token.write_text("secret")
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv("GHOSTBACKUP_VSS_TOKEN_PATH", str(token))
    status = vss.vss_status(enabled=True)
    assert status["installed"] is True
    assert status["available"] is True
    assert status["reason"] == ""


def test_status_respects_config_toggle(tmp_path, monkeypatch):
    token = tmp_path / "vss.token"
    token.write_text("secret")
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv("GHOSTBACKUP_VSS_TOKEN_PATH", str(token))
    status = vss.vss_status(enabled=False)
    assert status["available"] is False
    assert "turned off" in status["reason"]


# ── ShadowSession ─────────────────────────────────────────────────────────────

def test_session_creates_one_snapshot_per_drive(tmp_path, monkeypatch):
    token = tmp_path / "vss.token"
    token.write_text("secret")
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv("GHOSTBACKUP_VSS_TOKEN_PATH", str(token))

    created = []
    deleted = []

    def fake_create(volume):
        snap = {
            "id": f"01234567-89ab-cdef-0123-456789abcde{len(created)}",
            "device": rf"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy{len(created) + 1}",
            "volume": volume,
        }
        created.append(volume)
        return snap

    monkeypatch.setattr(vss, "create_shadow_copy", fake_create)
    monkeypatch.setattr(vss, "delete_shadow_copy", lambda sid: deleted.append(sid))

    session = ShadowSession(["C:\\Clients\\A", "C:\\Clients\\B", "D:\\Tax"])
    mapping = session.start()
    assert created == ["C:\\", "D:\\"]
    assert set(mapping) == {"C:\\", "D:\\"}
    assert session.reason == ""

    session.stop()
    assert len(deleted) == 2
    assert session.map == {}


def test_session_falls_back_when_snapshot_fails(tmp_path, monkeypatch):
    token = tmp_path / "vss.token"
    token.write_text("secret")
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv("GHOSTBACKUP_VSS_TOKEN_PATH", str(token))

    def fail(_volume):
        raise VssError("VSS create failed")

    monkeypatch.setattr(vss, "create_shadow_copy", fail)

    session = ShadowSession(["C:\\Clients"])
    assert session.start() == {}
    assert "VSS create failed" in session.reason
    assert session.errors


def test_session_disabled_does_not_call_service(tmp_path, monkeypatch):
    token = tmp_path / "vss.token"
    token.write_text("secret")
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv("GHOSTBACKUP_VSS_TOKEN_PATH", str(token))
    called = []
    monkeypatch.setattr(vss, "create_shadow_copy", lambda v: called.append(v))
    session = ShadowSession(["C:\\Clients"], enabled=False)
    assert session.start() == {}
    assert called == []
    assert "turned off" in session.reason


def test_invalid_volume_and_id_are_rejected_before_the_pipe():
    with pytest.raises(VssError):
        vss.create_shadow_copy("not-a-drive")
    with pytest.raises(VssError):
        vss.delete_shadow_copy("bad id!")


def test_cleanup_is_skipped_without_service(tmp_path, monkeypatch):
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv("GHOSTBACKUP_VSS_TOKEN_PATH", str(tmp_path / "missing.token"))
    assert vss.cleanup_stale_snapshots() == 0


def test_cleanup_sends_cleanup_action(tmp_path, monkeypatch):
    token = tmp_path / "vss.token"
    token.write_text("secret")
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv("GHOSTBACKUP_VSS_TOKEN_PATH", str(token))
    captured = {}

    def fake_request(payload, timeout=120.0):
        captured.update(payload)
        return {"ok": True, "removed": 2}

    monkeypatch.setattr(vss, "_pipe_request", fake_request)
    assert vss.cleanup_stale_snapshots() == 2
    assert captured == {"action": "cleanup"}


def test_pipe_request_without_token_is_unavailable(monkeypatch):
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv(
        "GHOSTBACKUP_VSS_TOKEN_PATH",
        str(Path(__file__).with_name("no-such-vss-token")),
    )
    with pytest.raises(VssUnavailable):
        vss._pipe_request({"action": "status"})


def test_token_permission_denied_points_to_group(monkeypatch):
    class DeniedToken:
        def is_file(self):
            return True

        def read_text(self, encoding="utf-8"):
            raise PermissionError("denied")

    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setattr(vss, "token_path", lambda: DeniedToken())
    status = vss.vss_status(enabled=True)
    assert status["installed"] is False
    assert status["available"] is False
    assert "GhostBackup Users" in status["reason"]

    session = ShadowSession([r"C:\Clients"])
    assert session.start() == {}
    assert "GhostBackup Users" in session.reason
    with pytest.raises(VssUnavailable, match="GhostBackup Users"):
        vss._pipe_request({"action": "status"})
    assert "GhostBackup Users" in vss._token_access_message("denied")
    assert "not installed" in vss._token_access_message("missing")


def test_empty_token_reports_reinstall(tmp_path, monkeypatch):
    token = tmp_path / "vss.token"
    token.write_text("  \n", encoding="utf-8")
    monkeypatch.setattr(vss, "is_windows", lambda: True)
    monkeypatch.setenv("GHOSTBACKUP_VSS_TOKEN_PATH", str(token))
    status = vss.vss_status(enabled=True)
    assert status["installed"] is False
    assert "empty" in status["reason"].lower()
    session = ShadowSession([r"C:\Clients"])
    assert session.start() == {}
    assert "empty" in session.reason.lower()
