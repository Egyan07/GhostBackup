"""Tests for the Windows PE recovery media builder."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import recovery_media as rm


def _make_adk(root: Path) -> dict:
    winpe = root / "Windows Preinstallation Environment"
    winpe.mkdir(parents=True)
    (winpe / "amd64").mkdir()
    copype = winpe / "copype.cmd"
    copype.write_text("@echo off\r\n", encoding="ascii")
    make = winpe / "MakeWinPEMedia.cmd"
    make.write_text("@echo off\r\n", encoding="ascii")
    dism_dir = root / "Deployment Tools" / "amd64" / "Dism"
    dism_dir.mkdir(parents=True)
    dism = dism_dir / "dism.exe"
    dism.write_bytes(b"dism")
    return {"root": root, "copype": copype, "make": make, "dism": dism}


@pytest.fixture()
def adk_env(tmp_path, monkeypatch):
    adk = _make_adk(tmp_path / "ADK")
    tool = tmp_path / "ghostbackup-recovery.exe"
    tool.write_bytes(b"tool")
    drives = [
        {
            "disk": 1,
            "drive_letter": "E",
            "model": "USB Stick",
            "size": 8 * 1024**3,
            "partition_size": 8 * 1024**3,
            "label": "USB",
            "bus_type": "USB",
            "is_system": False,
            "is_boot": False,
        },
        {
            "disk": 0,
            "drive_letter": "C",
            "model": "System",
            "size": 500 * 1024**3,
            "partition_size": 500 * 1024**3,
            "label": "OS",
            "bus_type": "USB",
            "is_system": True,
            "is_boot": True,
        },
    ]
    monkeypatch.setenv("GHOSTBACKUP_ADK_ROOT", str(adk["root"]))
    monkeypatch.setenv("GHOSTBACKUP_RECOVERY_TOOL", str(tool))
    monkeypatch.setattr(rm, "_is_windows", lambda: True)
    monkeypatch.setattr(rm, "list_removable_drives", lambda: list(drives))
    return SimpleNamespace(**adk, tool=tool, drives=drives, tmp=tmp_path)


class TestAdkStatus:
    def test_detects_installed_adk_and_tool(self, adk_env):
        status = rm.adk_status()
        assert status["available"] is True
        assert status["platform_supported"] is True
        assert status["root"] == str(adk_env.root)
        assert Path(status["copype"]) == adk_env.copype
        assert Path(status["make_winpe_media"]) == adk_env.make
        assert Path(status["dism"]) == adk_env.dism
        assert status["tool_available"] is True
        assert status["message"] == "Windows ADK and the WinPE add-on are ready."
        assert status["install_url"].startswith("https://")
        assert status["default_iso_path"].endswith(".iso")

    def test_missing_adk_gives_guide_url(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rm, "_adk_candidates", lambda: [tmp_path / "missing"])
        monkeypatch.setattr(rm, "_is_windows", lambda: True)
        monkeypatch.setenv("GHOSTBACKUP_RECOVERY_TOOL", str(tmp_path / "missing.exe"))
        status = rm.adk_status()
        assert status["available"] is False
        assert "Windows ADK" in status["message"]
        assert status["install_url"].startswith("https://")
        assert status["tool_available"] is False
        assert status["tool_error"]

    def test_non_windows_not_supported(self, adk_env, monkeypatch):
        monkeypatch.setattr(rm, "_is_windows", lambda: False)
        status = rm.adk_status()
        assert status["available"] is False
        assert "only available on Windows" in status["message"]


class TestRemovableDrives:
    def test_normalises_payload_shapes(self):
        rows = rm._normalise_drive_payload(
            [
                {"DriveLetter": "e:", "FriendlyName": "Stick", "Size": "100", "BusType": "USB"},
                {"drive_letter": "F", "model": "Card", "size": 50, "is_system": False},
                {"drive_letter": "1", "model": "bad"},
                "junk",
            ]
        )
        assert [r["drive_letter"] for r in rows] == ["E", "F"]
        assert rows[0]["model"] == "Stick"
        assert rows[0]["size"] == 100
        single = rm._normalise_drive_payload({"drive_letter": "G", "size": 20})
        assert len(single) == 1 and single[0]["drive_letter"] == "G"
        assert rm._normalise_drive_payload({"other": 1}) == []

    def test_list_removable_drives_parses_powershell_and_errors(self, monkeypatch):
        monkeypatch.setattr(rm, "_is_windows", lambda: True)
        payload = [{"drive_letter": "E", "disk": 1, "model": "USB", "size": 1000}]
        with patch.object(
            rm.subprocess,
            "run",
            lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr=""),
        ):
            drives = rm.list_removable_drives()
        assert drives[0]["drive_letter"] == "E"

        with patch.object(
            rm.subprocess,
            "run",
            lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""),
        ):
            assert rm.list_removable_drives() == []

        with patch.object(
            rm.subprocess,
            "run",
            lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="no access"),
        ):
            with pytest.raises(rm.RecoveryMediaError, match="no access"):
                rm.list_removable_drives()

        with patch.object(
            rm.subprocess,
            "run",
            lambda *a, **k: SimpleNamespace(returncode=0, stdout="not json", stderr=""),
        ):
            with pytest.raises(rm.RecoveryMediaError, match="Could not read"):
                rm.list_removable_drives()

    def test_list_removable_drives_non_windows_returns_empty(self, monkeypatch):
        monkeypatch.setattr(rm, "_is_windows", lambda: False)
        assert rm.list_removable_drives() == []


class TestValidateBuildRequest:
    def test_accepts_iso_usb_and_both(self, adk_env, tmp_path):
        iso = tmp_path / "out" / "media.iso"
        plan = rm.validate_build_request("both", "e:", "E", str(iso))
        assert plan["mode"] == "both"
        assert plan["drive_letter"] == "E"
        assert plan["iso_path"] == str(iso)
        assert plan["copype"] == str(adk_env.copype)
        assert plan["make_winpe_media"] == str(adk_env.make)
        assert plan["dism"] == str(adk_env.dism)
        assert plan["recovery_tool"] == str(adk_env.tool)

        iso_only = rm.validate_build_request("iso", None, None, "")
        assert iso_only["drive_letter"] == ""
        assert iso_only["iso_path"] == str(rm.default_iso_path())

        usb_only = rm.validate_build_request("usb", "E", "e", str(iso))
        assert usb_only["mode"] == "usb"
        assert usb_only["iso_path"] == ""

    def test_rejects_bad_mode_and_drive(self, adk_env, tmp_path):
        iso = str(tmp_path / "media.iso")
        with pytest.raises(rm.RecoveryMediaError, match="Build mode"):
            rm.validate_build_request("dvd", None, None, iso)
        with pytest.raises(rm.RecoveryMediaError, match="Choose a USB drive"):
            rm.validate_build_request("usb", None, None, None)
        with pytest.raises(rm.RecoveryMediaError, match="Choose a USB drive"):
            rm.validate_build_request("both", "CC", "CC", iso)
        with pytest.raises(rm.RecoveryMediaError, match="does not match"):
            rm.validate_build_request("both", "E", "F", iso)
        with pytest.raises(rm.RecoveryMediaError, match="Type the USB drive letter"):
            rm.validate_build_request("both", "E", None, iso)
        with pytest.raises(rm.RecoveryMediaError, match="was not found"):
            rm.validate_build_request("both", "Z", "Z", iso)
        with pytest.raises(rm.RecoveryMediaError, match="Refusing to erase drive C"):
            rm.validate_build_request("usb", "C", "C", None)

    def test_rejects_system_drive_even_without_flag(self, adk_env, monkeypatch, tmp_path):
        monkeypatch.setenv("SystemDrive", "C:")
        monkeypatch.setattr(
            rm,
            "list_removable_drives",
            lambda: [dict(row, is_system=False, is_boot=False) if row["drive_letter"] == "C" else row for row in adk_env.drives],
        )
        with pytest.raises(rm.RecoveryMediaError, match="Refusing to erase system drive"):
            rm.validate_build_request("usb", "C", "C", str(tmp_path / "media.iso"))

    def test_rejects_empty_recovery_tool(self, adk_env, monkeypatch):
        adk_env.tool.write_bytes(b"")
        status = rm.adk_status()
        assert status["tool_available"] is False
        assert "empty" in status["tool_error"].lower()
        assert status["tool_sha256"] == ""

    def test_rejects_small_usb_drive(self, adk_env, monkeypatch, tmp_path):
        small = [{**adk_env.drives[0], "size": 1000, "partition_size": 1000}]
        monkeypatch.setattr(rm, "list_removable_drives", lambda: small)
        with pytest.raises(rm.RecoveryMediaError, match="too small"):
            rm.validate_build_request("usb", "E", "E", None)

    def test_rejects_bad_iso_path(self, adk_env, tmp_path):
        with pytest.raises(rm.RecoveryMediaError, match="absolute"):
            rm.validate_build_request("iso", None, None, "relative.iso")
        with pytest.raises(rm.RecoveryMediaError, match=r"\.iso"):
            rm.validate_build_request("iso", None, None, str(tmp_path / "media.img"))

    def test_rejects_missing_adk_and_tool(self, adk_env, monkeypatch, tmp_path):
        monkeypatch.setattr(
            rm,
            "adk_status",
            lambda: {
                "available": False,
                "message": "Windows ADK missing",
                "tool_available": False,
                "tool_error": "",
            },
        )
        with pytest.raises(rm.RecoveryMediaError, match="Windows ADK missing"):
            rm.validate_build_request("iso", None, None, str(tmp_path / "x.iso"))

        monkeypatch.undo()
        monkeypatch.setenv("GHOSTBACKUP_ADK_ROOT", str(adk_env.root))
        monkeypatch.setenv("GHOSTBACKUP_RECOVERY_TOOL", str(tmp_path / "missing.exe"))
        monkeypatch.setattr(rm, "_is_windows", lambda: True)
        with pytest.raises(rm.RecoveryMediaError, match="recovery tool"):
            rm.validate_build_request("iso", None, None, str(tmp_path / "x.iso"))


class TestBuildMedia:
    def _plan(self, adk_env, tmp_path, mode="both"):
        return rm.validate_build_request(
            mode, "E" if mode != "iso" else None, "E" if mode != "iso" else None,
            str(tmp_path / "out" / "media.iso"),
        )

    def test_build_writes_script_config_and_returns_log(self, adk_env, tmp_path, monkeypatch):
        plan = self._plan(adk_env, tmp_path)
        calls = []

        def fake_execute(script_path: Path, config_path: Path, timeout: int = 7200) -> int:
            calls.append((script_path, config_path, timeout))
            script = script_path.read_text(encoding="utf-8")
            assert "MakeWinPEMedia" in script
            assert "ghostbackup-recovery.exe" in script
            assert "start-recovery.cmd" in script
            assert "startnet.cmd" in script
            assert "Unmount-Wim" in script
            config = json.loads(config_path.read_text(encoding="utf-8"))
            assert config["mode"] == "both"
            assert config["drive_letter"] == "E"
            assert config["iso_path"] == plan["iso_path"]
            assert config["recovery_tool"] == str(adk_env.tool)
            assert config["recovery_tool_sha256"] == rm._sha256_file(adk_env.tool)
            assert config["adk_root"] == str(adk_env.root)
            assert "$env:WinPERoot" in script
            assert "/ISO', '/f'" in script
            assert "/UFD', '/f'" in script
            assert "Recovery tool verification failed" in script
            assert "Get-FileHash" in script
            assert Path(config["work_dir"]).is_dir()
            iso = Path(plan["iso_path"])
            iso.parent.mkdir(parents=True, exist_ok=True)
            iso.write_bytes(b"fake iso")
            Path(config["log_path"]).write_text(
                "[phase] start\n[phase] adding GhostBackup restore tool\n[phase] done\n",
                encoding="utf-8",
            )
            return 0

        monkeypatch.setattr(rm, "execute_build_script", fake_execute)
        seen_paths: list[Path] = []
        result = rm.build_media(plan, on_log_path=seen_paths.append)
        try:
            assert calls and calls[0][2] == 7200
            assert len(seen_paths) == 1
            assert result["mode"] == "both"
            assert result["drive_letter"] == "E"
            assert result["iso_path"] == plan["iso_path"]
            assert result["iso_sha256"] == rm._sha256_file(Path(plan["iso_path"]))
            assert "[phase] done" in result["log_tail"]
            assert Path(result["work_dir"]).is_dir()
            assert Path(result["log_path"]).is_file()
        finally:
            shutil.rmtree(result["work_dir"], ignore_errors=True)

    def test_build_rejects_missing_iso_output(self, adk_env, tmp_path, monkeypatch):
        plan = self._plan(adk_env, tmp_path, mode="iso")

        def fake_execute(script_path: Path, config_path: Path, timeout: int = 7200) -> int:
            return 0

        monkeypatch.setattr(rm, "execute_build_script", fake_execute)
        with pytest.raises(rm.RecoveryMediaError, match="ISO file was not created"):
            rm.build_media(plan)

    def test_build_rejects_tool_changed_after_validation(self, adk_env, tmp_path):
        plan = self._plan(adk_env, tmp_path, mode="iso")
        plan["recovery_tool_sha256"] = "0" * 64
        with pytest.raises(rm.RecoveryMediaError, match="changed after validation"):
            rm.build_media(plan)

    def test_build_failure_reports_error_line(self, adk_env, tmp_path, monkeypatch):
        plan = self._plan(adk_env, tmp_path, mode="iso")
        seen_paths: list[Path] = []

        def fake_execute(script_path: Path, config_path: Path, timeout: int = 7200) -> int:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            Path(config["log_path"]).write_text(
                "[phase] start\nERROR: DISM mount failed with exit code 2\n",
                encoding="utf-8",
            )
            return 1

        monkeypatch.setattr(rm, "execute_build_script", fake_execute)
        with pytest.raises(rm.RecoveryMediaError, match="DISM mount failed"):
            rm.build_media(plan, on_log_path=seen_paths.append)
        assert seen_paths
        shutil.rmtree(seen_paths[0].parent, ignore_errors=True)

    def test_build_rejects_missing_build_file(self, adk_env, tmp_path):
        plan = self._plan(adk_env, tmp_path, mode="iso")
        plan["copype"] = str(tmp_path / "missing.cmd")
        with pytest.raises(rm.RecoveryMediaError, match="Required build file is missing"):
            rm.build_media(plan)

    def test_detects_legacy_amd64_adk_layout(self, tmp_path, monkeypatch):
        root = tmp_path / "OldADK"
        legacy = root / "Windows Preinstallation Environment" / "amd64"
        legacy.mkdir(parents=True)
        (legacy / "copype.cmd").write_text("@echo off\n", encoding="ascii")
        (legacy / "MakeWinPEMedia.cmd").write_text("@echo off\n", encoding="ascii")
        dism_dir = root / "Deployment Tools" / "amd64" / "Dism"
        dism_dir.mkdir(parents=True)
        (dism_dir / "dism.exe").write_bytes(b"dism")
        tool = tmp_path / "tool.exe"
        tool.write_bytes(b"tool")
        monkeypatch.setattr(rm, "_adk_candidates", lambda: [root])
        monkeypatch.setattr(rm, "_is_windows", lambda: True)
        monkeypatch.setenv("GHOSTBACKUP_RECOVERY_TOOL", str(tool))
        status = rm.adk_status()
        assert status["available"] is True
        assert Path(status["copype"]) == legacy / "copype.cmd"

    def test_build_non_windows_rejected(self, adk_env, tmp_path, monkeypatch):
        plan = self._plan(adk_env, tmp_path, mode="iso")
        monkeypatch.setattr(rm, "_is_windows", lambda: False)
        with pytest.raises(rm.RecoveryMediaError, match="only available on Windows"):
            rm.build_media(plan)

    def test_execute_build_script_direct_mode_appends_output(self, tmp_path, monkeypatch):
        script = tmp_path / "build.ps1"
        script.write_text("# script", encoding="utf-8")
        log = tmp_path / "build.log"
        log.write_text("start\n", encoding="utf-8")
        config = tmp_path / "config.json"
        config.write_text(json.dumps({"log_path": str(log)}), encoding="utf-8")
        monkeypatch.setattr(rm, "_is_windows", lambda: True)
        monkeypatch.setattr(rm, "_is_admin", lambda: True)
        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            return SimpleNamespace(returncode=0, stdout="hello", stderr="")

        monkeypatch.setattr(rm.subprocess, "run", fake_run)
        assert rm.execute_build_script(script, config) == 0
        assert "hello" in log.read_text(encoding="utf-8")
        assert captured["args"][0] == "powershell.exe"

    def test_execute_build_script_non_windows_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setattr(rm, "_is_windows", lambda: False)
        with pytest.raises(rm.RecoveryMediaError, match="only available on Windows"):
            rm.execute_build_script(tmp_path / "a.ps1", tmp_path / "a.json")

    @pytest.mark.skipif(sys.platform != "win32", reason="PowerShell is Windows only")
    def test_generated_script_parses_in_powershell(self, tmp_path):
        script = tmp_path / "build-media.ps1"
        script.write_text(rm.build_script_text(), encoding="utf-8")
        command = (
            "$e=$null; "
            f"[System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$null, [ref]$e) | Out-Null; "
            "if ($e.Count -gt 0) { $e | Out-String | Write-Error; exit 1 }"
        )
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
