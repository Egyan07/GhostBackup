"""
vss.py — Client for the GhostBackup VSS snapshot service.

The Rust service `ghostbackup-vss` runs as LocalSystem and creates Windows
Volume Shadow Copies. This module talks to it over a local named pipe with a
shared secret. It also maps normal source paths to the read-only snapshot.

VSS is only available on Windows. On other systems every function fails
softly and the backup falls back to a normal file copy.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("vss")

PIPE_NAME = r"\\.\pipe\ghostbackup-vss-v1"

_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/]")
_VOLUME_RE = re.compile(r"^[A-Za-z]:\\$")
_ID_RE = re.compile(r"^\{?[0-9A-Fa-f-]{8,64}\}?$")

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_ERROR_FILE_NOT_FOUND = 2
_ERROR_PIPE_BUSY = 231


class VssUnavailable(RuntimeError):
    """The service or Windows VSS is not available."""


class VssError(RuntimeError):
    """The service answered with an error."""


# ── Windows API bindings ──────────────────────────────────────────────────────

_kernel32: Any = None
_get_last_error: Any = lambda: 0
if os.name == "nt":
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    _get_last_error = ctypes.get_last_error  # type: ignore[attr-defined]
    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    _kernel32.WaitNamedPipeW.restype = wintypes.BOOL
    _kernel32.WriteFile.argtypes = [
        wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
        wintypes.LPDWORD, wintypes.LPVOID,
    ]
    _kernel32.WriteFile.restype = wintypes.BOOL
    _kernel32.ReadFile.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPDWORD, wintypes.LPVOID,
    ]
    _kernel32.ReadFile.restype = wintypes.BOOL
    _kernel32.PeekNamedPipe.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD,
    ]
    _kernel32.PeekNamedPipe.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
else:  # pragma: no cover - non-Windows fallback
    wintypes = None  # type: ignore[assignment]


def is_windows() -> bool:
    return os.name == "nt"


def pipe_name() -> str:
    return os.environ.get("GHOSTBACKUP_VSS_PIPE", PIPE_NAME)


def token_path() -> Path:
    override = os.environ.get("GHOSTBACKUP_VSS_TOKEN_PATH")
    if override:
        return Path(override)
    program_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    return Path(program_data) / "GhostBackup" / "vss.token"


def volume_for_path(path: str) -> Optional[str]:
    """Return `C:\\` for a local drive path, or None for UNC and relative paths."""
    match = _WIN_DRIVE_RE.match(str(path))
    if not match:
        return None
    return f"{match.group(1).upper()}:\\"


def map_to_shadow(original_path: str, shadow_map: dict[str, str]) -> Optional[str]:
    """Replace the drive root with the matching shadow device root."""
    if not shadow_map:
        return None
    match = _WIN_DRIVE_RE.match(str(original_path))
    if not match:
        return None
    volume = f"{match.group(1).upper()}:\\"
    device = shadow_map.get(volume) or shadow_map.get(volume.lower())
    if not device:
        return None
    rest = str(original_path)[3:].lstrip("\\/").replace("/", "\\")
    return device.rstrip("\\/") + "\\" + rest


def _read_token() -> str:
    try:
        return token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _token_access_issue() -> str:
    """Return empty when the token is readable, else missing/denied/empty."""
    path = token_path()
    if not path.is_file():
        return "missing"
    try:
        content = path.read_text(encoding="utf-8").strip()
    except PermissionError:
        return "denied"
    except OSError:
        return "unreadable"
    return "empty" if not content else ""


def _token_access_message(issue: str) -> str:
    if issue in ("denied", "unreadable"):
        return (
            "VSS token is not readable. Add this Windows user to the "
            "'GhostBackup Users' group, then sign in again."
        )
    if issue == "empty":
        return "VSS token is empty. Run the VSS installer again."
    return "VSS snapshot service is not installed"


def _pipe_request(payload: dict, timeout: float = 120.0) -> dict:
    """Send one JSON line to the service and return the parsed response."""
    if not is_windows():
        raise VssUnavailable("VSS is only available on Windows")
    token = _read_token()
    if not token:
        issue = _token_access_issue()
        if issue in ("denied", "unreadable", "empty"):
            raise VssUnavailable(_token_access_message(issue))
        raise VssUnavailable("VSS snapshot service is not installed")

    name = pipe_name()
    wait_ms = int(max(0.1, min(timeout, 5.0)) * 1000)
    if not _kernel32.WaitNamedPipeW(name, wait_ms):
        err = _get_last_error()
        if err == _ERROR_FILE_NOT_FOUND:
            raise VssUnavailable("VSS snapshot service is not installed or not running")
        if err == _ERROR_PIPE_BUSY:
            raise TimeoutError("VSS snapshot service is busy")
        raise VssUnavailable(f"Could not reach VSS snapshot service (error {err})")

    handle = _kernel32.CreateFileW(
        name, _GENERIC_READ | _GENERIC_WRITE, 0, None, _OPEN_EXISTING, 0, None
    )
    if handle == _INVALID_HANDLE:
        err = _get_last_error()
        raise VssUnavailable(f"Could not open VSS snapshot service (error {err})")

    try:
        request = dict(payload)
        request["token"] = token
        data = (json.dumps(request) + "\n").encode("utf-8")
        written = wintypes.DWORD(0)
        ok = _kernel32.WriteFile(
            handle, data, len(data), ctypes.byref(written), None
        )
        if not ok:
            raise VssUnavailable(
                f"Could not send request to VSS service (error {_get_last_error()})"
            )

        deadline = time.monotonic() + timeout
        buffer = bytearray()
        while b"\n" not in buffer:
            if time.monotonic() > deadline:
                raise TimeoutError("VSS snapshot service did not answer in time")
            available = wintypes.DWORD(0)
            if not _kernel32.PeekNamedPipe(
                handle, None, 0, None, ctypes.byref(available), None
            ):
                raise VssUnavailable(
                    f"Could not read from VSS service (error {_get_last_error()})"
                )
            if available.value == 0:
                time.sleep(0.02)
                continue
            size = min(available.value, 4096)
            chunk = ctypes.create_string_buffer(size)
            read = wintypes.DWORD(0)
            if not _kernel32.ReadFile(
                handle, chunk, size, ctypes.byref(read), None
            ):
                raise VssUnavailable(
                    f"Could not read from VSS service (error {_get_last_error()})"
                )
            if read.value == 0:
                break
            buffer.extend(chunk.raw[: read.value])
    finally:
        _kernel32.CloseHandle(handle)

    line = bytes(buffer).split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
    if not line:
        raise VssError("VSS service returned an empty response")
    try:
        parsed = json.loads(line)
    except json.JSONDecodeError as exc:
        raise VssError(f"VSS service returned an invalid response: {exc}") from exc
    if not isinstance(parsed, dict):
        raise VssError("VSS service returned an invalid response")
    if not parsed.get("ok"):
        raise VssError(parsed.get("error") or "VSS service request failed")
    return parsed


def vss_status(enabled: bool = True, check_service: bool = False) -> dict:
    """Report whether snapshot support can be used, without creating anything."""
    supported = is_windows()
    issue = _token_access_issue() if supported else "missing"
    installed = supported and issue == ""
    reason = ""
    if not supported:
        reason = "VSS is only available on Windows."
    elif not enabled:
        reason = "VSS snapshot is turned off in Backup Config."
    elif issue in ("denied", "unreadable"):
        reason = _token_access_message(issue) + "."
    elif issue == "empty":
        reason = _token_access_message(issue)
    elif not installed:
        reason = "VSS snapshot service is not installed."

    status = {
        "enabled": bool(enabled),
        "supported": supported,
        "installed": installed,
        "available": supported and bool(enabled) and installed,
        "reason": reason,
    }
    if check_service and installed and enabled:
        try:
            response = _pipe_request({"action": "status"}, timeout=3.0)
            status["running"] = True
            status["service_version"] = response.get("version")
        except Exception as exc:
            status["running"] = False
            status["available"] = False
            status["reason"] = f"VSS snapshot service is not running: {exc}"
    return status


def create_shadow_copy(volume: str) -> dict:
    if not _VOLUME_RE.match(volume):
        raise VssError(f"Invalid volume: {volume}")
    response = _pipe_request({"action": "create", "volume": volume})
    if not response.get("id") or not response.get("device"):
        raise VssError("VSS service did not return a snapshot path")
    return {
        "id": response["id"],
        "device": response["device"],
        "mount": response.get("mount") or "",
        "path": response.get("mount") or response["device"],
        "volume": response.get("volume", volume),
    }


def delete_shadow_copy(shadow_id: str) -> None:
    if not _ID_RE.match(shadow_id):
        raise VssError(f"Invalid snapshot id: {shadow_id}")
    _pipe_request({"action": "delete", "id": shadow_id})


def cleanup_stale_snapshots() -> int:
    """Delete snapshots left behind by a crashed or killed run."""
    if not is_windows() or not token_path().is_file():
        return 0
    try:
        response = _pipe_request({"action": "cleanup"}, timeout=120.0)
    except Exception as exc:
        logger.debug(f"VSS cleanup skipped: {exc}")
        return 0
    return int(response.get("removed") or 0)


class ShadowSession:
    """Create one snapshot per source drive and clean them up after the run."""

    def __init__(self, source_paths: list[str], enabled: bool = True):
        self._paths = list(source_paths)
        self.enabled = enabled
        self.reason = ""
        self.errors: list[str] = []
        self.snapshots: list[dict] = []
        self.map: dict[str, str] = {}

    def start(self) -> dict[str, str]:
        self.reason = ""
        self.errors = []
        self.snapshots = []
        self.map = {}
        if not self.enabled:
            self.reason = "VSS snapshot is turned off in Backup Config."
            return {}
        if not is_windows():
            self.reason = "VSS is only available on Windows."
            return {}
        issue = _token_access_issue()
        if issue:
            self.reason = _token_access_message(issue)
            if not self.reason.endswith("."):
                self.reason += "."
            return {}

        volumes = sorted({
            volume for path in self._paths
            if (volume := volume_for_path(path))
        })
        if not volumes:
            self.reason = "No local drive source folders were found."
            return {}

        for volume in volumes:
            try:
                snapshot = create_shadow_copy(volume)
                self.snapshots.append(snapshot)
                self.map[volume] = snapshot.get("path") or snapshot["device"]
            except Exception as exc:
                self.errors.append(f"{volume}: {exc}")
                logger.warning(f"VSS snapshot failed for {volume}: {exc}")

        if not self.map:
            self.reason = self.errors[0] if self.errors else "Could not create a VSS snapshot."
            return {}
        return dict(self.map)

    def stop(self) -> None:
        for snapshot in self.snapshots:
            try:
                delete_shadow_copy(snapshot["id"])
            except Exception as exc:
                logger.warning(f"Could not delete VSS snapshot {snapshot.get('id')}: {exc}")
        self.snapshots = []
        self.map = {}
