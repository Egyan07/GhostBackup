"""recovery_media.py — build Windows PE recovery ISO and USB media.

Uses Microsoft Windows ADK + WinPE add-on tools (`copype`, DISM,
`MakeWinPEMedia`) on the build PC. The recovery media contains the standalone
Rust `ghostbackup-recovery.exe` tool, which restores full disk images from a
GhostBackup store on an attached drive with the typed encryption key.

The build runs elevated because DISM mounts the WinPE image and USB writing
formats a drive. Progress is written to a log file that the API polls.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("recovery_media")

ADK_INSTALL_URL = (
    "https://learn.microsoft.com/windows-hardware/manufacture/desktop/"
    "winpe-install-on-a-running-pc?view=windows-11"
)
MIN_USB_BYTES = 512 * 1024 * 1024
_DRIVE_RE = re.compile(r"^[A-Z]$")


class RecoveryMediaError(RuntimeError):
    """Recovery media build cannot start or cannot continue."""


def _is_windows() -> bool:
    return os.name == "nt"


def default_iso_path() -> Path:
    return Path.home() / "Documents" / "GhostBackup" / "RecoveryMedia" / "GhostBackupRecovery.iso"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest().upper()


def recovery_tool_path() -> Path:
    """Locate the standalone offline restore executable."""
    override = os.environ.get("GHOSTBACKUP_RECOVERY_TOOL")
    if override:
        path = Path(override)
        if not path.is_file():
            raise RecoveryMediaError(
                "The recovery tool set by GHOSTBACKUP_RECOVERY_TOOL was not found."
            )
        if path.stat().st_size <= 0:
            raise RecoveryMediaError(
                "The recovery tool set by GHOSTBACKUP_RECOVERY_TOOL is empty."
            )
        return path
    backend_dir = Path(__file__).resolve().parent
    candidates = [
        backend_dir / "ghostbackup-recovery.exe",
        backend_dir / "bin" / "ghostbackup-recovery.exe",
        backend_dir.parent / "recovery" / "ghostbackup-recovery.exe",
        backend_dir.parent / "recovery-tool" / "target" / "release" / "ghostbackup-recovery.exe",
    ]
    for candidate in candidates:
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    raise RecoveryMediaError(
        "Recovery tool is not built. Run the installer again or build recovery-tool."
    )


# ── Windows ADK detection ─────────────────────────────────────────────────────

def _adk_candidates() -> list[Path]:
    roots: list[Path] = []
    override = os.environ.get("GHOSTBACKUP_ADK_ROOT")
    if override:
        roots.append(Path(override))
    for env_name, fallback in (
        ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        ("ProgramFiles", r"C:\Program Files"),
    ):
        base = os.environ.get(env_name) or fallback
        roots.append(Path(base) / "Windows Kits" / "10" / "Assessment and Deployment Kit")
    return roots


def _find_tool(root: Path, names: list[str]) -> Optional[Path]:
    for name in names:
        candidate = root / name
        if candidate.is_file():
            return candidate
    return None


def adk_status() -> dict:
    """Report whether Windows ADK and the WinPE add-on are ready."""
    platform_supported = _is_windows()
    root_found: Optional[Path] = None
    copype: Optional[Path] = None
    make_media: Optional[Path] = None
    dism: Optional[Path] = None
    for root in _adk_candidates():
        winpe_base = root / "Windows Preinstallation Environment"
        # Current ADK keeps copype.cmd and MakeWinPEMedia.cmd in the WinPE root.
        # Older layouts kept them in the architecture folder.
        for winpe_dir in (winpe_base, winpe_base / "amd64"):
            found_copype = _find_tool(winpe_dir, ["copype.cmd"])
            found_make = _find_tool(
                winpe_dir, ["MakeWinPEMedia.cmd", "MakeWinPEMedia.exe"]
            )
            if found_copype and found_make:
                root_found = root
                copype = found_copype
                make_media = found_make
                dism = _find_tool(
                    root / "Deployment Tools" / "amd64" / "Dism",
                    ["dism.exe"],
                )
                break
        if root_found is not None:
            break
    if dism is None and platform_supported:
        system_dism = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "dism.exe"
        if system_dism.is_file():
            dism = system_dism
    available = bool(platform_supported and copype and make_media and dism)
    tool_available = False
    tool_path = ""
    tool_sha256 = ""
    tool_error = ""
    try:
        tool = recovery_tool_path()
        tool_path = str(tool)
        tool_sha256 = _sha256_file(tool)
        tool_available = bool(tool_sha256)
    except RecoveryMediaError as exc:
        tool_error = str(exc)
    except OSError as exc:
        tool_error = f"Could not read the recovery tool: {exc}"

    if not platform_supported:
        message = "Recovery media build is only available on Windows."
    elif not copype or not make_media or not root_found:
        message = (
            "Windows ADK and the WinPE add-on were not found. Install them, then "
            "restart GhostBackup or click Check again."
        )
    elif not dism:
        message = "DISM was not found. Install the Windows ADK Deployment Tools."
    else:
        message = "Windows ADK and the WinPE add-on are ready."

    return {
        "available": available,
        "platform_supported": platform_supported,
        "root": str(root_found) if root_found else "",
        "copype": str(copype) if copype else "",
        "make_winpe_media": str(make_media) if make_media else "",
        "dism": str(dism) if dism else "",
        "tool_available": tool_available,
        "tool_path": tool_path,
        "tool_sha256": tool_sha256,
        "tool_error": tool_error,
        "install_url": ADK_INSTALL_URL,
        "message": message,
        "default_iso_path": str(default_iso_path()),
        "min_usb_bytes": MIN_USB_BYTES,
    }


# ── Removable drive listing ───────────────────────────────────────────────────

_DRIVES_SCRIPT = (
    "$ErrorActionPreference='Stop';"
    "$rows=@();"
    "Get-Disk | Where-Object { $_.BusType -in @('USB','SD','MMC') } | ForEach-Object {"
    "  $disk=$_;"
    "  Get-Partition -DiskNumber $disk.Number -ErrorAction SilentlyContinue | "
    "Where-Object { $_.DriveLetter } | ForEach-Object {"
    "    $part=$_;"
    "    $vol=Get-Volume -DriveLetter $part.DriveLetter -ErrorAction SilentlyContinue;"
    "    $label=''; if ($vol) { $label=[string]$vol.FileSystemLabel };"
    "    $rows += [pscustomobject]@{"
    "      disk=[int]$disk.Number;"
    "      drive_letter=[string]$part.DriveLetter;"
    "      model=[string]$disk.FriendlyName;"
    "      size=[int64]$disk.Size;"
    "      partition_size=[int64]$part.Size;"
    "      label=$label;"
    "      bus_type=[string]$disk.BusType;"
    "      is_system=[bool]$disk.IsSystem;"
    "      is_boot=[bool]$disk.IsBoot"
    "    }"
    "  }"
    "};"
    "@($rows) | ConvertTo-Json -Depth 4 -Compress"
)


def _normalise_drive_letter(value: Any) -> str:
    text = str(value or "").strip().rstrip(":").strip().upper()
    return text if _DRIVE_RE.match(text) else ""


def _normalise_drive_payload(payload: Any) -> list[dict]:
    items: list[Any]
    if isinstance(payload, dict):
        # A single PowerShell object is serialised as an object, not a list.
        if "drive_letter" in payload or "DriveLetter" in payload:
            items = [payload]
        else:
            items = []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        letter = _normalise_drive_letter(
            item.get("drive_letter", item.get("DriveLetter"))
        )
        if not letter:
            continue
        try:
            disk = int(item.get("disk", item.get("Disk", 0)) or 0)
            size = int(item.get("size", item.get("Size", 0)) or 0)
            partition_size = int(
                item.get("partition_size", item.get("PartitionSize", 0)) or 0
            )
        except (TypeError, ValueError):
            continue
        out.append(
            {
                "disk": disk,
                "drive_letter": letter,
                "model": str(
                    item.get("model", item.get("Model", item.get("FriendlyName", ""))) or ""
                ),
                "size": size,
                "partition_size": partition_size,
                "label": str(item.get("label", item.get("Label", "")) or ""),
                "bus_type": str(item.get("bus_type", item.get("BusType", "")) or ""),
                "is_system": bool(item.get("is_system", item.get("IsSystem", False))),
                "is_boot": bool(item.get("is_boot", item.get("IsBoot", False))),
            }
        )
    out.sort(key=lambda row: row["drive_letter"])
    return out


def list_removable_drives() -> list[dict]:
    """List USB/SD/MMC disk partitions that have a drive letter."""
    if not _is_windows():
        return []
    flags = 0x08000000  # CREATE_NO_WINDOW
    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _DRIVES_SCRIPT,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=flags,
        )
    except Exception as exc:
        raise RecoveryMediaError(f"Could not list removable drives: {exc}") from exc
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "").strip()
        raise RecoveryMediaError(
            f"Could not list removable drives: {message or 'PowerShell failed'}"
        )
    text = (result.stdout or "").strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RecoveryMediaError(f"Could not read the removable drive list: {exc}") from exc
    return _normalise_drive_payload(payload)


# ── Request validation ────────────────────────────────────────────────────────

def validate_build_request(
    mode: Optional[str],
    drive_letter: Optional[str],
    confirm_letter: Optional[str],
    iso_path: Optional[str],
) -> dict:
    """Validate a media build request and return a plan."""
    normalized_mode = str(mode or "both").strip().lower()
    if normalized_mode not in ("iso", "usb", "both"):
        raise RecoveryMediaError("Build mode must be iso, usb, or both")
    requires_usb = normalized_mode in ("usb", "both")
    requires_iso = normalized_mode in ("iso", "both")

    adk = adk_status()
    if not adk["available"]:
        raise RecoveryMediaError(str(adk["message"]))
    if not adk["tool_available"]:
        raise RecoveryMediaError(adk["tool_error"] or "Recovery tool is not built")

    drive = ""
    if requires_usb:
        drive = _normalise_drive_letter(drive_letter)
        confirm = _normalise_drive_letter(confirm_letter)
        if not drive:
            raise RecoveryMediaError("Choose a USB drive")
        if not confirm:
            raise RecoveryMediaError("Type the USB drive letter to confirm")
        if drive != confirm:
            raise RecoveryMediaError("Typed USB drive letter does not match the selected drive")
        drives = list_removable_drives()
        selected = next((d for d in drives if d["drive_letter"] == drive), None)
        if selected is None:
            raise RecoveryMediaError(
                f"USB drive {drive}: was not found in the removable drive list. "
                "Plug it in and refresh."
            )
        if selected.get("is_system") or selected.get("is_boot"):
            raise RecoveryMediaError(f"Refusing to erase drive {drive}: it is a system or boot disk")
        system_drive = (os.environ.get("SystemDrive") or "C:").rstrip(":").strip().upper()
        if drive == system_drive:
            raise RecoveryMediaError(f"Refusing to erase system drive {drive}:")
        size = int(selected.get("size") or 0)
        partition_size = int(selected.get("partition_size") or 0)
        if max(size, partition_size) < MIN_USB_BYTES:
            raise RecoveryMediaError(
                f"USB drive {drive}: is too small. Use a drive with at least 512 MB."
            )

    iso = ""
    if requires_iso:
        iso = str(iso_path or "").strip() or str(default_iso_path())
        path = Path(iso)
        if not path.is_absolute():
            raise RecoveryMediaError("ISO path must be an absolute path")
        if path.suffix.lower() != ".iso":
            raise RecoveryMediaError("ISO path must end with .iso")
        iso = str(path)

    return {
        "mode": normalized_mode,
        "drive_letter": drive,
        "iso_path": iso,
        "copype": adk["copype"],
        "make_winpe_media": adk["make_winpe_media"],
        "dism": adk["dism"],
        "recovery_tool": adk["tool_path"],
        "recovery_tool_sha256": adk["tool_sha256"],
        "adk_root": adk["root"],
    }


# ── Build script and elevated execution ───────────────────────────────────────

_BUILD_SCRIPT = r'''param([Parameter(Mandatory=$true)][string]$ConfigPath)
$ErrorActionPreference = 'Stop'
$config = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
$logPath = [string]$config.log_path

function Write-Log([string]$Message) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $Message
    Add-Content -LiteralPath $logPath -Value $line -Encoding UTF8
}

$mounted = $false
$dism = [string]$config.dism
$mountDir = ''

try {
    Write-Log "[phase] start"
    $copype = [string]$config.copype
    $makeMedia = [string]$config.make_winpe_media
    $tool = [string]$config.recovery_tool
    $workDir = [string]$config.work_dir
    $mode = [string]$config.mode
    $isoPath = [string]$config.iso_path
    $driveLetter = ([string]$config.drive_letter).Trim().TrimEnd(':')

    foreach ($req in @($copype, $makeMedia, $tool, $dism)) {
        if (-not (Test-Path -LiteralPath $req -PathType Leaf)) {
            throw "Required file is missing: $req"
        }
    }

    $adkRoot = [string]$config.adk_root
    $winpeToolsDir = Join-Path $adkRoot 'Windows Preinstallation Environment'
    $adkToolsDir = Join-Path (Join-Path $adkRoot 'Deployment Tools') 'amd64'
    $env:WinPERoot = $winpeToolsDir
    $env:OSCDImgRoot = Join-Path $adkToolsDir 'Oscdimg'
    $env:Path = (Join-Path $adkToolsDir 'Dism') + ';' + $env:OSCDImgRoot + ';' + $env:Path

    if ($mode -in @('usb', 'both')) {
        Write-Log "[phase] checking USB drive $driveLetter"
        $partition = Get-Partition -DriveLetter $driveLetter -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $partition) { throw "USB drive $driveLetter`: was not found." }
        $disk = Get-Disk -Number $partition.DiskNumber
        if ($disk.BusType -notin @('USB', 'SD', 'MMC')) {
            throw "Drive $driveLetter`: is not a USB, SD, or MMC disk."
        }
        if ($disk.IsSystem -or $disk.IsBoot) {
            throw "Drive $driveLetter`: is a system or boot disk. Refusing to erase it."
        }
    }

    $winpeDir = Join-Path $workDir 'WinPE'
    New-Item -ItemType Directory -Path $workDir -Force | Out-Null
    if (Test-Path -LiteralPath $winpeDir) {
        Remove-Item -LiteralPath $winpeDir -Recurse -Force
    }

    Write-Log "[phase] copying WinPE files"
    if (Test-Path -LiteralPath $winpeToolsDir -PathType Container) {
        $copypeProc = Start-Process -FilePath $copype -ArgumentList @('amd64', ('"' + $winpeDir + '"')) -WorkingDirectory $winpeToolsDir -Wait -PassThru -NoNewWindow
    } else {
        $copypeProc = Start-Process -FilePath $copype -ArgumentList @('amd64', ('"' + $winpeDir + '"')) -Wait -PassThru -NoNewWindow
    }
    if ($copypeProc.ExitCode -ne 0) {
        throw "copype failed with exit code $($copypeProc.ExitCode)"
    }

    $bootWim = Join-Path (Join-Path (Join-Path $winpeDir 'media') 'sources') 'boot.wim'
    if (-not (Test-Path -LiteralPath $bootWim -PathType Leaf)) {
        throw "WinPE image was not created: $bootWim"
    }
    $mountDir = Join-Path $winpeDir 'mount'
    New-Item -ItemType Directory -Path $mountDir -Force | Out-Null

    Write-Log "[phase] mounting WinPE image"
    $mountProc = Start-Process -FilePath $dism -ArgumentList @('/Mount-Wim', ('/WimFile:"' + $bootWim + '"'), '/Index:1', ('/MountDir:"' + $mountDir + '"')) -Wait -PassThru -NoNewWindow
    if ($mountProc.ExitCode -ne 0) {
        throw "DISM mount failed with exit code $($mountProc.ExitCode)"
    }
    $mounted = $true

    Write-Log "[phase] adding GhostBackup restore tool"
    $gbDir = Join-Path $mountDir 'GhostBackup'
    New-Item -ItemType Directory -Path $gbDir -Force | Out-Null
    $toolDest = Join-Path $gbDir 'ghostbackup-recovery.exe'
    Copy-Item -LiteralPath $tool -Destination $toolDest -Force
    $expectedToolHash = [string]$config.recovery_tool_sha256
    if (-not $expectedToolHash) { throw "Recovery tool checksum is missing." }
    $actualToolHash = (Get-FileHash -LiteralPath $toolDest -Algorithm SHA256).Hash
    if ($actualToolHash -ne $expectedToolHash) {
        throw "Recovery tool verification failed: the file changed before it was added to WinPE."
    }
    $recoveryCmd = "@echo off`r`nX:\GhostBackup\ghostbackup-recovery.exe`r`necho.`r`npause`r`n"
    Set-Content -LiteralPath (Join-Path $gbDir 'start-recovery.cmd') -Value $recoveryCmd -Encoding ASCII
    $readme = "GhostBackup Recovery`r`n`r`nPlug in the backup drive and the target disk before you start.`r`nThe recovery tool restores a full disk image to a physical disk.`r`nThe restore erases the whole target disk.`r`n"
    Set-Content -LiteralPath (Join-Path $gbDir 'README-RECOVERY.txt') -Value $readme -Encoding UTF8

    $startnet = Join-Path (Join-Path (Join-Path $mountDir 'Windows') 'System32') 'startnet.cmd'
    $marker = 'if exist X:\GhostBackup\start-recovery.cmd call X:\GhostBackup\start-recovery.cmd'
    if (Test-Path -LiteralPath $startnet -PathType Leaf) {
        $existing = Get-Content -LiteralPath $startnet -Raw
        if (-not $existing.Contains($marker)) {
            Add-Content -LiteralPath $startnet -Value $marker -Encoding ASCII
        }
    } else {
        Set-Content -LiteralPath $startnet -Value ("wpeinit`r`n" + $marker + "`r`n") -Encoding ASCII
    }

    Write-Log "[phase] unmounting WinPE image"
    $unmountProc = Start-Process -FilePath $dism -ArgumentList @('/Unmount-Wim', ('/MountDir:"' + $mountDir + '"'), '/Commit') -Wait -PassThru -NoNewWindow
    if ($unmountProc.ExitCode -ne 0) {
        throw "DISM unmount failed with exit code $($unmountProc.ExitCode)"
    }
    $mounted = $false

    if ($mode -in @('iso', 'both')) {
        $isoParent = Split-Path -Parent $isoPath
        if ($isoParent -and -not (Test-Path -LiteralPath $isoParent)) {
            New-Item -ItemType Directory -Path $isoParent -Force | Out-Null
        }
        if (Test-Path -LiteralPath $isoPath) {
            Remove-Item -LiteralPath $isoPath -Force
        }
        Write-Log "[phase] creating ISO"
        if (Test-Path -LiteralPath $winpeToolsDir -PathType Container) {
            $isoProc = Start-Process -FilePath $makeMedia -ArgumentList @('/ISO', '/f', ('"' + $winpeDir + '"'), ('"' + $isoPath + '"')) -WorkingDirectory $winpeToolsDir -Wait -PassThru -NoNewWindow
        } else {
            $isoProc = Start-Process -FilePath $makeMedia -ArgumentList @('/ISO', '/f', ('"' + $winpeDir + '"'), ('"' + $isoPath + '"')) -Wait -PassThru -NoNewWindow
        }
        if ($isoProc.ExitCode -ne 0) {
            throw "MakeWinPEMedia /ISO failed with exit code $($isoProc.ExitCode)"
        }
        $isoItem = Get-Item -LiteralPath $isoPath -ErrorAction SilentlyContinue
        if (-not $isoItem -or $isoItem.Length -le 0) {
            throw "ISO file was not created: $isoPath"
        }
        Write-Log ("ISO created: " + $isoPath)
    }

    if ($mode -in @('usb', 'both')) {
        Write-Log "[phase] writing USB drive $driveLetter"
        if (Test-Path -LiteralPath $winpeToolsDir -PathType Container) {
            $usbProc = Start-Process -FilePath $makeMedia -ArgumentList @('/UFD', '/f', ('"' + $winpeDir + '"'), ($driveLetter + ':')) -WorkingDirectory $winpeToolsDir -Wait -PassThru -NoNewWindow
        } else {
            $usbProc = Start-Process -FilePath $makeMedia -ArgumentList @('/UFD', '/f', ('"' + $winpeDir + '"'), ($driveLetter + ':')) -Wait -PassThru -NoNewWindow
        }
        if ($usbProc.ExitCode -ne 0) {
            throw "MakeWinPEMedia /UFD failed with exit code $($usbProc.ExitCode)"
        }
        $usbBootWim = Join-Path ($driveLetter + ':') 'sources\boot.wim'
        if (-not (Test-Path -LiteralPath $usbBootWim -PathType Leaf)) {
            throw "USB media files were not written to ${driveLetter}:."
        }
        Write-Log ("USB media written: " + $driveLetter + ':')
    }

    if (Test-Path -LiteralPath $winpeDir) {
        try { Remove-Item -LiteralPath $winpeDir -Recurse -Force } catch { }
    }
    Write-Log "[phase] done"
    exit 0
} catch {
    Write-Log ("ERROR: " + $_.Exception.Message)
    if ($mounted -and $dism -and $mountDir) {
        try {
            $discard = Start-Process -FilePath $dism -ArgumentList @('/Unmount-Wim', ('/MountDir:"' + $mountDir + '"'), '/Discard') -Wait -PassThru -NoNewWindow
            Write-Log ("DISM discard exit code: " + $discard.ExitCode)
        } catch { }
    }
    exit 1
}
'''


def build_script_text() -> str:
    return _BUILD_SCRIPT


def read_log_tail(log_path: Optional[Path], lines: int = 25) -> list[str]:
    if log_path is None:
        return []
    try:
        if not Path(log_path).is_file():
            return []
        content = Path(log_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return content.splitlines()[-max(1, lines):]


def _quote_arg(value: str) -> str:
    if not value or any(ch.isspace() for ch in value) or '"' in value:
        return '"' + value.replace('"', '\\"') + '"'
    return value


def _is_admin() -> bool:
    if not _is_windows():
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def _run_elevated_powershell(script_path: Path, config_path: Path, timeout_ms: int) -> int:
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    args = [
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
        "-ConfigPath",
        str(config_path),
    ]
    params = " ".join(_quote_arg(arg) for arg in args)

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)  # type: ignore[attr-defined]
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    info = ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(ShellExecuteInfo)
    info.fMask = 0x00000040 | 0x00000100  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.hwnd = None
    info.lpVerb = "runas"
    info.lpFile = "powershell.exe"
    info.lpParameters = params
    info.lpDirectory = None
    info.nShow = 0
    ok = shell32.ShellExecuteExW(ctypes.byref(info))
    if not ok:
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        if error == 1223:
            raise RecoveryMediaError("Administrator approval was cancelled.")
        raise RecoveryMediaError(f"Could not start the build (Windows error {error})")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = info.hProcess
    try:
        wait = kernel32.WaitForSingleObject(handle, int(timeout_ms))
        if wait == 0x102:  # WAIT_TIMEOUT
            raise RecoveryMediaError(
                "The recovery media build timed out. Check the build log."
            )
        if wait != 0:
            raise RecoveryMediaError("Could not wait for the recovery media build.")
        exit_code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            raise RecoveryMediaError("Could not read the recovery media build result.")
        return int(exit_code.value)
    finally:
        if handle:
            kernel32.CloseHandle(handle)


def execute_build_script(script_path: Path, config_path: Path, timeout: int = 7200) -> int:
    """Run the generated PowerShell build script, elevated when needed."""
    if not _is_windows():
        raise RecoveryMediaError("Recovery media build is only available on Windows")
    log_path: Optional[Path] = None
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        if isinstance(cfg, dict) and cfg.get("log_path"):
            log_path = Path(str(cfg["log_path"]))
    except Exception:
        log_path = None

    if os.environ.get("GHOSTBACKUP_RECOVERY_MEDIA_DIRECT") == "1" or _is_admin():
        args = [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
            "-ConfigPath",
            str(config_path),
        ]
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=0x08000000,
            )
        except subprocess.TimeoutExpired as exc:
            raise RecoveryMediaError(
                "The recovery media build timed out. Check the build log."
            ) from exc
        output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        if output and log_path is not None:
            try:
                with log_path.open("a", encoding="utf-8") as handle:
                    handle.write("\n" + output + "\n")
            except OSError:
                pass
        return int(proc.returncode)

    return _run_elevated_powershell(script_path, config_path, timeout_ms=timeout * 1000)


def build_media(
    plan: dict,
    on_log_path: Optional[Callable[[Path], None]] = None,
) -> dict:
    """Create the work files and run the Windows PE media build."""
    if not _is_windows():
        raise RecoveryMediaError("Recovery media build is only available on Windows")
    for key in ("copype", "make_winpe_media", "dism", "recovery_tool", "adk_root"):
        value = str(plan.get(key) or "")
        if key == "adk_root":
            if not value or not Path(value).is_dir():
                raise RecoveryMediaError(f"Required build folder is missing: {value or key}")
        elif not value or not Path(value).is_file():
            raise RecoveryMediaError(f"Required build file is missing: {value or key}")

    tool_path = Path(str(plan.get("recovery_tool") or ""))
    try:
        tool_sha256 = _sha256_file(tool_path)
    except OSError as exc:
        raise RecoveryMediaError(f"Could not read the recovery tool: {exc}") from exc
    plan_sha256 = str(plan.get("recovery_tool_sha256") or "").upper()
    if plan_sha256 and plan_sha256 != tool_sha256:
        raise RecoveryMediaError(
            "The recovery tool changed after validation. Check the file and try again."
        )

    work_dir = Path(tempfile.mkdtemp(prefix="ghostbackup-recovery-"))
    log_path = work_dir / "build.log"
    script_path = work_dir / "build-media.ps1"
    config_path = work_dir / "build-config.json"
    winpe_dir = work_dir / "WinPE"
    iso_path = str(plan.get("iso_path") or "")
    mode = str(plan.get("mode", "both"))

    script_path.write_text(_BUILD_SCRIPT, encoding="utf-8")
    config = {
        "mode": mode,
        "drive_letter": plan.get("drive_letter", ""),
        "iso_path": iso_path,
        "copype": plan.get("copype", ""),
        "make_winpe_media": plan.get("make_winpe_media", ""),
        "dism": plan.get("dism", ""),
        "recovery_tool": plan.get("recovery_tool", ""),
        "recovery_tool_sha256": tool_sha256,
        "adk_root": plan.get("adk_root", ""),
        "work_dir": str(work_dir),
        "winpe_dir": str(winpe_dir),
        "log_path": str(log_path),
    }
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    log_path.write_text("Recovery media build starting...\n", encoding="utf-8")
    if on_log_path is not None:
        on_log_path(log_path)

    try:
        exit_code = execute_build_script(script_path, config_path)
    except Exception:
        raise
    if exit_code != 0:
        tail = read_log_tail(log_path, 5)
        last_error = ""
        for line in reversed(tail):
            if "ERROR:" in line:
                last_error = line.split("ERROR:", 1)[1].strip()
                break
        detail = last_error or f"exit code {exit_code}"
        raise RecoveryMediaError(
            f"Recovery media build failed: {detail}. Log: {log_path}"
        )

    iso_sha256 = ""
    if mode in ("iso", "both"):
        iso_file = Path(iso_path)
        if not iso_file.is_file() or iso_file.stat().st_size <= 0:
            raise RecoveryMediaError(
                f"Recovery media build finished but the ISO file was not created: {iso_path}"
            )
        try:
            iso_sha256 = _sha256_file(iso_file)
        except OSError as exc:
            raise RecoveryMediaError(f"Could not read the ISO file: {exc}") from exc

    return {
        "mode": mode,
        "drive_letter": plan.get("drive_letter", ""),
        "iso_path": iso_path,
        "iso_sha256": iso_sha256,
        "work_dir": str(work_dir),
        "log_path": str(log_path),
        "log_tail": read_log_tail(log_path, 25),
    }
