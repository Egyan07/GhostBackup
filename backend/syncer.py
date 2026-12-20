"""
syncer.py — GhostBackup Local SSD Syncer

Handles file scanning, encrypted copying, restore, integrity verification,
and pruning of old backups. Supports an optional secondary SSD destination
for 3-2-1 redundancy.
"""

import fnmatch
import logging
import os
import shutil
import struct
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import psutil
import xxhash

from config import ConfigManager
from manifest import ManifestDB
from vss import map_to_shadow

logger = logging.getLogger("syncer")

WIN_PATH_PREFIX = "\\\\?\\"

# ── Streaming encryption constants ────────────────────────────────────────────
_STREAM_MAGIC = b"GBENC1"   # header identifying the streaming AES-GCM format
_ENCRYPTION_VERSION = b'\x01'  # version prefix for key rotation support
_NONCE_SIZE = 12             # AES-GCM standard nonce length
_LEN_SIZE = 4                # uint32 big-endian chunk ciphertext length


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

    def decrypt_to(self, src_path: Path, dst_path: Path) -> None:
        """Decrypt a backup file to *dst_path*, auto-detecting format."""
        if self._is_stream_format(src_path):
            self._decrypt_stream(src_path, dst_path)
        else:
            # Legacy Fernet format — must load entire file
            if self._fernet is None:
                raise RuntimeError("Fernet decryption not initialised")
            dst_path.write_bytes(self._fernet.decrypt(src_path.read_bytes()))

    def _decrypt_stream(self, src_path: Path, dst_path: Path) -> None:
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
                fout.write(self._aesgcm.decrypt(nonce, ciphertext, None))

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


# ── SSD health ────────────────────────────────────────────────────────────────

def get_ssd_status(ssd_path: str) -> dict:
    if not ssd_path:
        return {"status": "not_configured", "error": "No SSD path set in config"}
    p = Path(ssd_path)
    try:
        if not p.exists():
            return {
                "status": "disconnected",
                "path":   ssd_path,
                "error":  "Path does not exist — drive may be unplugged",
            }
        usage   = shutil.disk_usage(ssd_path)
        used_gb = (usage.total - usage.free) / 1024 ** 3
        free_gb = usage.free  / 1024 ** 3
        tot_gb  = usage.total / 1024 ** 3
        fs_type = "unknown"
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
        }
    except PermissionError:
        return {
            "status": "disconnected",
            "path":   ssd_path,
            "error":  "Permission denied — cannot read drive",
        }
    except Exception as e:
        return {"status": "error", "path": ssd_path, "error": str(e)}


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
        if not ssd_path or not Path(ssd_path).exists():
            return
        count = 0
        for tmp in Path(ssd_path).rglob("*.ghosttmp"):
            try:
                tmp.unlink()
                count += 1
            except OSError:
                pass
        if count:
            logger.info(f"Cleaned up {count} orphaned .ghosttmp file(s) from SSD")

    # ── Pre-flight ────────────────────────────────────────────────────────────

    def check_ssd(self) -> dict:
        return get_ssd_status(self._config.ssd_path)

    def hash_file(self, path) -> str:
        """Return the xxHash of a file at the given path."""
        return _hash_file(Path(path), self._config.chunk_size_bytes)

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
    ) -> tuple[list[dict], int]:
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
            if _should_exclude(rel, patterns):
                skipped += 1
                continue
            try:
                stat = entry.stat()
            except OSError:
                skipped += 1
                continue
            size  = stat.st_size
            mtime = stat.st_mtime
            if size > max_size:
                logger.warning(
                    f"Skipping oversized file ({size / (1024**3):.1f} GB): {rel}"
                )
                skipped += 1
                continue

            file_hash = None
            cached = None
            if not force_full:
                cached = self._manifest.get_file_hash(str(original))
                if cached and abs(cached["mtime"] - mtime) < 0.001 and cached["size"] == size:
                    try:
                        file_hash = _hash_file(entry, self._config.chunk_size_bytes)
                    except (OSError, PermissionError) as e:
                        logger.warning(f"Cannot hash {rel}: {e}")
                        skipped += 1
                        continue

                    if cached["xxhash"] == file_hash:
                        skipped += 1
                        continue

            try:
                if file_hash is None:
                    file_hash = _hash_file(entry, self._config.chunk_size_bytes)
            except (OSError, PermissionError) as e:
                logger.warning(f"Cannot hash {rel}: {e}")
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
        ssd_root = dest_root_override or Path(self._config.ssd_path)
        label    = file_meta["source_label"]
        rel_path = file_meta["rel_path"]
        src      = Path(file_meta["original_path"])
        read_src = self._read_path(src)
        # One folder per run keeps the previous copy until prune removes it.
        dest     = ssd_root / _sanitise_label(label) / f"run_{run_id}" / rel_path
        dest_tmp = dest.with_suffix(dest.suffix + ".ghosttmp")

        dest.parent.mkdir(parents=True, exist_ok=True)

        chunk = self._config.chunk_size_bytes
        try:
            if self._crypto.enabled:
                self._crypto.encrypt_chunks(
                    Path(_extended_path(read_src)), dest_tmp, chunk, on_progress
                )
            else:
                with open(_extended_path(read_src), "rb") as fsrc, \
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

        dest_tmp.replace(dest)

        if self._config.verify_checksums:
            if self._crypto.enabled:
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
                    dest_root_override=Path(self._config.secondary_ssd_path),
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

            if use_original_path:
                original = (f.get("original_path") or "").strip()
                if not original:
                    errors.append({"file": str(rel_path), "error": "Original path is not recorded"})
                    failed += 1
                    continue
                dest = Path(original)
            else:
                assert dest_root is not None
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
                    if self._crypto.enabled:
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

                    expected = (f.get("xxhash") or "").strip()
                    if expected:
                        actual = _hash_file(tmp_dest, chunk)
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

    # ── Verification ──────────────────────────────────────────────────────────

    def verify_backups(self, source_label: Optional[str] = None) -> dict:
        """
        Re-reads backup files and verifies their hashes against the manifest.
        Recommended to run monthly to catch silent SSD corruption early.
        Returns {verified, failed, missing, errors}.
        """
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
                    status, err = self._verify_copy(Path(stored), xh, chunk)
                    if status == "ok":
                        verified += 1
                    elif status == "missing":
                        missing += 1
                        errors.append({"file": name, "error": "Backup file missing from SSD"})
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

    def verify_files(self, file_records: list[dict]) -> dict:
        """
        Verify a specific list of file records against the SSD.
        Used for startup spot-checks and targeted verification.
        Returns {verified, failed, missing, errors}.
        """
        verified = 0
        failed   = 0
        missing  = 0
        errors   = []
        chunk    = self._config.chunk_size_bytes

        for row in file_records:
            per_file_errors: list[dict] = []
            xh   = row.get("xxhash", "")
            name = row.get("name", "")

            paths = [row.get("backup_path", "")]
            if row.get("secondary_path"):
                paths.append(row["secondary_path"])

            for stored in paths:
                status, err = self._verify_copy(Path(stored), xh, chunk)
                if status == "ok":
                    verified += 1
                elif status == "missing":
                    missing += 1
                    per_file_errors.append({
                        "file": name, "error": "Backup file missing from SSD",
                    })
                else:
                    failed += 1
                    per_file_errors.append({"file": name, "error": err or "Verification failed"})
            errors.extend(per_file_errors)

        return {"verified": verified, "failed": failed, "missing": missing, "errors": errors}

    def _verify_copy(
        self, path: Path, expected_hash: str, chunk: int
    ) -> tuple[str, Optional[str]]:
        """Check one stored copy. Returns (status, message), status is ok, missing or failed."""
        if not path.exists():
            return "missing", "Backup file missing from SSD"
        try:
            if self._crypto.enabled:
                actual_hash = self._crypto.decrypt_and_hash(path)
            else:
                actual_hash = _hash_file(path, chunk)
        except (OSError, RuntimeError) as e:
            return "failed", f"Verification error: {e}"
        if actual_hash != expected_hash:
            return "failed", (
                f"Hash mismatch — backup may be corrupted "
                f"(expected={expected_hash[:8]}… got={actual_hash[:8]}…)"
            )
        return "ok", None

    # ── Pruning ───────────────────────────────────────────────────────────────

    def prune_old_backups(
        self,
        daily_days: int,
        weekly_days: int,
        guard_days: int,
    ) -> dict:
        now              = datetime.now(timezone.utc)
        guard_cutoff     = now - timedelta(days=guard_days)
        daily_cutoff     = now - timedelta(days=daily_days)
        weekly_cutoff    = now - timedelta(days=weekly_days)
        immutable_cutoff = now - timedelta(
            days=getattr(self._config, "immutable_days", 7)
        )
        removed           = 0
        weekly_kept       = 0
        immutable_skipped = 0

        for source in self._config.get_enabled_sources():
            label     = source.get("label") or source.get("name", "")
            old_files = self._manifest.get_backup_files_for_prune(
                label, daily_cutoff.isoformat()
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

            # The newest run in each ISO week is the weekly snapshot. It stays
            # until it is older than weekly_days, and everything else goes once
            # it is older than daily_days.
            newest_in_week: dict[tuple[int, int], datetime] = {}
            for _, backed_up in dated:
                iso = backed_up.isocalendar()
                week = (iso.year, iso.week)
                if week not in newest_in_week or backed_up > newest_in_week[week]:
                    newest_in_week[week] = backed_up

            pruned_dates: set[str] = set()
            for f, backed_up in dated:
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
                iso = backed_up.isocalendar()
                week = (iso.year, iso.week)
                if backed_up >= weekly_cutoff and newest_in_week[week] == backed_up:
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

            # Mark runs pruned only when files were actually deleted
            for date_str in pruned_dates:
                next_day = (
                    datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=1)
                ).strftime("%Y-%m-%d")
                self._manifest.mark_run_pruned(date_str, next_day)

        logger.info(
            f"Prune complete — {removed} files removed, "
            f"{weekly_kept} weekly snapshots kept, "
            f"{immutable_skipped} immutable skipped"
        )
        return {
            "removed":           removed,
            "weekly_kept":       weekly_kept,
            "immutable_skipped": immutable_skipped,
        }


# ── Utilities ─────────────────────────────────────────────────────────────────

def _sanitise_label(label: str) -> str:
    keep = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_ ")
    s = "".join(c if c in keep else "_" for c in label).strip(" _")
    return s or "source"
