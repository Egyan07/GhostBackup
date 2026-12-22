"""snapshots.py — atomic, optionally encrypted manifest snapshots.

The live manifest database stays on the backup PC. Copies written to the
backup SSD or an offline drive must not expose file names as plain SQLite.
When backup encryption is active, these snapshots use the same AES-GCM
stream format and key as encrypted backup files.
"""

import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Optional

_STREAM_MAGIC = b"GBENC1"


def _crypto_for(cfg: Any) -> Optional[Any]:
    key = getattr(cfg, "encryption_key", None)
    enabled = getattr(cfg, "encryption_enabled", False)
    if enabled is not True or not isinstance(key, (bytes, bytearray)) or not key:
        return None
    salt = getattr(cfg, "hkdf_salt", b"ghostbackup-stream-v1")
    if not isinstance(salt, (bytes, bytearray)):
        salt = b"ghostbackup-stream-v1"
    from syncer import _CryptoHelper

    return _CryptoHelper(bytes(key), salt=bytes(salt), require_encryption=True)


def _tmp_path(destination: Path, suffix: str) -> Path:
    return destination.with_name(
        f"{destination.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.{suffix}"
    )


def _fsync_file(path: Path) -> None:
    try:
        with open(path, "rb+") as handle:
            os.fsync(handle.fileno())
    except OSError:
        pass


def is_encrypted_manifest_snapshot(path: Path) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(len(_STREAM_MAGIC)) == _STREAM_MAGIC
    except OSError:
        return False


def write_manifest_snapshot(manifest: Any, cfg: Any, destination: Path) -> bool:
    """Write a consistent manifest snapshot. Encrypt it when encryption is on.

    Returns True when the snapshot was encrypted. The write is atomic: a temp
    file is flushed and then replaces the destination.
    """
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    plain_tmp = _tmp_path(dest, "plain.ghosttmp")
    enc_tmp = _tmp_path(dest, "enc.ghosttmp")
    crypto = _crypto_for(cfg)
    try:
        manifest.snapshot_to(plain_tmp)
        _fsync_file(plain_tmp)
        if crypto is not None:
            try:
                crypto.encrypt_chunks(plain_tmp, enc_tmp, 1024 * 1024)
                _fsync_file(enc_tmp)
                os.replace(enc_tmp, dest)
            finally:
                enc_tmp.unlink(missing_ok=True)
            return True
        os.replace(plain_tmp, dest)
        return False
    finally:
        plain_tmp.unlink(missing_ok=True)
        enc_tmp.unlink(missing_ok=True)


def read_manifest_snapshot(source: Path, cfg: Any, destination: Path) -> bool:
    """Read a manifest snapshot to a plain SQLite file. Returns True if it was encrypted."""
    src = Path(source)
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_path(dest, "read.ghosttmp")
    try:
        if is_encrypted_manifest_snapshot(src):
            crypto = _crypto_for(cfg)
            if crypto is None:
                raise ValueError(
                    "Manifest snapshot is encrypted. The backup encryption key is required."
                )
            crypto.decrypt_to(src, tmp)
            encrypted = True
        else:
            shutil.copyfile(src, tmp)
            encrypted = False
        _fsync_file(tmp)
        os.replace(tmp, dest)
        return encrypted
    finally:
        tmp.unlink(missing_ok=True)
