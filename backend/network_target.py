"""Network share helpers for primary and secondary SMB targets.

UNC paths are accepted on Windows. Saved credentials are connected through the
Windows WNetAddConnection2 API, so passwords never appear in a command line.
"""

from __future__ import annotations

import ctypes
import os
import secrets
from pathlib import Path
from typing import Any, Optional

IS_WINDOWS = os.name == "nt"
_ERROR_SESSION_CREDENTIAL_CONFLICT = 1219


class NetworkTargetError(RuntimeError):
    """Raised when a network share target cannot be validated or connected."""


def is_unc_path(path: Optional[str]) -> bool:
    if not isinstance(path, str):
        return False
    return path.startswith("\\\\") or path.startswith("//")


def normalize_unc_path(path: str) -> str:
    normalized = path.replace("/", "\\").rstrip("\\")
    return normalized


def validate_unc_path(path: str) -> str:
    """Validate a UNC path and return its normalized backslash form."""
    normalized = normalize_unc_path(path)
    if not normalized.startswith("\\\\"):
        raise ValueError("Network target must start with \\\\server\\share")
    if normalized.startswith("\\\\?\\"):
        raise ValueError("Extended path prefix is not allowed for a network target")
    if "\x00" in normalized or any(ord(ch) < 32 or ord(ch) == 127 for ch in normalized):
        raise ValueError("Network target contains control characters")
    parts = normalized[2:].split("\\")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise ValueError("Network target must include a server and share name")
    invalid = set('<>:"|?*')
    for part in parts:
        if (
            not part
            or part in (".", "..")
            or any(ch in invalid for ch in part)
        ):
            raise ValueError("Network target contains an invalid server, share or folder name")
    server = parts[0]
    share = parts[1]
    if server in (".", "..") or share in (".", ".."):
        raise ValueError("Network target must include a valid server and share name")
    return normalized


def unc_share_root(path: str) -> str:
    normalized = validate_unc_path(path)
    parts = normalized[2:].split("\\")
    return "\\\\" + parts[0] + "\\" + parts[1]


class _NetResource(ctypes.Structure):
    _fields_ = [
        ("dwScope", ctypes.c_uint32),
        ("dwType", ctypes.c_uint32),
        ("dwDisplayType", ctypes.c_uint32),
        ("dwUsage", ctypes.c_uint32),
        ("lpLocalName", ctypes.c_wchar_p),
        ("lpRemoteName", ctypes.c_wchar_p),
        ("lpComment", ctypes.c_wchar_p),
        ("lpProvider", ctypes.c_wchar_p),
    ]


_WNetAddConnection2W: Any = None
if IS_WINDOWS:
    try:
        _mpr = ctypes.WinDLL("mpr", use_last_error=True)  # type: ignore[attr-defined]
        _WNetAddConnection2W = _mpr.WNetAddConnection2W
        _WNetAddConnection2W.argtypes = [
            ctypes.POINTER(_NetResource),
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_uint32,
        ]
        _WNetAddConnection2W.restype = ctypes.c_uint32
    except OSError:
        _WNetAddConnection2W = None


def _win_error_text(code: int) -> str:
    try:
        formatter = getattr(ctypes, "FormatError", None)
        if formatter is not None:
            message = formatter(code)
            if message:
                return str(message).strip()
    except Exception:
        pass
    return f"Windows error {code}"


def _wnet_add_connection(remote: str, username: str, password: str) -> int:
    if not IS_WINDOWS or _WNetAddConnection2W is None:
        raise NetworkTargetError("Windows SMB connection API is not available")
    resource = _NetResource()
    resource.dwScope = 0
    resource.dwType = 1  # RESOURCETYPE_DISK
    resource.dwDisplayType = 0
    resource.dwUsage = 0
    resource.lpLocalName = None
    resource.lpRemoteName = remote
    resource.lpComment = None
    resource.lpProvider = None
    result = _WNetAddConnection2W(
        ctypes.byref(resource),
        username or None,
        password or None,
        0,
    )
    return int(result)


def smb_connect(path: str, username: str = "", password: str = "") -> None:
    """Connect a Windows SMB share when a username and password are saved.

    Blank credentials use the current Windows session. A missing password for a
    configured username is an error; the user must save the password first.
    """
    normalized = validate_unc_path(path)
    username = (username or "").strip()
    password = password or ""
    if not username:
        # Blank username means the current Windows session; ignore any stale secret.
        return
    if not password:
        raise NetworkTargetError("SMB password is not saved for this target")
    if not IS_WINDOWS:
        raise NetworkTargetError("SMB network share targets are supported on Windows only")
    root = unc_share_root(normalized)
    code = int(_wnet_add_connection(root, username, password))
    if code == 0:
        return
    if code == _ERROR_SESSION_CREDENTIAL_CONFLICT and os.path.exists(normalized):
        return
    raise NetworkTargetError(
        f"Could not connect to SMB share {root}: {_win_error_text(code)} (error {code})"
    )


def probe_target_writable(path: str) -> None:
    """Check that the target folder exists and accepts a small temporary file."""
    target = Path(path)
    if not target.exists():
        raise NetworkTargetError(f"Target folder does not exist: {path}")
    if not target.is_dir():
        raise NetworkTargetError(f"Target path is not a folder: {path}")
    probe = target / f".ghostbackup_write_test_{os.getpid()}_{secrets.token_hex(4)}"
    try:
        with open(probe, "wb") as handle:
            handle.write(b"ok")
    except OSError as exc:
        raise NetworkTargetError(f"Cannot write to target folder {path}: {exc}") from exc
    finally:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
