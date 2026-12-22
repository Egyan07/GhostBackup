"""images.py — full disk images and bare-metal restore.

The Rust `ghostbackup-imaging` helper runs with administrator rights for one
job and does raw disk reads and writes. It only writes to the selected target
disk and refuses the disk that holds Windows. Image data is split into
content-defined chunks, compressed, encrypted, and stored in the normal chunk
store. A recipe file maps disk ranges to the chunk stream.
"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from chunk_store import (
    AVG_CHUNK_BYTES,
    storage_available,
    write_recipe,
)
from ransomware import is_backups_paused
from utils import fmt_bytes

logger = logging.getLogger("images")

IMAGE_BLOCK_BYTES = 4 * 1024 * 1024
IMAGE_CHUNK_AVG = 4 * 1024 * 1024
RECIPE_FORMAT = "gbimage1"
IMAGES_DIR = Path(".ghostbackup") / "images"
MAX_READ_BYTES = 16 * 1024 * 1024
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_KEY_FP_RE = re.compile(r"^(?:plain|[0-9a-f]{16})$")
_SHADOW_PREFIX = r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy"


class ImageError(RuntimeError):
    """Full image creation, verification, or restore cannot continue."""


# ── Small config coercions ────────────────────────────────────────────────────

def _cfg_str(cfg: Any, name: str, default: str = "") -> str:
    value = getattr(cfg, name, default)
    return value.strip() if isinstance(value, str) else default


def _cfg_bool(cfg: Any, name: str, default: bool) -> bool:
    value = getattr(cfg, name, default)
    return value if isinstance(value, bool) else default


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


# ── Disk metadata from Windows ────────────────────────────────────────────────

_DISK_SCRIPT = (
    "$ErrorActionPreference='Stop';"
    "$disks = @(Get-Disk | Select-Object Number,FriendlyName,SerialNumber,Size,IsSystem,"
    "PartitionStyle,LogicalSectorSize);"
    "$parts = @(Get-Partition | Select-Object DiskNumber,PartitionNumber,DriveLetter,Offset,"
    "Size,Type);"
    "@{disks=$disks;partitions=$parts} | ConvertTo-Json -Depth 4 -Compress"
)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _normalise_drive(value: Any) -> str:
    text = str(value or "").strip().rstrip(":").upper()
    if len(text) == 1 and text.isalpha():
        return f"{text}:"
    return ""


def _normalise_disks_payload(payload: Any) -> list[dict]:
    if not isinstance(payload, dict):
        raise ImageError("Disk list has an unexpected format")
    raw_disks = _as_list(payload.get("disks"))
    raw_parts = _as_list(payload.get("partitions"))
    parts_by_disk: dict[int, list[dict]] = {}
    for item in raw_parts:
        if not isinstance(item, dict):
            continue
        disk_no = _to_int(item.get("DiskNumber"), -1)
        if disk_no < 0:
            continue
        parts_by_disk.setdefault(disk_no, []).append(
            {
                "number": _to_int(item.get("PartitionNumber")),
                "offset": _to_int(item.get("Offset")),
                "size": _to_int(item.get("Size")),
                "drive": _normalise_drive(item.get("DriveLetter")),
                "type": str(item.get("Type") or ""),
            }
        )

    disks: list[dict] = []
    for item in raw_disks:
        if not isinstance(item, dict):
            continue
        disk_no = _to_int(item.get("Number"), -1)
        if disk_no < 0:
            continue
        size = _to_int(item.get("Size"))
        if size <= 0:
            continue
        sector_size = _to_int(item.get("LogicalSectorSize"), 0)
        if sector_size not in (512, 4096):
            sector_size = 512
        partitions = sorted(parts_by_disk.get(disk_no, []), key=lambda p: p["offset"])
        disks.append(
            {
                "disk": disk_no,
                "model": str(item.get("FriendlyName") or "").strip(),
                "serial": str(item.get("SerialNumber") or "").strip(),
                "size": size,
                "sector_size": sector_size,
                "is_system": bool(item.get("IsSystem")),
                "partition_style": str(item.get("PartitionStyle") or "").strip(),
                "partitions": partitions,
            }
        )
    disks.sort(key=lambda d: d["disk"])
    return disks


def list_disks() -> list[dict]:
    """List physical disks and partitions with PowerShell storage cmdlets."""
    if os.name != "nt":
        return []
    flags = 0x08000000 if os.name == "nt" else 0
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _DISK_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=flags,
        )
    except Exception as exc:
        raise ImageError(f"Could not list disks: {exc}") from exc
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "").strip()
        raise ImageError(f"Could not list disks: {message or 'PowerShell failed'}")
    text = (result.stdout or "").strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ImageError(f"Could not read the disk list: {exc}") from exc
    return _normalise_disks_payload(payload)


# ── Elevated helper client ────────────────────────────────────────────────────

def helper_path() -> Path:
    override = os.environ.get("GHOSTBACKUP_IMAGING_HELPER")
    if override:
        return Path(override)
    backend_dir = Path(__file__).resolve().parent
    candidates = [
        backend_dir / "ghostbackup-imaging.exe",
        backend_dir / "bin" / "ghostbackup-imaging.exe",
        backend_dir.parent / "imaging" / "ghostbackup-imaging.exe",
        backend_dir.parent / "imaging-helper" / "target" / "release" / "ghostbackup-imaging.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ImageError(
        "Imaging helper is not built. Run the installer again or build imaging-helper."
    )


def _is_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def _launch_helper(executable: Path, port: int, token: str) -> Any:
    """Start the helper elevated and return a handle object for later cleanup."""
    args = ["--port", str(port), "--token", token]
    if os.name != "nt":
        raise ImageError("Full disk imaging is only available on Windows")

    direct = os.environ.get("GHOSTBACKUP_IMAGING_DIRECT") == "1" or _is_admin()
    if direct:
        flags = 0x08000000  # CREATE_NO_WINDOW
        proc = subprocess.Popen(
            [str(executable), *args],
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"kind": "process", "proc": proc}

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

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)  # type: ignore[attr-defined]
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    info = ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(ShellExecuteInfo)
    info.fMask = 0x00000040 | 0x00000100  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.hwnd = None
    info.lpVerb = "runas"
    info.lpFile = str(executable)
    info.lpParameters = " ".join(args)
    info.lpDirectory = None
    info.nShow = 0  # SW_HIDE
    ok = shell32.ShellExecuteExW(ctypes.byref(info))
    if not ok:
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        if error == 1223:
            raise ImageError("Administrator approval was cancelled")
        raise ImageError(f"Could not start the imaging helper (Windows error {error})")
    return {"kind": "shell", "handle": info.hProcess}


def _release_helper_handle(handle: Any) -> None:
    if not handle:
        return
    try:
        if handle.get("kind") == "process":
            proc = handle.get("proc")
            if proc is not None and proc.poll() is None:
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.terminate()
        elif handle.get("kind") == "shell":
            h_process = handle.get("handle")
            if h_process:
                ctypes.windll.kernel32.CloseHandle(h_process)  # type: ignore[attr-defined]
    except Exception:
        pass
    finally:
        if isinstance(handle, dict):
            handle.clear()


class ImagingHelper:
    """Talk to one elevated imaging helper process over loopback TCP."""

    def __init__(self, executable: Optional[Path] = None):
        self._executable = executable or helper_path()
        self._server: Optional[socket.socket] = None
        self._sock: Optional[socket.socket] = None
        self._reader: Any = None
        self._handle: Any = None
        self._closed = False
        self._connect()

    def _connect(self) -> None:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(180.0)
        self._server = server
        port = int(server.getsockname()[1])
        token = secrets.token_urlsafe(32)
        try:
            self._handle = _launch_helper(self._executable, port, token)
            conn, _ = server.accept()
        except socket.timeout as exc:
            self._force_close()
            raise ImageError(
                "The imaging helper did not start. Approve the Windows administrator prompt."
            ) from exc
        except Exception:
            self._force_close()
            raise
        self._sock = conn
        conn.settimeout(3600.0)
        self._reader = conn.makefile("rb")
        try:
            self._send({"token": token})
            response = self._read_json()
            if not response.get("ok"):
                raise ImageError(str(response.get("error") or "Imaging helper refused the request"))
        except Exception:
            self.close()
            raise

    def _send(self, payload: dict) -> None:
        if self._sock is None:
            raise ImageError("Imaging helper is not connected")
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            self._sock.sendall(data)
        except OSError as exc:
            raise ImageError(f"Could not send to the imaging helper: {exc}") from exc

    def _read_json(self) -> dict:
        if self._reader is None:
            raise ImageError("Imaging helper is not connected")
        try:
            line = self._reader.readline()
        except OSError as exc:
            raise ImageError(f"Could not read from the imaging helper: {exc}") from exc
        if not line:
            raise ImageError("The imaging helper disconnected")
        try:
            parsed = json.loads(line.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ImageError(f"Invalid answer from the imaging helper: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ImageError("Invalid answer from the imaging helper")
        return parsed

    def _request(self, payload: dict) -> dict:
        self._send(payload)
        response = self._read_json()
        if not response.get("ok"):
            raise ImageError(str(response.get("error") or "Imaging helper request failed"))
        return response

    def read(
        self,
        source: str,
        *,
        disk: Optional[int] = None,
        device: Optional[str] = None,
        offset: int = 0,
        length: int = 0,
    ) -> bytes:
        if length <= 0 or length > MAX_READ_BYTES:
            raise ImageError("Invalid read length for the imaging helper")
        request: dict[str, Any] = {
            "cmd": "read",
            "source": source,
            "offset": int(offset),
            "length": int(length),
        }
        if source == "disk":
            request["disk"] = int(disk if disk is not None else 0)
        elif source == "shadow":
            request["device"] = str(device or "")
        else:
            raise ImageError("Read source must be disk or shadow")
        self._send(request)
        response = self._read_json()
        if not response.get("ok"):
            raise ImageError(str(response.get("error") or "Imaging helper read failed"))
        expected = _to_int(response.get("length"))
        if expected != length:
            raise ImageError("Imaging helper returned an unexpected read length")
        try:
            data = self._reader.read(expected)
        except OSError as exc:
            raise ImageError(f"Could not read image source data: {exc}") from exc
        if not isinstance(data, (bytes, bytearray)) or len(data) != expected:
            raise ImageError("Imaging helper closed the connection during a read")
        return bytes(data)

    def open_target(
        self,
        kind: str,
        *,
        size: int,
        disk: Optional[int] = None,
        volumes: Optional[list[str]] = None,
        path: Optional[str] = None,
    ) -> dict:
        payload: dict[str, Any] = {"cmd": "open_target", "kind": kind, "size": int(size)}
        if disk is not None:
            payload["disk"] = int(disk)
        if volumes is not None:
            payload["volumes"] = list(volumes)
        if path is not None:
            payload["path"] = str(path)
        return self._request(payload)

    def write(self, offset: int, data: bytes) -> None:
        if not data:
            return
        if len(data) > MAX_READ_BYTES:
            raise ImageError("Write data is too large for one request")
        header = json.dumps(
            {"cmd": "write", "offset": int(offset), "length": len(data)},
            separators=(",", ":"),
        ).encode("utf-8") + b"\n"
        if self._sock is None:
            raise ImageError("Imaging helper is not connected")
        try:
            self._sock.sendall(header)
            self._sock.sendall(data)
        except OSError as exc:
            raise ImageError(f"Could not send restore data: {exc}") from exc
        response = self._read_json()
        if not response.get("ok"):
            raise ImageError(str(response.get("error") or "Imaging helper write failed"))

    def zero(self, offset: int, length: int) -> None:
        if length <= 0:
            return
        self._request({"cmd": "zero", "offset": int(offset), "length": int(length)})

    def close_target(self) -> None:
        if self._closed:
            return
        self._request({"cmd": "close_target"})

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._sock is not None:
                try:
                    self._request({"cmd": "shutdown"})
                except Exception:
                    pass
        finally:
            try:
                if self._reader is not None:
                    self._reader.close()
            except Exception:
                pass
            try:
                if self._sock is not None:
                    self._sock.close()
            except Exception:
                pass
            self._force_close()

    def _force_close(self) -> None:
        try:
            if self._server is not None:
                self._server.close()
        except Exception:
            pass
        self._server = None
        _release_helper_handle(self._handle)
        self._handle = None


# ── Image helpers ─────────────────────────────────────────────────────────────

def _chunk_store_for(syncer: Any, cfg: Any, manifest: Any, chunk_store_cls: Any) -> Any:
    store = getattr(syncer, "_chunk_store", None)
    if store is not None:
        return store
    crypto = getattr(syncer, "_crypto", None)
    if crypto is None:
        raise ImageError("Backup encryption helper is not available")
    return chunk_store_cls(cfg, crypto, manifest)


def _chunk_stream(avg_size: int) -> Any:
    try:
        import ghostbackup_storage as engine  # type: ignore[import-not-found]
    except Exception as exc:  # pragma: no cover - extension is built by install scripts
        raise ImageError("Storage engine is not available") from exc
    try:
        return engine.ChunkStream(avg_size)
    except Exception as exc:
        raise ImageError(f"Could not start the chunk stream: {exc}") from exc


def _image_roots(syncer: Any) -> Optional[list[Path]]:
    roots_fn = getattr(syncer, "_chunk_roots", None)
    if callable(roots_fn):
        try:
            roots = roots_fn()
            if isinstance(roots, list) and roots:
                return [Path(r) for r in roots]
        except Exception:
            pass
    return None


def _write_image_recipe(
    cfg: Any,
    primary: Path,
    recipe: dict,
    secondary: Optional[Path] = None,
) -> None:
    write_recipe(primary, recipe, secondary)


def recipe_hkdf_salt(cfg: Any) -> str:
    """Return the image recipe HKDF salt as URL-safe base64.

    The salt is public key-derivation data, not a secret. Offline recovery needs
    it to derive the same AES key from the typed encryption key.
    """
    raw: Any = None
    try:
        raw = cfg.hkdf_salt
    except Exception:
        raw = None
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raw = b"ghostbackup-stream-v1"
    return base64.urlsafe_b64encode(bytes(raw)).decode("ascii")


def _parse_image_recipe(raw: bytes) -> dict:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ImageError(f"Could not read the image recipe: {exc}") from exc
    if not isinstance(data, dict) or data.get("format") != RECIPE_FORMAT:
        raise ImageError("Invalid image recipe format")
    disk_size = data.get("disk_size")
    if isinstance(disk_size, bool) or not isinstance(disk_size, int) or disk_size <= 0:
        raise ImageError("Invalid image disk size")
    sector_size = data.get("sector_size", 512)
    if sector_size not in (512, 4096):
        raise ImageError("Invalid image sector size")

    raw_extents = data.get("extents")
    raw_chunks = data.get("chunks")
    if not isinstance(raw_extents, list) or not isinstance(raw_chunks, list):
        raise ImageError("Invalid image recipe lists")
    extents: list[dict] = []
    previous_end = 0
    stream_cursor = 0
    for item in raw_extents:
        if not isinstance(item, dict):
            raise ImageError("Invalid image extent")
        raw_offset = item.get("disk_offset")
        raw_length = item.get("length")
        raw_stream = item.get("stream_offset")
        if (
            isinstance(raw_offset, bool)
            or not isinstance(raw_offset, int)
            or isinstance(raw_length, bool)
            or not isinstance(raw_length, int)
            or isinstance(raw_stream, bool)
            or not isinstance(raw_stream, int)
        ):
            raise ImageError("Invalid image extent value")
        disk_offset = int(raw_offset)
        length = int(raw_length)
        stream_offset = int(raw_stream)
        if disk_offset < 0 or length <= 0 or disk_offset + length > disk_size:
            raise ImageError("Image extent is outside the disk")
        if disk_offset < previous_end:
            raise ImageError("Image extents overlap or are out of order")
        if stream_offset != stream_cursor:
            raise ImageError("Image extent stream offsets do not line up")
        extents.append(
            {"disk_offset": disk_offset, "length": length, "stream_offset": stream_offset}
        )
        previous_end = disk_offset + length
        stream_cursor += length

    chunks: list[dict] = []
    chunk_bytes = 0
    for entry in raw_chunks:
        if not isinstance(entry, dict):
            raise ImageError("Invalid image chunk entry")
        hash_hex = entry.get("hash")
        key_fp = entry.get("key_fingerprint")
        size = entry.get("size")
        if not isinstance(hash_hex, str) or not _HASH_RE.match(hash_hex):
            raise ImageError("Invalid image chunk hash")
        if not isinstance(key_fp, str) or not _KEY_FP_RE.match(key_fp):
            raise ImageError("Invalid image chunk key fingerprint")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ImageError("Invalid image chunk size")
        chunks.append({"hash": hash_hex, "key_fingerprint": key_fp, "size": size})
        chunk_bytes += size
    if chunk_bytes != stream_cursor:
        raise ImageError("Image chunks do not match the image data length")
    return {
        "format": RECIPE_FORMAT,
        "disk_size": disk_size,
        "sector_size": sector_size,
        "extents": extents,
        "chunks": chunks,
    }


def _load_image_recipe(manifest: Any, image: dict) -> dict:
    recipe_path = image.get("recipe_path")
    if not isinstance(recipe_path, str) or not recipe_path:
        raise ImageError("Image has no recipe file")
    path = Path(recipe_path)
    if not path.is_file():
        raise ImageError(f"Image recipe file is missing: {recipe_path}")
    try:
        recipe = _parse_image_recipe(path.read_bytes())
    except OSError as exc:
        raise ImageError(f"Could not read the image recipe: {exc}") from exc
    if _to_int(recipe["disk_size"]) != _to_int(image.get("disk_size")):
        raise ImageError("Image recipe disk size does not match the manifest")
    db_chunks = manifest.get_image_chunks(int(image["id"]))
    if not isinstance(db_chunks, list) or len(db_chunks) != len(recipe["chunks"]):
        raise ImageError("Image manifest chunk list does not match the recipe")
    for index, (db_chunk, rec_chunk) in enumerate(zip(db_chunks, recipe["chunks"])):
        if (
            db_chunk.get("chunk_hash") != rec_chunk["hash"]
            or db_chunk.get("key_fingerprint") != rec_chunk["key_fingerprint"]
            or _to_int(db_chunk.get("size")) != rec_chunk["size"]
        ):
            raise ImageError(f"Image chunk reference {index} does not match the recipe")
    return recipe


def _build_regions(
    disk: dict,
    *,
    source_disk: int,
    snapshot_create: Callable[[str], dict],
) -> tuple[list[dict], list[dict]]:
    disk_size = _to_int(disk.get("size"))
    if disk_size <= 0:
        raise ImageError("Source disk size is invalid")
    parts = disk.get("partitions")
    if not isinstance(parts, list):
        parts = []
    clean_parts: list[dict] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        offset = _to_int(part.get("offset"))
        size = _to_int(part.get("size"))
        if offset < 0 or size <= 0 or offset + size > disk_size:
            raise ImageError("Source disk has a partition outside the disk")
        clean_parts.append(
            {
                "offset": offset,
                "size": size,
                "drive": _normalise_drive(part.get("drive")),
            }
        )
    clean_parts.sort(key=lambda p: p["offset"])
    for previous, current in zip(clean_parts, clean_parts[1:]):
        if previous["offset"] + previous["size"] > current["offset"]:
            raise ImageError("Source disk partitions overlap")

    regions: list[dict] = []
    snapshots: list[dict] = []
    cursor = 0
    for part in clean_parts:
        if part["offset"] > cursor:
            regions.append(
                {
                    "disk_offset": cursor,
                    "length": part["offset"] - cursor,
                    "source": "disk",
                    "disk": source_disk,
                    "device": "",
                    "source_offset": cursor,
                }
            )
        drive = part["drive"]
        if drive:
            volume = drive + "\\"
            try:
                snapshot = snapshot_create(volume)
            except Exception as exc:
                raise ImageError(
                    f"Could not make a VSS snapshot of {volume}: {exc}"
                ) from exc
            device = snapshot.get("device") if isinstance(snapshot, dict) else ""
            if not isinstance(device, str) or not device.startswith(_SHADOW_PREFIX):
                raise ImageError(f"VSS returned an invalid device for {volume}")
            snapshots.append(snapshot)
            regions.append(
                {
                    "disk_offset": part["offset"],
                    "length": part["size"],
                    "source": "shadow",
                    "disk": source_disk,
                    "device": device,
                    "source_offset": 0,
                }
            )
        else:
            regions.append(
                {
                    "disk_offset": part["offset"],
                    "length": part["size"],
                    "source": "disk",
                    "disk": source_disk,
                    "device": "",
                    "source_offset": part["offset"],
                }
            )
        cursor = part["offset"] + part["size"]
    if cursor < disk_size:
        regions.append(
            {
                "disk_offset": cursor,
                "length": disk_size - cursor,
                "source": "disk",
                "disk": source_disk,
                "device": "",
                "source_offset": cursor,
            }
        )
    if not regions and disk_size > 0:
        regions.append(
            {
                "disk_offset": 0,
                "length": disk_size,
                "source": "disk",
                "disk": source_disk,
                "device": "",
                "source_offset": 0,
            }
        )
    return regions, snapshots


def _select_source_disk(disks: list[dict], source_disk: Optional[int]) -> dict:
    if not disks:
        raise ImageError("No physical disks were found")
    if source_disk is None:
        for disk in disks:
            if disk.get("is_system"):
                return disk
        raise ImageError("The system disk was not found. Pick a source disk.")
    for disk in disks:
        if _to_int(disk.get("disk"), -1) == int(source_disk):
            return disk
    raise ImageError(f"Disk {source_disk} was not found")


# ── Create, verify, restore ───────────────────────────────────────────────────

def create_image(
    cfg: Any,
    manifest: Any,
    syncer: Any,
    *,
    source_disk: Optional[int] = None,
    helper: Any = None,
    disk_listing: Optional[Callable[[], list[dict]]] = None,
    snapshot_create: Optional[Callable[[str], dict]] = None,
    snapshot_delete: Optional[Callable[[str], None]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> dict:
    """Create one full disk image and store it as encrypted chunks."""
    if is_backups_paused(manifest):
        raise ImageError(
            "Backups are paused after a possible ransomware attack. "
            "Check your files, then click Resume backups in Settings."
        )
    if not storage_available():
        raise ImageError("Storage engine is not available")
    ssd = _cfg_str(cfg, "ssd_path")
    if not ssd:
        raise ImageError("Backup SSD path is not configured")

    from chunk_store import ChunkStore
    from vss import create_shadow_copy, delete_shadow_copy

    chunk_store = _chunk_store_for(syncer, cfg, manifest, ChunkStore)
    disk_lister = disk_listing or list_disks
    snap_create = snapshot_create or create_shadow_copy
    snap_delete = snapshot_delete or delete_shadow_copy
    own_helper = helper is None
    active_helper = helper if helper is not None else ImagingHelper()

    snapshots: list[dict] = []
    image_id: Optional[int] = None
    recipe_path: Optional[Path] = None
    started = time.monotonic()
    try:
        disks = disk_lister()
        disk = _select_source_disk(disks, source_disk)
        disk_number = _to_int(disk.get("disk"), -1)
        disk_size = _to_int(disk.get("size"))
        sector_size = _to_int(disk.get("sector_size"), 512)
        regions, snapshots = _build_regions(
            disk, source_disk=disk_number, snapshot_create=snap_create
        )

        image_id = manifest.create_image(
            source_disk=disk_number,
            disk_model=str(disk.get("model") or ""),
            disk_serial=str(disk.get("serial") or ""),
            disk_size=disk_size,
            sector_size=sector_size,
            partition_style=str(disk.get("partition_style") or ""),
            partitions=disk.get("partitions") or [],
        )
        recipe_path = Path(ssd) / IMAGES_DIR / f"image_{image_id}.json"
        secondary = None
        secondary_ssd = _cfg_str(cfg, "secondary_ssd_path")
        if secondary_ssd:
            secondary = Path(secondary_ssd) / IMAGES_DIR / f"image_{image_id}.json"

        stream = _chunk_stream(IMAGE_CHUNK_AVG)
        fp = chunk_store.key_fingerprint
        verify_store = _cfg_bool(cfg, "verify_checksums", True)
        extents: list[dict] = []
        current_extent: Optional[dict] = None
        chunk_meta: list[dict] = []
        stored_bytes = 0
        data_bytes = 0
        stream_pos = 0

        def store_emitted(emitted: Any) -> None:
            nonlocal stored_bytes
            for hash_hex, data in emitted:
                payload = bytes(data)
                hash_text = str(hash_hex)
                existing = chunk_store.get_existing(hash_text, fp)
                if existing is None:
                    meta = chunk_store.store_chunk(hash_text, payload, verify=verify_store)
                    stored_bytes += _to_int(meta.get("stored_size"))
                chunk_meta.append(
                    {"hash": hash_text, "key_fingerprint": fp, "size": len(payload)}
                )

        processed = 0
        total_bytes = disk_size
        for region in regions:
            region_length = _to_int(region["length"])
            offset_in_region = 0
            while offset_in_region < region_length:
                take = min(IMAGE_BLOCK_BYTES, region_length - offset_in_region)
                data = active_helper.read(
                    region["source"],
                    disk=region["disk"],
                    device=region["device"] or None,
                    offset=int(region["source_offset"]) + offset_in_region,
                    length=take,
                )
                if len(data) != take:
                    raise ImageError("The imaging helper returned a short read")
                disk_offset = int(region["disk_offset"]) + offset_in_region
                if data.count(0) == len(data):
                    current_extent = None
                else:
                    if current_extent is None:
                        current_extent = {
                            "disk_offset": disk_offset,
                            "length": 0,
                            "stream_offset": stream_pos,
                        }
                        extents.append(current_extent)
                    current_extent["length"] += take
                    data_bytes += take
                    stream_pos += take
                    store_emitted(stream.feed(data))
                offset_in_region += take
                processed += take
                if progress:
                    progress(min(processed, total_bytes), total_bytes)
        store_emitted(stream.finish())
        manifest.flush()

        recipe = {
            "format": RECIPE_FORMAT,
            "disk_size": disk_size,
            "sector_size": sector_size,
            "disk_model": str(disk.get("model") or ""),
            "disk_serial": str(disk.get("serial") or ""),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "hkdf_salt": recipe_hkdf_salt(cfg),
            "extents": extents,
            "chunks": chunk_meta,
        }
        _write_image_recipe(cfg, recipe_path, recipe, secondary)
        manifest.add_image_chunks(image_id, chunk_meta)
        duration = int(time.monotonic() - started)
        manifest.finalize_image(
            image_id,
            status="success",
            recipe_path=str(recipe_path),
            chunks_count=len(chunk_meta),
            data_bytes=data_bytes,
            stored_bytes=stored_bytes,
            duration_seconds=duration,
        )
        image = manifest.get_image(image_id)
        if not isinstance(image, dict):
            raise ImageError("Could not read the new image record")
        return image
    except Exception as exc:
        message = str(exc) or exc.__class__.__name__
        if image_id is not None:
            try:
                manifest.finalize_image(
                    image_id,
                    status="failed",
                    recipe_path=str(recipe_path) if recipe_path else "",
                    duration_seconds=int(time.monotonic() - started),
                    error=message,
                )
            except Exception:
                pass
            if recipe_path is not None:
                try:
                    recipe_path.unlink(missing_ok=True)
                except OSError:
                    pass
        if isinstance(exc, ImageError):
            raise
        raise ImageError(message) from exc
    finally:
        for snapshot in snapshots:
            snapshot_id = snapshot.get("id") if isinstance(snapshot, dict) else None
            if isinstance(snapshot_id, str) and snapshot_id:
                try:
                    snap_delete(snapshot_id)
                except Exception as cleanup_error:
                    logger.warning(f"Could not delete VSS snapshot {snapshot_id}: {cleanup_error}")
        if own_helper:
            try:
                active_helper.close()
            except Exception:
                pass


def verify_image(
    cfg: Any,
    manifest: Any,
    syncer: Any,
    image_id: int,
    *,
    chunk_store_cls: Any = None,
) -> dict:
    """Read every chunk of one image and check its hash and recipe."""
    if not storage_available():
        raise ImageError("Storage engine is not available")
    image = manifest.get_image(int(image_id))
    if not image:
        raise ImageError(f"Image #{image_id} not found")
    if image.get("status") != "success":
        raise ImageError(f"Image #{image_id} is not complete")
    recipe = _load_image_recipe(manifest, image)
    if chunk_store_cls is None:
        from chunk_store import ChunkStore as chunk_store_cls
    chunk_store = _chunk_store_for(syncer, cfg, manifest, chunk_store_cls)
    roots = _image_roots(syncer)
    checked = 0
    verified_bytes = 0
    for entry in recipe["chunks"]:
        try:
            data = chunk_store.read_chunk(entry["hash"], entry["key_fingerprint"], roots=roots)
        except FileNotFoundError as exc:
            raise ImageError(f"Image chunk is missing: {entry['hash'][:8]}…") from exc
        except Exception as exc:
            raise ImageError(f"Image chunk is damaged: {exc}") from exc
        if len(data) != entry["size"]:
            raise ImageError(f"Image chunk size mismatch at {entry['hash'][:8]}…")
        checked += 1
        verified_bytes += len(data)
    manifest.set_image_verified(int(image_id))
    return {
        "image_id": int(image_id),
        "verified": True,
        "chunks": checked,
        "data_bytes": verified_bytes,
        "data_human": fmt_bytes(verified_bytes),
    }


class _ChunkReaderStream:
    """Read a byte stream from the image chunk list in order."""

    def __init__(self, chunk_store: Any, chunks: list[dict], roots: Optional[list[Path]]):
        self._chunk_store = chunk_store
        self._chunks = iter(chunks)
        self._roots = roots
        self._buffer = b""

    def _fill(self, needed: int) -> None:
        while len(self._buffer) < needed:
            try:
                entry = next(self._chunks)
            except StopIteration as exc:
                raise ImageError("Image data ended before the recipe was complete") from exc
            try:
                data = self._chunk_store.read_chunk(
                    entry["hash"], entry["key_fingerprint"], roots=self._roots
                )
            except FileNotFoundError as exc:
                raise ImageError(f"Image chunk is missing: {entry['hash'][:8]}…") from exc
            except Exception as exc:
                raise ImageError(f"Could not read image chunk: {exc}") from exc
            if len(data) != entry["size"]:
                raise ImageError(f"Image chunk size mismatch at {entry['hash'][:8]}…")
            self._buffer += data

    def read(self, length: int) -> bytes:
        if length <= 0:
            return b""
        self._fill(length)
        data = self._buffer[:length]
        self._buffer = self._buffer[length:]
        return data


def _restore_to_open_target(
    cfg: Any,
    manifest: Any,
    syncer: Any,
    image: dict,
    recipe: Optional[dict],
    image_id: int,
    helper: Any,
    *,
    target_size: int,
    progress: Optional[Callable[[int, int], None]] = None,
    chunk_store_cls: Any = None,
) -> dict:
    if recipe is None:
        recipe = _load_image_recipe(manifest, image)
    if chunk_store_cls is None:
        from chunk_store import ChunkStore as chunk_store_cls
    chunk_store = _chunk_store_for(syncer, cfg, manifest, chunk_store_cls)
    roots = _image_roots(syncer)
    reader = _ChunkReaderStream(chunk_store, recipe["chunks"], roots)
    disk_size = int(recipe["disk_size"])
    cursor = 0
    written = 0

    for extent in recipe["extents"]:
        disk_offset = int(extent["disk_offset"])
        length = int(extent["length"])
        if disk_offset < cursor:
            raise ImageError("Image extents overlap or are out of order")
        if disk_offset > cursor:
            helper.zero(cursor, disk_offset - cursor)
        remaining = length
        position = disk_offset
        while remaining > 0:
            take = min(remaining, IMAGE_BLOCK_BYTES)
            data = reader.read(take)
            helper.write(position, data)
            position += take
            remaining -= take
            written += take
            if progress:
                progress(min(written, disk_size), disk_size)
        cursor = disk_offset + length
    if cursor < disk_size:
        helper.zero(cursor, disk_size - cursor)
    if target_size > disk_size:
        helper.zero(disk_size, target_size - disk_size)
    helper.close_target()
    return {
        "image_id": int(image_id),
        "restored_bytes": disk_size,
        "restored_human": fmt_bytes(disk_size),
        "target_size": target_size,
        "image": manifest.get_image(int(image_id)),
    }


def restore_to_disk(
    cfg: Any,
    manifest: Any,
    syncer: Any,
    image_id: int,
    disk_number: int,
    confirm_disk_number: int,
    *,
    helper: Any = None,
    disk_listing: Optional[Callable[[], list[dict]]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> dict:
    """Restore one image to a physical disk. The disk must not hold Windows."""
    if isinstance(disk_number, bool) or isinstance(confirm_disk_number, bool):
        raise ImageError("Disk numbers must be whole numbers")
    try:
        disk_number_int = int(disk_number)
        confirm_int = int(confirm_disk_number)
    except (TypeError, ValueError) as exc:
        raise ImageError("Disk numbers must be whole numbers") from exc
    if disk_number_int < 0 or confirm_int != disk_number_int:
        raise ImageError("Type the same target disk number to confirm the restore")
    if not storage_available():
        raise ImageError("Storage engine is not available")
    image = manifest.get_image(int(image_id))
    if not image:
        raise ImageError(f"Image #{image_id} not found")
    if image.get("status") != "success":
        raise ImageError(f"Image #{image_id} is not complete")
    recipe = _load_image_recipe(manifest, image)
    disk_lister = disk_listing or list_disks
    disks = disk_lister()
    target_disk = None
    for disk in disks:
        if _to_int(disk.get("disk"), -1) == disk_number_int:
            target_disk = disk
            break
    if target_disk is None:
        raise ImageError(f"Disk {disk_number_int} was not found")
    if target_disk.get("is_system"):
        raise ImageError(
            f"Refusing to restore to disk {disk_number_int}: it holds the running Windows system"
        )
    if _to_int(target_disk.get("size")) < int(recipe["disk_size"]):
        raise ImageError(
            "Target disk is smaller than the image disk. Use a disk with the same size or larger."
        )
    volumes = []
    for part in target_disk.get("partitions") or []:
        if isinstance(part, dict) and part.get("drive"):
            drive = _normalise_drive(part.get("drive"))
            if drive:
                volumes.append(drive)

    own_helper = helper is None
    active_helper = helper if helper is not None else ImagingHelper()
    try:
        opened = active_helper.open_target(
            "disk",
            size=int(recipe["disk_size"]),
            disk=disk_number_int,
            volumes=volumes,
        )
        target_size = _to_int(opened.get("target_size"))
        if target_size <= 0:
            target_size = _to_int(target_disk.get("size"))
        return _restore_to_open_target(
            cfg,
            manifest,
            syncer,
            image,
            recipe,
            int(image_id),
            active_helper,
            target_size=target_size,
            progress=progress,
        )
    except Exception as exc:
        if isinstance(exc, ImageError):
            raise
        raise ImageError(str(exc) or exc.__class__.__name__) from exc
    finally:
        if own_helper:
            try:
                active_helper.close()
            except Exception:
                pass


def restore_to_file(
    cfg: Any,
    manifest: Any,
    syncer: Any,
    image_id: int,
    path: str,
    *,
    kind: str = "file",
    helper: Any = None,
    progress: Optional[Callable[[int, int], None]] = None,
) -> dict:
    """Restore one image to a file target. Used for tests and VHDX restore."""
    if not storage_available():
        raise ImageError("Storage engine is not available")
    image = manifest.get_image(int(image_id))
    if not image:
        raise ImageError(f"Image #{image_id} not found")
    if image.get("status") != "success":
        raise ImageError(f"Image #{image_id} is not complete")
    recipe = _load_image_recipe(manifest, image)
    clean_path = str(path or "").strip()
    if not clean_path:
        raise ImageError("Target file path is required")
    if kind not in ("file", "vhdx"):
        raise ImageError(f"Unsupported restore target kind: {kind}")
    if not Path(clean_path).is_absolute():
        raise ImageError("Target file path must be absolute")
    own_helper = helper is None
    active_helper = helper if helper is not None else ImagingHelper()
    opened_target = False
    try:
        opened = active_helper.open_target(
            kind, size=int(recipe["disk_size"]), path=clean_path
        )
        opened_target = True
        target_size = _to_int(opened.get("target_size"))
        if target_size <= 0:
            target_size = int(recipe["disk_size"])
        result = _restore_to_open_target(
            cfg,
            manifest,
            syncer,
            image,
            recipe,
            int(image_id),
            active_helper,
            target_size=target_size,
            progress=progress,
        )
        result["path"] = clean_path
        return result
    except Exception as exc:
        if opened_target:
            try:
                active_helper.close_target()
            except Exception:
                pass
        if opened_target and kind == "vhdx":
            try:
                partial = Path(clean_path)
                if partial.is_file():
                    partial.unlink()
            except OSError:
                pass
        if isinstance(exc, ImageError):
            raise
        raise ImageError(str(exc) or exc.__class__.__name__) from exc
    finally:
        if own_helper:
            try:
                active_helper.close()
            except Exception:
                pass
