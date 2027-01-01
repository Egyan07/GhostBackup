"""
syncer.py — GhostBackup Local SSD Syncer

Handles file scanning, encrypted copying, restore, integrity verification,
and pruning of old backups. Supports an optional secondary SSD destination
for 3-2-1 redundancy.
"""

import fnmatch
import json
import logging
import os
import shutil
import struct
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Generator, Iterator, Optional

import psutil
import xxhash

from chunk_store import (
    AVG_CHUNK_BYTES,
    RECIPE_FORMAT,
    SPARSE_HASH_PREFIX,
    SPARSE_MIN_HOLE,
    SPARSE_RECIPE_FORMAT,
    ChunkStore,
    is_sparse_layout,
    iter_file_chunks,
    load_recipe,
    open_sparse_chunker,
    open_sparse_writer,
    recipe_is_sparse,
    remove_empty_dirs,
    sparse_available,
    sparse_hash_layout,
    sparse_hasher,
    sparse_layout_for_path,
    storage_available,
    validate_sparse_ranges,
    write_recipe,
)
from config import CANARY_FILENAME, ConfigManager
from manifest import ManifestDB
from network_target import NetworkTargetError, is_unc_path, local_target_path, smb_connect
from vss import map_to_shadow

logger = logging.getLogger("syncer")

WIN_PATH_PREFIX = "\\\\?\\"

# ── Streaming encryption constants ────────────────────────────────────────────
_STREAM_MAGIC = b"GBENC1"   # header identifying the streaming AES-GCM format
_ENCRYPTION_VERSION = b'\x01'  # version prefix for key rotation support
_NONCE_SIZE = 12             # AES-GCM standard nonce length
_LEN_SIZE = 4                # uint32 big-endian chunk ciphertext length

# Sparse whole-file container: header + data ranges concatenated (encrypted stream or raw).
_SPARSE_MAGIC = b"GBSP1"
_SPARSE_VERSION = b"\x01"
_SPARSE_META_LIMIT = 64 * 1024 * 1024


# ── Encryption helper ─────────────────────────────────────────────────────────

class _CryptoHelper:
    """
    AES-256-GCM streaming encryption/decryption for backup files.

    New backups are encrypted in fixed-size chunks so memory usage stays
    constant regardless of file size.  Legacy Fernet-encrypted files are
    detected automatically and decrypted transparently.
    """

    def __init__(self, key: Optional[bytes], salt: bytes = b"ghostbackup-stream-v1",
                 require_encryption: bool = False):
        self._fernet = None
        self._aesgcm = None
        self._salt   = salt
        if key:
            try:
                import base64
                from cryptography.fernet import Fernet
                from cryptography.hazmat.primitives import hashes
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM
                from cryptography.hazmat.primitives.kdf.hkdf import HKDF

                # Keep Fernet instance for decrypting legacy backup files
                self._fernet = Fernet(key)

                # Derive a 256-bit AES key from the Fernet key material
                raw_key = base64.urlsafe_b64decode(key)
                derived = HKDF(
                    algorithm=hashes.SHA256(),
                    length=32,
                    salt=self._salt,
                    info=b"aesgcm-encrypt",
                ).derive(raw_key)
                self._derived_key = derived  # stored for key_fingerprint — never the raw Fernet key
                self._aesgcm = AESGCM(derived)

                logger.info("Backup encryption: ENABLED (AES-256-GCM streaming)")
            except Exception as e:
                if require_encryption:
                    raise RuntimeError(
                        f"Encryption is required but failed to initialise: {e}"
                    ) from e
                logger.warning(
                    "SECURITY WARNING: Encryption key provided but initialisation "
                    "failed (%s). Backups will proceed UNENCRYPTED because "
                    "require_encryption=False in config. Set encryption.enabled=true "
                    "to enforce encryption.", e,
                )
                self._fernet = None
                self._aesgcm = None
        elif require_encryption:
            raise RuntimeError(
                "Encryption is required but no GHOSTBACKUP_KEY is set. "
                "Set the environment variable or disable require_encryption in config."
            )

    @property
    def enabled(self) -> bool:
        return self._aesgcm is not None

    @property
    def key_fingerprint(self) -> Optional[str]:
        """First 16 hex chars of a SHA-256 hash of the derived AES key — never the key itself."""
        if self._aesgcm is None or not hasattr(self, "_derived_key"):
            return None
        import hashlib
        return hashlib.sha256(self._derived_key).hexdigest()[:16]

    @staticmethod
    def _is_stream_format(path: Path) -> bool:
        """Return True if the file starts with the streaming format header."""
        try:
            with open(path, "rb") as f:
                return f.read(len(_STREAM_MAGIC)) == _STREAM_MAGIC
        except OSError:
            return False

    # ── Encrypt (streaming, constant memory) ──────────────────────────────

    def encrypt_chunks(
        self,
        src_path: Path,
        dst_path: Path,
        chunk_bytes: int,
        on_progress: Optional[Callable] = None,
    ) -> None:
        """Encrypt *src_path* to *dst_path* using AES-256-GCM in fixed-size chunks."""
        if self._aesgcm is None:
            raise AttributeError("Encryption not initialised")
        with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
            fout.write(_STREAM_MAGIC)
            fout.write(_ENCRYPTION_VERSION)
            while True:
                plaintext = fin.read(chunk_bytes)
                if not plaintext:
                    fout.write(struct.pack(">I", 0))  # end-of-stream marker
                    break
                nonce = os.urandom(_NONCE_SIZE)
                ciphertext = self._aesgcm.encrypt(nonce, plaintext, None)
                fout.write(struct.pack(">I", len(ciphertext)))
                fout.write(nonce)
                fout.write(ciphertext)
                if on_progress:
                    on_progress(len(plaintext))

    # ── Decrypt (auto-detects streaming vs legacy Fernet) ─────────────────

    def encrypt_ranges_stream(
        self,
        src_path: Any,
        out_file: Any,
        ranges: list[tuple[int, int]],
        size: int,
        chunk_bytes: int,
        on_progress: Optional[Callable[[int], None]] = None,
    ) -> None:
        """Encrypt only the data ranges into an existing stream file handle."""
        if self._aesgcm is None:
            raise AttributeError("Encryption not initialised")
        out_file.write(_STREAM_MAGIC)
        out_file.write(_ENCRYPTION_VERSION)
        with open(src_path, "rb") as fin:
            cursor = 0
            for offset, length in ranges:
                if offset > cursor:
                    if on_progress:
                        on_progress(offset - cursor)
                    cursor = offset
                fin.seek(offset)
                remaining = length
                while remaining > 0:
                    plaintext = fin.read(min(chunk_bytes, remaining))
                    if not plaintext:
                        raise RuntimeError("Source file changed during backup")
                    nonce = os.urandom(_NONCE_SIZE)
                    ciphertext = self._aesgcm.encrypt(nonce, plaintext, None)
                    out_file.write(struct.pack(">I", len(ciphertext)))
                    out_file.write(nonce)
                    out_file.write(ciphertext)
                    if on_progress:
                        on_progress(len(plaintext))
                    remaining -= len(plaintext)
                cursor = offset + length
            if cursor < size and on_progress:
                on_progress(size - cursor)
        out_file.write(struct.pack(">I", 0))

    def iter_plaintext_stream(self, fin: Any) -> Iterator[bytes]:
        """Yield plaintext chunks from one encrypted stream, starting at its header."""
        if self._aesgcm is None:
            raise RuntimeError("AESGCM decryption not initialised")
        magic = fin.read(len(_STREAM_MAGIC))
        if magic != _STREAM_MAGIC:
            raise RuntimeError("Invalid sparse backup encryption header")
        version = fin.read(len(_ENCRYPTION_VERSION))
        if version != _ENCRYPTION_VERSION:
            raise RuntimeError(f"Unsupported sparse encryption version: {version!r}")
        while True:
            hdr = fin.read(_LEN_SIZE)
            if len(hdr) < _LEN_SIZE:
                raise RuntimeError("Truncated sparse backup data")
            ct_len = struct.unpack(">I", hdr)[0]
            if ct_len == 0:
                return
            nonce = fin.read(_NONCE_SIZE)
            if len(nonce) < _NONCE_SIZE:
                raise RuntimeError("Truncated sparse backup data")
            ciphertext = fin.read(ct_len)
            if len(ciphertext) < ct_len:
                raise RuntimeError("Truncated sparse backup data")
            try:
                plaintext = bytes(self._aesgcm.decrypt(nonce, ciphertext, None))
            except Exception as exc:
                raise RuntimeError(f"Could not decrypt sparse backup data: {exc}") from exc
            yield plaintext

    def decrypt_to(
        self,
        src_path: Path,
        dst_path: Path,
        on_progress: Optional[Callable[[int], None]] = None,
    ) -> None:
        """Decrypt a backup file to *dst_path*, auto-detecting format."""
        if self._is_stream_format(src_path):
            self._decrypt_stream(src_path, dst_path, on_progress)
        else:
            # Legacy Fernet format — must load entire file
            if self._fernet is None:
                raise RuntimeError("Fernet decryption not initialised")
            plaintext = self._fernet.decrypt(src_path.read_bytes())
            dst_path.write_bytes(plaintext)
            if on_progress:
                on_progress(len(plaintext))

    def _decrypt_stream(
        self,
        src_path: Path,
        dst_path: Path,
        on_progress: Optional[Callable[[int], None]] = None,
    ) -> None:
        if self._aesgcm is None:
            raise RuntimeError("AESGCM decryption not initialised")
        with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
            magic = fin.read(len(_STREAM_MAGIC))
            if magic != _STREAM_MAGIC:
                raise ValueError("Invalid GhostBackup encrypted file header")
            version = fin.read(len(_ENCRYPTION_VERSION))
            if version != _ENCRYPTION_VERSION:
                raise ValueError(f"Unsupported encryption version: {version!r}")
            while True:
                hdr = fin.read(_LEN_SIZE)
                if len(hdr) < _LEN_SIZE:
                    raise ValueError("Truncated encrypted file")
                ct_len = struct.unpack(">I", hdr)[0]
                if ct_len == 0:
                    break
                nonce = fin.read(_NONCE_SIZE)
                if len(nonce) < _NONCE_SIZE:
                    raise ValueError("Truncated nonce in encrypted file")
                ciphertext = fin.read(ct_len)
                if len(ciphertext) < ct_len:
                    raise ValueError("Truncated chunk in encrypted file")
                plaintext = self._aesgcm.decrypt(nonce, ciphertext, None)
                fout.write(plaintext)
                if on_progress:
                    on_progress(len(plaintext))

    # ── Streaming verify (decrypt + hash without buffering entire file) ───

    def decrypt_and_hash(self, path: Path) -> str:
        """Decrypt and return the xxHash of the plaintext (constant memory)."""
        if self._aesgcm is None:
            raise RuntimeError("AESGCM decryption not initialised")
        if self._fernet is None:
            raise RuntimeError("Fernet decryption not initialised")
        h = xxhash.xxh64()
        if self._is_stream_format(path):
            with open(path, "rb") as fin:
                fin.read(len(_STREAM_MAGIC))  # skip header
                fin.read(len(_ENCRYPTION_VERSION))  # skip version byte
                while True:
                    hdr = fin.read(_LEN_SIZE)
                    if len(hdr) < _LEN_SIZE:
                        raise ValueError("Truncated encrypted file")
                    ct_len = struct.unpack(">I", hdr)[0]
                    if ct_len == 0:
                        break
                    nonce = fin.read(_NONCE_SIZE)
                    ciphertext = fin.read(ct_len)
                    h.update(self._aesgcm.decrypt(nonce, ciphertext, None))
        else:
            # Legacy Fernet — must load whole file (unavoidable for old backups)
            h.update(self._fernet.decrypt(path.read_bytes()))
        return h.hexdigest()

    def decrypt_bytes(self, data: bytes) -> bytes:
        """Decrypt in-memory Fernet token (legacy compatibility)."""
        if self._fernet is None:
            raise RuntimeError("Fernet decryption not initialised")
        return self._fernet.decrypt(data)

    def encrypt_blob(self, data: bytes) -> bytes:
        """Encrypt a small in-memory chunk: nonce + AES-256-GCM ciphertext."""
        if self._aesgcm is None:
            raise RuntimeError("AESGCM encryption not initialised")
        nonce = os.urandom(_NONCE_SIZE)
        return nonce + self._aesgcm.encrypt(nonce, data, None)

    def decrypt_blob(self, data: bytes) -> bytes:
        """Decrypt nonce + AES-256-GCM ciphertext from an in-memory chunk."""
        if self._aesgcm is None:
            raise RuntimeError("AESGCM decryption not initialised")
        if len(data) <= _NONCE_SIZE:
            raise RuntimeError("Truncated encrypted chunk")
        nonce, ciphertext = data[:_NONCE_SIZE], data[_NONCE_SIZE:]
        return self._aesgcm.decrypt(nonce, ciphertext, None)


# ── SSD health ────────────────────────────────────────────────────────────────

def get_ssd_status(ssd_path: str, username: str = "", password: str = "") -> dict:
    if not ssd_path:
        return {"status": "not_configured", "error": "No SSD path set in config"}
    network = is_unc_path(ssd_path)
    if network:
        try:
            smb_connect(ssd_path, username, password)
        except NetworkTargetError as exc:
            return {
                "status": "disconnected",
                "path":   ssd_path,
                "error":  str(exc),
                "network": True,
            }
    local_path = ssd_path
    if network:
        try:
            local_path = local_target_path(ssd_path)
        except NetworkTargetError as exc:
            return {
                "status": "disconnected",
                "path":   ssd_path,
                "error":  str(exc),
                "network": True,
            }
    p = Path(local_path)
    try:
        if not p.exists():
            return {
                "status": "disconnected",
                "path":   ssd_path,
                "error":  (
                    "Network share is not reachable — check the path and connection"
                    if network else "Path does not exist — drive may be unplugged"
                ),
                "network": network,
            }
        usage: Any
        try:
            usage = shutil.disk_usage(local_path)
        except OSError:
            if not network:
                raise
            usage = None
        used_gb = (usage.total - usage.free) / 1024 ** 3 if usage else 0.0
        free_gb = usage.free  / 1024 ** 3 if usage else 0.0
        tot_gb  = usage.total / 1024 ** 3 if usage else 0.0
        fs_type = "smb" if network else "unknown"
        if not network:
            try:
                for part in psutil.disk_partitions(all=True):
                    try:
                        if Path(ssd_path).resolve().is_relative_to(Path(part.mountpoint).resolve()):
                            fs_type = part.fstype
                            break
                    except (ValueError, TypeError):
                        continue
            except Exception:
                pass
        return {
            "status":       "ok",
            "path":         ssd_path,
            "used_gb":      round(used_gb, 2),
            "available_gb": round(free_gb, 2),
            "total_gb":     round(tot_gb,  2),
            "fs_type":      fs_type,
            "network":      network,
        }
    except PermissionError:
        return {
            "status": "disconnected",
            "path":   ssd_path,
            "error":  "Permission denied — cannot read drive",
            "network": network,
        }
    except Exception as e:
        return {"status": "error", "path": ssd_path, "error": str(e), "network": network}


# ── File utilities ────────────────────────────────────────────────────────────

def _hash_file(path: Path, chunk_bytes: int = 65536) -> str:
    h = xxhash.xxh64()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_bytes)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _hash_bytes(data: bytes) -> str:
    return xxhash.xxh64(data).hexdigest()


def _extended_path(p: Path) -> str:
    s = str(p)
    # Shadow-copy device paths already carry the \\?\ prefix. Resolving them
    # can rewrite the GLOBALROOT path, so pass them through unchanged.
    if s.startswith(WIN_PATH_PREFIX):
        return s
    if os.name == "nt" and is_unc_path(s):
        normalized = s.replace("/", "\\")
        return "\\\\?\\UNC\\" + normalized[2:]
    s = str(p.resolve())
    if os.name == "nt" and not s.startswith(WIN_PATH_PREFIX):
        return WIN_PATH_PREFIX + s
    return s


def _should_exclude(rel_path: str, patterns: list[str]) -> bool:
    p     = Path(rel_path)
    name  = p.name
    parts = p.parts
    for pat in patterns:
        if fnmatch.fnmatch(name, pat):
            return True
        if fnmatch.fnmatch(rel_path, pat):
            return True
        for part in parts:
            if fnmatch.fnmatch(part, pat):
                return True
    return False


def restore_rel_path(f: dict, sources: list[dict]) -> Path:
    """Path of a backed-up file under the restore destination."""
    original = f.get("original_path", "")
    if original:
        label = f.get("source_label", "")
        root  = next(
            (s.get("path", "") for s in sources
             if s.get("label") == label or s.get("name") == label),
            None,
        )
        if root:
            try:
                return Path(original).relative_to(root)
            except ValueError:
                pass
        # Source folder is gone: keep the folder tree and drop the drive root.
        parts = Path(original).parts
        if len(parts) > 1:
            return Path(*parts[1:])
    return Path(f.get("name") or Path(f.get("backup_path", "")).name)


def _hash_source_file(path: Path, chunk_bytes: int = 65536) -> str:
    """Hash a source file, using the sparse layout hash when it has holes."""
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    if size > 0:
        try:
            extended = _extended_path(path)
            ranges = sparse_layout_for_path(extended, size)
            if ranges is not None:
                return sparse_hash_layout(extended, ranges, size)
        except Exception:
            pass
    return _hash_file(path, chunk_bytes)


def _read_sparse_container_header(fin: Any) -> tuple[int, list[tuple[int, int]]]:
    magic = fin.read(len(_SPARSE_MAGIC))
    if magic != _SPARSE_MAGIC:
        raise RuntimeError("Invalid sparse backup header")
    version = fin.read(len(_SPARSE_VERSION))
    if version != _SPARSE_VERSION:
        raise RuntimeError("Unsupported sparse backup version")
    raw_length = fin.read(4)
    if len(raw_length) < 4:
        raise RuntimeError("Truncated sparse backup header")
    meta_length = struct.unpack(">I", raw_length)[0]
    if meta_length > _SPARSE_META_LIMIT:
        raise RuntimeError("Sparse backup metadata is too large")
    raw_meta = fin.read(meta_length)
    if len(raw_meta) < meta_length:
        raise RuntimeError("Truncated sparse backup metadata")
    try:
        meta = json.loads(raw_meta.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Invalid sparse backup metadata") from exc
    if not isinstance(meta, dict) or meta.get("format") != "gbsparse1":
        raise RuntimeError("Invalid sparse backup metadata")
    size = meta.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise RuntimeError("Invalid sparse backup size")
    try:
        ranges = validate_sparse_ranges(meta.get("ranges"), size)
    except ValueError as exc:
        raise RuntimeError(f"Invalid sparse backup ranges: {exc}") from exc
    return size, ranges


def _is_sparse_container(path: Path) -> bool:
    try:
        with open(_extended_path(Path(path)), "rb") as fin:
            _read_sparse_container_header(fin)
        return True
    except Exception:
        return False


def _write_sparse_file_container(
    crypto: _CryptoHelper,
    src_path: Any,
    dst_path: Any,
    ranges: list[tuple[int, int]],
    size: int,
    chunk_bytes: int,
    on_progress: Optional[Callable[[int], None]] = None,
) -> None:
    meta = json.dumps(
        {
            "format": "gbsparse1",
            "size": size,
            "ranges": [[offset, length] for offset, length in ranges],
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    header = _SPARSE_MAGIC + _SPARSE_VERSION + struct.pack(">I", len(meta)) + meta
    dst_ext = _extended_path(Path(dst_path))
    src_ext = _extended_path(Path(src_path))
    with open(dst_ext, "wb") as fout:
        fout.write(header)
    if crypto.enabled:
        with open(dst_ext, "ab") as fout:
            crypto.encrypt_ranges_stream(
                src_ext, fout, ranges, size, chunk_bytes, on_progress
            )
        return
    with open(src_ext, "rb") as fin, open(dst_ext, "ab") as fout:
        cursor = 0
        for offset, length in ranges:
            if offset > cursor:
                if on_progress:
                    on_progress(offset - cursor)
                cursor = offset
            fin.seek(offset)
            remaining = length
            while remaining > 0:
                block = fin.read(min(chunk_bytes, remaining))
                if not block:
                    raise RuntimeError("Source file changed during backup")
                fout.write(block)
                if on_progress:
                    on_progress(len(block))
                remaining -= len(block)
            cursor = offset + length
        if cursor < size and on_progress:
            on_progress(size - cursor)


def _iter_sparse_container_events(
    crypto: _CryptoHelper, src_path: Any
) -> Generator[tuple[str, Any, Any], None, None]:
    with open(_extended_path(Path(src_path)), "rb") as fin:
        size, ranges = _read_sparse_container_header(fin)
        yield ("header", size, ranges)
        data_iter: Iterator[bytes]
        if crypto.enabled:
            data_iter = crypto.iter_plaintext_stream(fin)
        else:
            def _raw_blocks() -> Iterator[bytes]:
                while True:
                    block = fin.read(1024 * 1024)
                    if not block:
                        return
                    yield block
            data_iter = _raw_blocks()
        pending = b""

        def _range_blocks(length: int) -> Iterator[bytes]:
            nonlocal pending
            remaining = length
            while remaining > 0:
                if not pending:
                    try:
                        pending = next(data_iter)
                    except StopIteration as exc:
                        raise RuntimeError("Sparse backup data is truncated") from exc
                    if not pending:
                        continue
                take = min(remaining, len(pending))
                block = pending[:take]
                pending = pending[take:]
                remaining -= take
                yield block

        cursor = 0
        for offset, length in ranges:
            if offset > cursor:
                yield ("hole", cursor, offset - cursor)
            position = offset
            for block in _range_blocks(length):
                yield ("data", position, block)
                position += len(block)
            cursor = offset + length
        if cursor < size:
            yield ("hole", cursor, size - cursor)
        if pending:
            raise RuntimeError("Sparse backup data is longer than the file size")
        try:
            next(data_iter)
        except StopIteration:
            pass
        else:
            raise RuntimeError("Sparse backup data is longer than the file size")


def _restore_sparse_container(
    crypto: _CryptoHelper,
    src_path: Any,
    tmp_dest: Any,
    rel_path: str,
    on_progress: Optional[Callable[[str, int], None]] = None,
) -> str:
    events = _iter_sparse_container_events(crypto, src_path)
    try:
        header = next(events)
    except StopIteration as exc:
        raise RuntimeError("Sparse backup is empty") from exc
    if header[0] != "header":
        raise RuntimeError("Invalid sparse backup")
    _, size, ranges = header
    writer = open_sparse_writer(_extended_path(Path(tmp_dest)), size)
    if not writer.sparse and sum(length for _, length in ranges) < size:
        logger.warning(
            f"Destination cannot create sparse files; writing zeros for holes: {Path(tmp_dest).name}"
        )

    def _progress(n: int) -> None:
        if on_progress:
            on_progress(str(rel_path), n)

    try:
        for kind, offset, payload in events:
            if kind == "hole":
                length = int(payload)
                writer.hole(offset, length)
                _progress(length)
            else:
                writer.write(offset, payload)
                _progress(len(payload))
    finally:
        events.close()
    writer.finish()
    del writer
    return sparse_hash_layout(_extended_path(Path(tmp_dest)), ranges, size)


def _verify_sparse_container(crypto: _CryptoHelper, path: Any) -> str:
    events = _iter_sparse_container_events(crypto, path)
    try:
        header = next(events)
        _, size, ranges = header
        hasher = sparse_hasher(ranges, size)
        for kind, _offset, payload in events:
            if kind == "data":
                hasher.update(payload)
        return str(hasher.finish())
    finally:
        events.close()


def _write_sparse_chunks(
    recipe: dict[str, Any],
    tmp_dest: Any,
    fetch_chunk: Callable[[dict[str, Any]], bytes],
    rel_path: str,
    on_progress: Optional[Callable[[str, int], None]] = None,
) -> str:
    """Write a sparse chunked recipe; return the restored file's sparse hash."""
    ranges = recipe["ranges"]
    size = int(recipe["size"])
    chunks = recipe["chunks"]
    writer = open_sparse_writer(_extended_path(Path(tmp_dest)), size)
    if not writer.sparse and sum(length for _, length in ranges) < size:
        logger.warning(
            f"Destination cannot create sparse files; writing zeros for holes: {Path(tmp_dest).name}"
        )

    def _progress(n: int) -> None:
        if on_progress:
            on_progress(str(rel_path), n)

    chunk_index = 0
    cursor = 0
    for offset, length in ranges:
        if offset > cursor:
            gap = offset - cursor
            writer.hole(cursor, gap)
            _progress(gap)
        position = offset
        range_end = offset + length
        while position < range_end:
            if chunk_index >= len(chunks):
                raise RuntimeError("Chunk list does not match file size")
            entry = chunks[chunk_index]
            if entry["offset"] != position:
                raise RuntimeError("Chunk offset does not match backup recipe")
            data = fetch_chunk(entry)
            if len(data) != entry["size"]:
                raise RuntimeError("Chunk size does not match backup recipe")
            writer.write(position, data)
            _progress(len(data))
            position += len(data)
            chunk_index += 1
        cursor = range_end
    if chunk_index != len(chunks):
        raise RuntimeError("Chunk list does not match file size")
    if cursor < size:
        gap = size - cursor
        writer.hole(cursor, gap)
        _progress(gap)
    writer.finish()
    del writer
    return sparse_hash_layout(_extended_path(Path(tmp_dest)), ranges, size)


# ── Core syncer ───────────────────────────────────────────────────────────────

class LocalSyncer:

    def __init__(self, config: ConfigManager, manifest: ManifestDB):
        self._config   = config
        self._manifest = manifest
        self._crypto   = _CryptoHelper(
            config.encryption_key,
            salt=config.hkdf_salt,
            require_encryption=config.encryption_config_enabled,
        )
        self._shadow_map: dict[str, str] = {}
        self._chunk_store = ChunkStore(config, self._crypto, manifest)
        self._chunk_warning_logged = False
        self._cleanup_orphan_tmp_files()

    # ── VSS snapshot mapping ─────────────────────────────────────────────────

    def set_shadow_map(self, shadow_map: dict[str, str]) -> None:
        """Map drive roots to VSS snapshot device paths for this run."""
        self._shadow_map = {
            str(k).lower(): str(v) for k, v in (shadow_map or {}).items()
        }

    def clear_shadow_map(self) -> None:
        self._shadow_map = {}

    def _read_path(self, path: Path) -> Path:
        if not self._shadow_map:
            return path
        mapped = map_to_shadow(str(path), self._shadow_map)
        return Path(mapped) if mapped else path

    @property
    def encryption_active(self) -> bool:
        """True when encryption is initialised and ready."""
        return self._crypto.enabled

    @property
    def key_fingerprint(self) -> Optional[str]:
        """First 16 hex chars of SHA-256 of the derived AES key — safe to store, never the key."""
        return self._crypto.key_fingerprint

    def _cleanup_orphan_tmp_files(self) -> None:
        """Remove any .ghosttmp files left behind by a previous interrupted run."""
        ssd_path = self._config.ssd_path
        if not ssd_path:
            return
        try:
            local_path = local_target_path(ssd_path)
        except NetworkTargetError:
            return
        if not Path(local_path).exists():
            return
        count = 0
        for tmp in Path(local_path).rglob("*.ghosttmp"):
            try:
                tmp.unlink()
                count += 1
            except OSError:
                pass
        if count:
            logger.info(f"Cleaned up {count} orphaned .ghosttmp file(s) from SSD")

    # ── Pre-flight ────────────────────────────────────────────────────────────

    def _authenticate_targets(self) -> None:
        """Connect configured SMB targets and enforce encryption for them."""
        cfg = self._config
        targets = (
            ("Primary", cfg.ssd_path, cfg.smb_primary_username, cfg.smb_primary_password),
            (
                "Secondary",
                cfg.secondary_ssd_path,
                cfg.smb_secondary_username,
                cfg.smb_secondary_password,
            ),
        )
        for label, path, username, password in targets:
            if not is_unc_path(path):
                continue
            if not self._crypto.enabled:
                raise RuntimeError("Encryption must be enabled for an SMB network share target")
            try:
                smb_connect(path, username, password)
            except NetworkTargetError as exc:
                if label == "Primary":
                    raise
                logger.warning(f"Secondary SMB target connection failed: {exc}")

    def check_ssd(self) -> dict:
        return get_ssd_status(
            self._config.ssd_path,
            username=self._config.smb_primary_username,
            password=self._config.smb_primary_password,
        )

    def hash_file(self, path) -> str:
        """Return the sparse or xxHash of a file at the given path."""
        return _hash_source_file(Path(path), self._config.chunk_size_bytes)

    def assert_ssd_ready(self) -> None:
        status = self.check_ssd()
        if status["status"] != "ok":
            raise RuntimeError(
                f"SSD not ready: {status.get('error', status['status'])}"
            )

    # ── Scan: detect changed files ────────────────────────────────────────────

    def scan_source(
        self,
        source: dict,
        force_full: bool = False,
        present_paths: Optional[list[str]] = None,
        scan_errors: Optional[list[dict]] = None,
        scan_warnings: Optional[list[dict]] = None,
    ) -> tuple[list[dict], int]:
        """Scan one source for changed files.

        If present_paths is given, append every current eligible file path to it.
        This includes unchanged files and is used for the ransomware baseline.
        If scan_errors is given, unreadable changed files are appended there as
        failure entries. If scan_warnings is given, unreadable unchanged files
        and oversized files are appended there as warnings.
        """
        label    = source.get("label") or source.get("name", "?")
        src_path = Path(source["path"])

        if not src_path.exists():
            raise FileNotFoundError(f"Source folder not found: {src_path}")

        scan_root = self._read_path(src_path)
        if not scan_root.exists():
            logger.warning(
                f"[VSS] Snapshot path for {label} is missing ({scan_root}); "
                f"reading the live folder instead"
            )
            scan_root = src_path

        changed  = []
        skipped  = 0
        patterns = self._config.exclude_patterns
        max_size = self._config.max_file_size_bytes

        for entry in scan_root.rglob("*"):
            if not entry.is_file():
                continue
            rel_path  = entry.relative_to(scan_root)
            rel       = str(rel_path)
            original  = src_path / rel_path
            if entry.name == CANARY_FILENAME or _should_exclude(rel, patterns):
                skipped += 1
                continue
            try:
                stat = entry.stat()
            except FileNotFoundError:
                skipped += 1
                continue
            except (OSError, PermissionError) as e:
                if present_paths is not None:
                    present_paths.append(str(original))
                if scan_errors is not None:
                    scan_errors.append({
                        "file": entry.name,
                        "library": label,
                        "source_label": label,
                        "original_path": str(original),
                        "rel_path": rel,
                        "error": f"File is locked or permission denied — {e}",
                    })
                else:
                    skipped += 1
                continue
            size  = stat.st_size
            mtime = stat.st_mtime
            if max_size and size > max_size:
                limit_gb = max_size / (1024**3)
                logger.warning(
                    f"Skipping oversized file ({size / (1024**3):.1f} GB): {rel}"
                )
                if scan_warnings is not None:
                    scan_warnings.append({
                        "file": entry.name,
                        "library": label,
                        "source_label": label,
                        "original_path": str(original),
                        "rel_path": rel,
                        "kind": "oversized",
                        "size": size,
                        "error": (
                            f"File is too large ({size / (1024**3):.1f} GB) — "
                            f"over the {limit_gb:g} GB limit and was skipped"
                        ),
                    })
                skipped += 1
                continue

            if present_paths is not None:
                present_paths.append(str(original))

            file_hash = None
            cached = None
            if not force_full:
                cached = self._manifest.get_file_hash(str(original))
                if cached and abs(cached["mtime"] - mtime) < 0.001 and cached["size"] == size:
                    try:
                        file_hash = _hash_source_file(entry, self._config.chunk_size_bytes)
                    except (OSError, PermissionError) as e:
                        logger.warning(f"Cannot hash {rel}: {e}")
                        skipped += 1
                        if scan_warnings is not None:
                            scan_warnings.append({
                                "file": entry.name,
                                "library": label,
                                "original_path": str(original),
                                "error": f"Locked or unreadable, cached unchanged check skipped — {e}",
                            })
                        continue

                    if cached["xxhash"] == file_hash:
                        skipped += 1
                        continue

            try:
                if file_hash is None:
                    file_hash = _hash_source_file(entry, self._config.chunk_size_bytes)
            except (OSError, PermissionError) as e:
                logger.warning(f"Cannot hash {rel}: {e}")
                if scan_errors is not None:
                    scan_errors.append({
                        "file": entry.name,
                        "library": label,
                        "source_label": label,
                        "original_path": str(original),
                        "rel_path": rel,
                        "error": f"File is locked or permission denied — {e}",
                    })
                else:
                    skipped += 1
                continue

            # Content path: skip if hash matches even if mtime drifted
            if not force_full:
                cached = cached or self._manifest.get_file_hash(str(original))
                if cached and cached["xxhash"] == file_hash:
                    self._manifest.save_file_hash(str(original), file_hash, mtime, size)
                    skipped += 1
                    continue

            changed.append({
                "source_label":  label,
                "name":          entry.name,
                "original_path": str(original),
                "rel_path":      rel,
                "size":          size,
                "mtime":         mtime,
                "xxhash":        file_hash,
            })

        logger.info(f"[{label}] Scan complete — {len(changed)} to copy, {skipped} skipped")
        return changed, skipped

    # ── Copy one file ─────────────────────────────────────────────────────────

    def _use_chunked(self) -> bool:
        """True when dedup + compression is enabled and the Rust engine is built."""
        if getattr(self._config, "dedup_enabled", False) is not True:
            return False
        if not storage_available():
            if not self._chunk_warning_logged:
                logger.warning(
                    "Deduplication is enabled but the storage engine is not built; "
                    "using legacy whole-file copies"
                )
                self._chunk_warning_logged = True
            return False
        return True

    def _chunk_roots(self, recipe_path: Optional[Path] = None) -> list[Path]:
        candidates: list[Path] = []
        for attr in ("ssd_path", "secondary_ssd_path", "offline_path"):
            value = getattr(self._config, attr, "")
            if isinstance(value, str) and value:
                try:
                    candidates.append(Path(local_target_path(value)))
                except NetworkTargetError as exc:
                    raise RuntimeError(str(exc)) from exc
        if recipe_path is not None and len(candidates) > 1:
            try:
                resolved = recipe_path.resolve()
                for index, root in enumerate(candidates):
                    if resolved.is_relative_to(root.resolve()):
                        return [candidates[index]] + [
                            c for i, c in enumerate(candidates) if i != index
                        ]
            except (OSError, ValueError):
                pass
        return candidates

    def _root_for_recipe(self, recipe_path: Path) -> Path:
        roots = self._chunk_roots(recipe_path)
        if not roots:
            raise RuntimeError("SSD path is not configured")
        return roots[0]

    def _copy_file_chunked(
        self,
        file_meta: dict,
        run_id: int,
        on_progress: Optional[Callable[[int], None]],
    ) -> str:
        if not storage_available():
            raise RuntimeError("Storage engine is not available")
        ssd_root = Path(local_target_path(self._config.ssd_path))
        label = file_meta["source_label"]
        rel_path = file_meta["rel_path"]
        src = Path(file_meta["original_path"])
        read_src = self._read_path(src)
        dest = ssd_root / _sanitise_label(label) / f"run_{run_id}" / rel_path
        secondary_dest = None
        sec_value = getattr(self._config, "secondary_ssd_path", "")
        if isinstance(sec_value, str) and sec_value:
            secondary_dest = (
                Path(local_target_path(sec_value)) / _sanitise_label(label) / f"run_{run_id}" / rel_path
            )

        expected_hash = str(file_meta.get("xxhash") or "")
        expected_size = int(file_meta.get("size") or 0)
        key_fp = self._chunk_store.key_fingerprint
        total = 0
        chunk_records: list[dict] = []
        verify = bool(self._config.verify_checksums)
        read_src_ext = _extended_path(read_src)
        try:
            actual_size = Path(read_src_ext).stat().st_size
        except OSError as e:
            raise RuntimeError(f"OS error copying {src.name}: {e}") from e
        sparse_ranges: Optional[list[tuple[int, int]]] = None
        chunker: Any = None
        if sparse_available():
            try:
                candidate_ranges, chunker = open_sparse_chunker(
                    read_src_ext, AVG_CHUNK_BYTES, SPARSE_MIN_HOLE
                )
            except Exception as e:
                raise RuntimeError(f"OS error copying {src.name}: {e}") from e
            if is_sparse_layout(candidate_ranges, actual_size):
                sparse_ranges = candidate_ranges
        try:
            if sparse_ranges is not None:
                sparse_hasher_obj = sparse_hasher(sparse_ranges, actual_size)
                for chunk_offset, hash_hex, data in chunker:
                    if chunk_offset > total:
                        gap = chunk_offset - total
                        if on_progress:
                            on_progress(gap)
                        total += gap
                    sparse_hasher_obj.update(data)
                    total += len(data)
                    if on_progress:
                        on_progress(len(data))
                    existing = self._chunk_store.get_existing(hash_hex, key_fp)
                    if existing is None:
                        self._chunk_store.store_chunk(hash_hex, data, verify=verify)
                    elif existing.get("original_size") != len(data):
                        raise RuntimeError(f"Chunk size mismatch for existing chunk {hash_hex[:8]}…")
                    chunk_records.append({
                        "hash": hash_hex,
                        "key_fingerprint": key_fp,
                        "size": len(data),
                        "offset": chunk_offset,
                    })
                if total < actual_size:
                    if on_progress:
                        on_progress(actual_size - total)
                    total = actual_size
                try:
                    actual_hash = str(sparse_hasher_obj.finish())
                except Exception as e:
                    raise RuntimeError(
                        f"Source file changed during backup: {src.name} — {e}"
                    ) from e
                recipe_format = SPARSE_RECIPE_FORMAT
            else:
                hasher = xxhash.xxh64()
                for hash_hex, data in iter_file_chunks(read_src_ext, AVG_CHUNK_BYTES):
                    hasher.update(data)
                    total += len(data)
                    if on_progress:
                        on_progress(len(data))
                    existing = self._chunk_store.get_existing(hash_hex, key_fp)
                    if existing is None:
                        self._chunk_store.store_chunk(hash_hex, data, verify=verify)
                    elif existing.get("original_size") != len(data):
                        raise RuntimeError(f"Chunk size mismatch for existing chunk {hash_hex[:8]}…")
                    chunk_records.append({
                        "hash": hash_hex, "key_fingerprint": key_fp, "size": len(data)
                    })
                actual_hash = hasher.hexdigest()
                recipe_format = RECIPE_FORMAT
        except PermissionError as e:
            raise RuntimeError(f"File locked or permission denied: {src.name} — {e}") from e
        except OSError as e:
            raise RuntimeError(f"OS error copying {src.name}: {e}") from e

        if total != expected_size:
            raise RuntimeError(
                f"Source file changed during backup: {src.name} "
                f"(expected {expected_size} bytes, read {total})"
            )
        if expected_hash and actual_hash != expected_hash:
            raise RuntimeError(
                f"Source file changed during backup: {src.name} "
                f"(expected={expected_hash[:8]}… got={actual_hash[:8]}…)"
            )
        recipe: dict[str, Any] = {
            "format": recipe_format,
            "file_hash": expected_hash or actual_hash,
            "size": total,
            "chunks": chunk_records,
        }
        if sparse_ranges is not None:
            recipe["hash_type"] = "sparse1"
            recipe["ranges"] = [[offset, length] for offset, length in sparse_ranges]
        write_recipe(dest, recipe, secondary_dest)
        file_meta["storage_format"] = "chunked"
        file_meta["chunks"] = chunk_records
        if secondary_dest is not None and secondary_dest.exists():
            file_meta["secondary_path"] = str(secondary_dest)
        else:
            file_meta.pop("secondary_path", None)
        self._manifest.save_file_hash(
            file_meta["original_path"],
            file_meta["xxhash"],
            file_meta["mtime"],
            file_meta["size"],
        )
        return str(dest)

    def copy_file(
        self,
        file_meta: dict,
        run_id: int,
        on_progress: Optional[Callable[[int], None]] = None,
        dest_root_override: Optional[Path] = None,
        _skip_secondary: bool = False,
    ) -> str:
        """
        Copy a single file to the SSD, encrypting if a key is configured.
        Writes to a .ghosttmp file first then atomically renames to prevent
        partial writes being mistaken for valid backups.
        Returns the final backup path as a string.
        """
        self._authenticate_targets()
        if (
            self._use_chunked()
            and dest_root_override is None
            and not _skip_secondary
        ):
            return self._copy_file_chunked(file_meta, run_id, on_progress)
        ssd_root = dest_root_override or Path(local_target_path(self._config.ssd_path))
        label    = file_meta["source_label"]
        rel_path = file_meta["rel_path"]
        src      = Path(file_meta["original_path"])
        read_src = self._read_path(src)
        # One folder per run keeps the previous copy until prune removes it.
        dest     = ssd_root / _sanitise_label(label) / f"run_{run_id}" / rel_path
        dest_tmp = dest.with_suffix(dest.suffix + ".ghosttmp")

        dest.parent.mkdir(parents=True, exist_ok=True)

        chunk = self._config.chunk_size_bytes
        read_src_ext = _extended_path(read_src)
        sparse_ranges = None
        sparse_size = 0
        if sparse_available():
            try:
                sparse_size = Path(read_src_ext).stat().st_size
                sparse_ranges = sparse_layout_for_path(read_src_ext, sparse_size)
            except OSError:
                sparse_ranges = None
        try:
            if sparse_ranges is not None:
                _write_sparse_file_container(
                    self._crypto,
                    read_src_ext,
                    dest_tmp,
                    sparse_ranges,
                    sparse_size,
                    chunk,
                    on_progress,
                )
            elif self._crypto.enabled:
                self._crypto.encrypt_chunks(
                    Path(read_src_ext), dest_tmp, chunk, on_progress
                )
            else:
                with open(read_src_ext, "rb") as fsrc, \
                     open(_extended_path(dest_tmp), "wb") as fdst:
                    while True:
                        buf = fsrc.read(chunk)
                        if not buf:
                            break
                        fdst.write(buf)
                        if on_progress:
                            on_progress(len(buf))
        except PermissionError as e:
            dest_tmp.unlink(missing_ok=True)
            raise RuntimeError(f"File locked or permission denied: {src.name} — {e}")
        except OSError as e:
            dest_tmp.unlink(missing_ok=True)
            raise RuntimeError(f"OS error copying {src.name}: {e}")
        except RuntimeError:
            dest_tmp.unlink(missing_ok=True)
            raise

        dest_tmp.replace(dest)

        if self._config.verify_checksums:
            if sparse_ranges is not None:
                dest_hash = _verify_sparse_container(self._crypto, dest)
            elif self._crypto.enabled:
                dest_hash = self._crypto.decrypt_and_hash(dest)
            else:
                dest_hash = _hash_file(dest, chunk)
            if dest_hash != file_meta["xxhash"]:
                dest.unlink(missing_ok=True)
                raise RuntimeError(
                    f"Checksum mismatch after copy: {src.name} "
                    f"(src={file_meta['xxhash'][:8]}… dest={dest_hash[:8]}…)"
                )

        try:
            shutil.copystat(_extended_path(read_src), _extended_path(dest))
        except OSError:
            pass

        self._manifest.save_file_hash(
            file_meta["original_path"],
            file_meta["xxhash"],
            file_meta["mtime"],
            file_meta["size"],
        )

        if self._config.secondary_ssd_path and not _skip_secondary:
            try:
                secondary_dest = self.copy_file(
                    file_meta, run_id,
                    on_progress=None,
                    dest_root_override=Path(local_target_path(self._config.secondary_ssd_path)),
                    _skip_secondary=True,
                )
                # Recorded with the file row so prune and verify reach the mirror
                file_meta["secondary_path"] = secondary_dest
            except Exception as sec_err:
                file_meta.pop("secondary_path", None)
                logger.warning(f"Secondary SSD copy failed for {src.name}: {sec_err}")

        return str(dest)

    # ── Restore ───────────────────────────────────────────────────────────────

    def restore_files(
        self,
        files: list[dict],
        destination: str,
        on_progress: Optional[Callable[[str, int], None]] = None,
        overwrite: bool = False,
        use_original_path: bool = False,
    ) -> dict:
        """
        Restore backed-up files to destination, decrypting if necessary.
        An existing file at the destination is left alone unless overwrite is set.
        When use_original_path is on, each file goes back to its original_path.
        """
        self._authenticate_targets()
        dest_root = None if use_original_path else Path(destination).resolve()
        if dest_root is not None:
            dest_root.mkdir(parents=True, exist_ok=True)

        restored = 0
        failed   = 0
        skipped  = 0
        errors   = []
        chunk    = self._config.chunk_size_bytes

        for f in files:
            src      = Path(f.get("backup_path", ""))
            rel_path = restore_rel_path(f, self._config.get_enabled_sources())
            if not src.exists():
                src = self._offline_fallback_path(src) or src

            if use_original_path:
                original = (f.get("original_path") or "").strip()
                if not original:
                    errors.append({"file": str(rel_path), "error": "Original path is not recorded"})
                    failed += 1
                    continue
                dest = Path(original)
            else:
                if dest_root is None:
                    errors.append({"file": str(rel_path), "error": "Restore destination is not set"})
                    failed += 1
                    continue
                dest = (dest_root / rel_path).resolve()
                if not dest.is_relative_to(dest_root):
                    errors.append({"file": str(rel_path), "error": "Path traversal detected"})
                    failed += 1
                    continue

            if not src.exists():
                errors.append({"file": str(rel_path), "error": "Backup file not found on SSD"})
                failed += 1
                continue

            if dest.exists() and not overwrite:
                skipped += 1
                errors.append({
                    "file":  str(rel_path),
                    "error": "Skipped: a file with this name is already at the destination",
                })
                continue

            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                # Warn if this file was encrypted with a different key than the current one
                file_fp = f.get("key_fingerprint")
                if file_fp and self._crypto.key_fingerprint and file_fp != self._crypto.key_fingerprint:
                    logger.warning(
                        f"Key fingerprint mismatch for {src.name}: "
                        f"file={file_fp}, current={self._crypto.key_fingerprint}. "
                        f"Restore may fail if the encryption key has been rotated."
                    )
                # Write beside the target, check the hash, then move it into
                # place. A corrupt read must not leave a broken file behind or
                # count as a successful restore.
                tmp_dest = dest.with_name(dest.name + ".ghostrestore")
                try:
                    recipe_hash = ""
                    actual_hash = ""
                    if f.get("storage_format") == "chunked":
                        recipe_hash, actual_hash = self._restore_chunked_file(
                            src, tmp_dest, rel_path, on_progress
                        )
                    elif _is_sparse_container(src):
                        actual_hash = _restore_sparse_container(
                            self._crypto, src, tmp_dest, str(rel_path), on_progress
                        )
                    elif self._crypto.enabled:
                        if on_progress:
                            progress_cb = on_progress
                            rel_name = str(rel_path)

                            def _report_bytes(n: int, name: str = rel_name) -> None:
                                progress_cb(name, n)

                            self._crypto.decrypt_to(src, tmp_dest, _report_bytes)
                        else:
                            self._crypto.decrypt_to(src, tmp_dest)
                    else:
                        with open(_extended_path(src), "rb") as fsrc, \
                             open(_extended_path(tmp_dest), "wb") as fdst:
                            while True:
                                buf = fsrc.read(chunk)
                                if not buf:
                                    break
                                fdst.write(buf)
                                if on_progress:
                                    on_progress(str(rel_path), len(buf))

                    expected = (f.get("xxhash") or "").strip() or recipe_hash
                    if expected:
                        actual = actual_hash or _hash_file(tmp_dest, chunk)
                        if actual != expected:
                            raise RuntimeError(
                                f"Restored file does not match the recorded hash "
                                f"(expected={expected[:8]}… got={actual[:8]}…)"
                            )

                    tmp_dest.replace(dest)
                finally:
                    tmp_dest.unlink(missing_ok=True)
                restored += 1
            except (PermissionError, OSError, RuntimeError) as e:
                errors.append({"file": str(rel_path), "error": str(e)})
                failed += 1

        return {
            "restored": restored,
            "skipped":  skipped,
            "failed":   failed,
            "errors":   errors,
        }

    def _offline_fallback_path(self, backup_path: Path) -> Optional[Path]:
        """Map an SSD backup path onto the offline drive copy when the SSD is gone."""
        ssd_value = getattr(self._config, "ssd_path", "")
        offline_value = getattr(self._config, "offline_path", "")
        if not isinstance(ssd_value, str) or not ssd_value:
            return None
        if not isinstance(offline_value, str) or not offline_value:
            return None
        try:
            rel = backup_path.resolve().relative_to(
                Path(local_target_path(ssd_value)).resolve()
            )
        except (OSError, ValueError, NetworkTargetError):
            return None
        candidate = Path(offline_value) / rel
        return candidate if candidate.exists() else None

    def _restore_chunked_file(
        self,
        recipe_path: Path,
        tmp_dest: Path,
        rel_path: Path,
        on_progress: Optional[Callable[[str, int], None]],
    ) -> tuple[str, str]:
        recipe = load_recipe(recipe_path)
        roots = self._chunk_roots(recipe_path)
        if recipe_is_sparse(recipe):
            actual_hash = _write_sparse_chunks(
                recipe,
                tmp_dest,
                lambda entry: self._chunk_store.read_chunk(
                    entry["hash"], entry["key_fingerprint"], roots
                ),
                str(rel_path),
                on_progress,
            )
            return str(recipe.get("file_hash", "")), actual_hash
        total = 0
        with open(_extended_path(tmp_dest), "wb") as fdst:
            for entry in recipe["chunks"]:
                data = self._chunk_store.read_chunk(
                    entry["hash"], entry["key_fingerprint"], roots
                )
                if len(data) != entry["size"]:
                    raise RuntimeError("Chunk size does not match backup recipe")
                fdst.write(data)
                total += len(data)
                if on_progress:
                    on_progress(str(rel_path), len(data))
        if total != recipe["size"]:
            raise RuntimeError("Restored size does not match backup recipe")
        return str(recipe.get("file_hash", "")), ""

    # ── Verification ──────────────────────────────────────────────────────────

    def _verify_chunked_copy(
        self, recipe_path: Path, expected_hash: str
    ) -> tuple[str, Optional[str]]:
        if not recipe_path.exists():
            return "missing", "Backup file missing from SSD"
        try:
            recipe = load_recipe(recipe_path)
            root = self._root_for_recipe(recipe_path)
            sparse = recipe_is_sparse(recipe)
            if sparse:
                hasher: Any = sparse_hasher(recipe["ranges"], recipe["size"])
            else:
                hasher = xxhash.xxh64()
            total = 0
            for entry in recipe["chunks"]:
                try:
                    data = self._chunk_store.verify_chunk_file(
                        root, entry["hash"], entry["key_fingerprint"]
                    )
                except FileNotFoundError as exc:
                    return "missing", str(exc)
                if len(data) != entry["size"]:
                    return "failed", "Chunk size does not match backup recipe"
                hasher.update(data)
                total += len(data)
            if sparse:
                expected_total = sum(length for _, length in recipe["ranges"])
                if total != expected_total:
                    return "failed", "Chunk list does not match sparse file size"
                actual_hash = str(hasher.finish())
            else:
                if total != recipe["size"]:
                    return "failed", "Chunk list does not match file size"
                actual_hash = hasher.hexdigest()
            if expected_hash and actual_hash != expected_hash:
                return "failed", (
                    f"Hash mismatch — backup may be corrupted "
                    f"(expected={expected_hash[:8]}… got={actual_hash[:8]}…)"
                )
            return "ok", None
        except (OSError, RuntimeError, ValueError) as exc:
            return "failed", f"Verification error: {exc}"

    def verify_backups(self, source_label: Optional[str] = None) -> dict:
        """
        Re-reads backup files and verifies their hashes against the manifest.
        Recommended to run monthly to catch silent SSD corruption early.
        Returns {verified, failed, missing, errors}.
        """
        self._authenticate_targets()
        verified = 0
        failed   = 0
        missing  = 0
        errors   = []
        chunk    = self._config.chunk_size_bytes

        sources = (
            [s for s in self._config.get_enabled_sources()
             if (s.get("label") or s.get("name")) == source_label]
            if source_label else self._config.get_enabled_sources()
        )

        for source in sources:
            label = source.get("label") or source.get("name", "")
            rows  = self._manifest.get_latest_backed_up_files_for_source(label)

            seen_paths: set[str] = set()
            for row in rows:
                bp   = row["backup_path"]
                xh   = row["xxhash"]
                name = row["name"]
                if bp in seen_paths:
                    continue
                seen_paths.add(bp)

                paths = [bp]
                if row.get("secondary_path"):
                    paths.append(row["secondary_path"])

                for stored in paths:
                    if row.get("storage_format") == "chunked":
                        status, err = self._verify_chunked_copy(Path(stored), xh)
                    else:
                        status, err = self._verify_copy(Path(stored), xh, chunk)
                    if status == "ok":
                        verified += 1
                    elif status == "missing":
                        missing += 1
                        errors.append({"file": name, "error": err or "Backup file missing from SSD"})
                    else:
                        failed += 1
                        errors.append({"file": name, "error": err or "Verification failed"})

        logger.info(
            f"Verification complete — {verified} OK, {failed} corrupt, {missing} missing"
        )
        return {
            "verified": verified,
            "failed":   failed,
            "missing":  missing,
            "errors":   errors[:50],
        }

    def verify_files(self, file_records: list[dict], *, count_files: bool = False) -> dict:
        """
        Verify a specific list of file records against the SSD.
        Used for startup spot-checks and targeted verification.
        Returns {verified, failed, missing, errors}. With count_files=True it
        also adds per-file counts files_verified, files_failed, files_missing.
        """
        self._authenticate_targets()
        verified = 0
        failed   = 0
        missing  = 0
        files_verified = 0
        files_failed   = 0
        files_missing  = 0
        errors   = []
        chunk    = self._config.chunk_size_bytes

        for row in file_records:
            per_file_errors: list[dict] = []
            row_failed  = False
            row_missing = False
            xh   = row.get("xxhash", "")
            name = row.get("name", "")

            paths = [row.get("backup_path", "")]
            if row.get("secondary_path"):
                paths.append(row["secondary_path"])

            for stored in paths:
                if row.get("storage_format") == "chunked":
                    status, err = self._verify_chunked_copy(Path(stored), xh)
                else:
                    status, err = self._verify_copy(Path(stored), xh, chunk)
                if status == "ok":
                    verified += 1
                elif status == "missing":
                    missing += 1
                    row_missing = True
                    per_file_errors.append({
                        "file": name, "error": err or "Backup file missing from SSD",
                    })
                else:
                    failed += 1
                    row_failed = True
                    per_file_errors.append({"file": name, "error": err or "Verification failed"})
            if row_failed:
                files_failed += 1
            elif row_missing:
                files_missing += 1
            else:
                files_verified += 1
            errors.extend(per_file_errors)

        result = {
            "verified": verified, "failed": failed, "missing": missing, "errors": errors,
        }
        if count_files:
            result.update({
                "files_verified": files_verified,
                "files_failed": files_failed,
                "files_missing": files_missing,
            })
        return result

    def _verify_copy(
        self, path: Path, expected_hash: str, chunk: int
    ) -> tuple[str, Optional[str]]:
        """Check one stored copy. Returns (status, message), status is ok, missing or failed."""
        if not path.exists():
            return "missing", "Backup file missing from SSD"
        try:
            if _is_sparse_container(path):
                actual_hash = _verify_sparse_container(self._crypto, path)
            elif self._crypto.enabled:
                actual_hash = self._crypto.decrypt_and_hash(path)
            else:
                actual_hash = _hash_file(path, chunk)
        except (OSError, RuntimeError, ValueError) as e:
            return "failed", f"Verification error: {e}"
        if actual_hash != expected_hash:
            return "failed", (
                f"Hash mismatch — backup may be corrupted "
                f"(expected={expected_hash[:8]}… got={actual_hash[:8]}…)"
            )
        return "ok", None

    # ── Pruning ───────────────────────────────────────────────────────────────

    def _collect_garbage_chunks(self) -> int:
        """Delete chunk files that no live file record references."""
        ssd = getattr(self._config, "ssd_path", "")
        if not isinstance(ssd, str) or not ssd:
            return 0
        try:
            ssd_root = Path(local_target_path(ssd))
        except NetworkTargetError:
            return 0
        if not (ssd_root / ".ghostbackup" / "chunks").exists():
            return 0
        rows = self._manifest.get_unreferenced_chunks()
        if not isinstance(rows, list) or not rows:
            return 0
        keys: list[tuple[str, str]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            hash_hex = str(row.get("hash", ""))
            key_fp = str(row.get("key_fingerprint", ""))
            try:
                self._chunk_store.delete_chunk_files(hash_hex, key_fp)
            except ValueError:
                continue
            keys.append((hash_hex, key_fp))
        if keys:
            self._manifest.delete_chunks(keys)
            for root in self._chunk_roots():
                remove_empty_dirs(root)
        return len(keys)

    def prune_old_backups(
        self,
        daily_days: int,
        weekly_days: int,
        guard_days: int,
        all_versions_days: Optional[int] = None,
    ) -> dict:
        self._authenticate_targets()
        now              = datetime.now(timezone.utc)
        guard_cutoff     = now - timedelta(days=guard_days)
        daily_cutoff     = now - timedelta(days=daily_days)
        weekly_cutoff    = now - timedelta(days=weekly_days)
        immutable_cutoff = now - timedelta(
            days=getattr(self._config, "immutable_days", 7)
        )
        if all_versions_days is None:
            configured = getattr(self._config, "retention_all_versions_days", 30)
            all_versions_days = configured if isinstance(configured, int) and not isinstance(configured, bool) else 30
        all_versions_days = max(1, min(int(all_versions_days), int(daily_days)))
        all_cutoff = now - timedelta(days=all_versions_days)
        removed           = 0
        daily_kept        = 0
        weekly_kept       = 0
        immutable_skipped = 0

        for source in self._config.get_enabled_sources():
            label     = source.get("label") or source.get("name", "")
            old_files = self._manifest.get_backup_files_for_prune(
                label, all_cutoff.isoformat()
            )

            dated: list[tuple[dict, datetime]] = []
            for f in old_files:
                try:
                    backed_up = datetime.fromisoformat(f.get("started_at", ""))
                except ValueError:
                    continue
                if backed_up.tzinfo is None:
                    backed_up = backed_up.replace(tzinfo=timezone.utc)
                dated.append((f, backed_up))

            # Group versions per source file so each file keeps its own tier copies.
            # Rows from older tests or legacy callers without original_path share a key.
            grouped: dict[Optional[str], list[tuple[dict, datetime]]] = {}
            for item in dated:
                grouped.setdefault(item[0].get("original_path"), []).append(item)

            pruned_dates: set[str] = set()
            for group in grouped.values():
                newest_in_day: dict[object, datetime] = {}
                newest_in_week: dict[tuple[int, int], datetime] = {}
                for _, backed_up in group:
                    if daily_cutoff < backed_up <= all_cutoff:
                        day = backed_up.date()
                        if day not in newest_in_day or backed_up > newest_in_day[day]:
                            newest_in_day[day] = backed_up
                    if backed_up <= daily_cutoff:
                        iso = backed_up.isocalendar()
                        week = (iso.year, iso.week)
                        if week not in newest_in_week or backed_up > newest_in_week[week]:
                            newest_in_week[week] = backed_up

                for f, backed_up in group:
                    bp = Path(f["backup_path"])
                    mirror = f.get("secondary_path")
                    mp = Path(mirror) if mirror else None
                    if not bp.exists() and not (mp and mp.exists()):
                        continue
                    if backed_up > guard_cutoff:
                        continue
                    if backed_up > immutable_cutoff:
                        immutable_skipped += 1
                        continue
                    if backed_up > all_cutoff:
                        continue
                    if daily_cutoff < backed_up <= all_cutoff:
                        if newest_in_day.get(backed_up.date()) == backed_up:
                            daily_kept += 1
                            continue
                    else:
                        iso = backed_up.isocalendar()
                        week = (iso.year, iso.week)
                        if backed_up >= weekly_cutoff and newest_in_week.get(week) == backed_up:
                            weekly_kept += 1
                            continue
                    if bp.exists():
                        try:
                            bp.unlink()
                            removed += 1
                            # Track the date so we can mark the run as pruned
                            pruned_dates.add(backed_up.strftime("%Y-%m-%d"))
                        except OSError as e:
                            logger.warning(f"Could not prune {bp}: {e}")

                    # The mirror copy lives on the second SSD and is pruned on the
                    # same schedule, or that drive grows forever.
                    if mp and mp.exists():
                        try:
                            mp.unlink()
                        except OSError as e:
                            logger.warning(f"Could not prune mirror {mp}: {e}")

                    if f.get("storage_format") == "chunked":
                        bp_gone = not bp.exists()
                        mp_gone = not (mp and mp.exists())
                        if bp_gone and mp_gone:
                            self._manifest.remove_file_chunks_by_backup_path(
                                f["backup_path"]
                            )

                # Mark runs pruned only when files were actually deleted
                for date_str in pruned_dates:
                    next_day = (
                        datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=1)
                    ).strftime("%Y-%m-%d")
                    self._manifest.mark_run_pruned(date_str, next_day)
                pruned_dates.clear()

        removed_chunks = self._collect_garbage_chunks()
        logger.info(
            f"Prune complete — {removed} files removed, "
            f"{daily_kept} daily versions kept, "
            f"{weekly_kept} weekly snapshots kept, "
            f"{immutable_skipped} immutable skipped, "
            f"{removed_chunks} dedup chunks removed"
        )
        return {
            "removed":           removed,
            "daily_kept":        daily_kept,
            "weekly_kept":       weekly_kept,
            "immutable_skipped": immutable_skipped,
        }


# ── Utilities ─────────────────────────────────────────────────────────────────

def _sanitise_label(label: str) -> str:
    keep = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_ ")
    s = "".join(c if c in keep else "_" for c in label).strip(" _")
    return s or "source"
