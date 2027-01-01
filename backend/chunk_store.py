"""chunk_store.py — deduplicated, zstd-compressed chunk storage.

Chunk files live under .ghostbackup/chunks/<key fingerprint>/<hash[:2]>/<hash>.gbc
on each backup SSD. The content hash is SHA-256 of the plaintext chunk. Each
chunk file has a small header, optional zstd payload, and optional AES-GCM
encryption. Recipe files list the chunks of one backed-up file in order.
"""

import hashlib
import json
import logging
import os
import re
import struct
import threading
from pathlib import Path
from typing import Any, Iterator, Optional

from network_target import NetworkTargetError, local_target_path

logger = logging.getLogger("chunk_store")

CHUNK_DIR = Path(".ghostbackup") / "chunks"
AVG_CHUNK_BYTES = 512 * 1024
RECIPE_FORMAT = "gbchunk1"
SPARSE_RECIPE_FORMAT = "gbchunk2"
SPARSE_HASH_PREFIX = "sparse1:"
SPARSE_MIN_HOLE = 64 * 1024
_CHUNK_MAGIC = b"GBCH1"
_CHUNK_VERSION = 1
_CHUNK_HEADER = struct.Struct(">5sBBQ")
_FLAG_COMPRESSED = 1
_FLAG_ENCRYPTED = 2
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_KEY_FP_RE = re.compile(r"^(?:plain|[0-9a-f]{16})$")

try:
    import ghostbackup_storage as _engine  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - extension is built by install scripts
    _engine = None


def storage_available() -> bool:
    return _engine is not None


def sparse_available() -> bool:
    return _engine is not None and hasattr(_engine, "sparse_ranges")


def sparse_ranges(path: str, min_hole: int = SPARSE_MIN_HOLE) -> list[tuple[int, int]]:
    if not sparse_available():
        raise RuntimeError("Storage engine is not available")
    return [(int(offset), int(length)) for offset, length in _engine.sparse_ranges(path, min_hole)]


def is_sparse_layout(ranges: list[tuple[int, int]], size: int) -> bool:
    return size > 0 and list(ranges) != [(0, size)]


def sparse_layout_for_path(
    path: str, size: int, min_hole: int = SPARSE_MIN_HOLE
) -> Optional[list[tuple[int, int]]]:
    """Return data ranges when the file has skippable holes, otherwise None."""
    if not sparse_available() or size <= 0:
        return None
    try:
        ranges = sparse_ranges(path, min_hole)
    except Exception:
        return None
    if not is_sparse_layout(ranges, size):
        return None
    return list(ranges)


def validate_sparse_ranges(raw_ranges: Any, size: int) -> list[tuple[int, int]]:
    if not isinstance(raw_ranges, list):
        raise ValueError("Invalid sparse ranges in recipe")
    ranges: list[tuple[int, int]] = []
    previous_end = 0
    for item in raw_ranges:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("Invalid sparse range entry")
        offset, length = item
        if (
            isinstance(offset, bool) or not isinstance(offset, int)
            or isinstance(length, bool) or not isinstance(length, int)
        ):
            raise ValueError("Invalid sparse range values")
        if length <= 0 or offset < previous_end or offset + length > size:
            raise ValueError("Invalid sparse range bounds")
        ranges.append((offset, length))
        previous_end = offset + length
    return ranges


def sparse_hash_layout(path: str, ranges: list[tuple[int, int]], size: int) -> str:
    if not sparse_available():
        raise RuntimeError("Storage engine is not available")
    try:
        return str(_engine.sparse_hash_layout(path, ranges, size))
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc


def sparse_hasher(ranges: list[tuple[int, int]], size: int) -> Any:
    if not sparse_available():
        raise RuntimeError("Storage engine is not available")
    return _engine.SparseHasher(ranges, size)


def open_sparse_writer(path: str, size: int) -> Any:
    if not sparse_available():
        raise RuntimeError("Storage engine is not available")
    return _engine.SparseWriter(path, size)


def open_sparse_chunker(
    path: str, avg_size: int = AVG_CHUNK_BYTES, min_hole: int = SPARSE_MIN_HOLE
) -> tuple[list[tuple[int, int]], Any]:
    if not sparse_available():
        raise RuntimeError("Storage engine is not available")
    chunker = _engine.SparseFileChunker(path, avg_size, min_hole)
    return [(int(offset), int(length)) for offset, length in chunker.ranges], chunker


def iter_file_chunks(path: str, avg_size: int = AVG_CHUNK_BYTES) -> Iterator[tuple[str, bytes]]:
    """Yield (sha256 hex, plaintext bytes) chunks of one file from the Rust engine."""
    if _engine is None:
        raise RuntimeError("Storage engine is not available")
    for chunk_hash, data in _engine.FileChunker(path, avg_size):
        yield str(chunk_hash), bytes(data)


def compress_chunk(data: bytes, level: int) -> bytes:
    if _engine is None:
        raise RuntimeError("Storage engine is not available")
    return bytes(_engine.compress_zstd(data, level))


def decompress_chunk(data: bytes, expected_size: int) -> bytes:
    if _engine is None:
        raise RuntimeError("Storage engine is not available")
    return bytes(_engine.decompress_zstd(data, expected_size))


def chunk_rel_path(hash_hex: str, key_fingerprint: str) -> Path:
    if not isinstance(hash_hex, str) or not _HASH_RE.match(hash_hex):
        raise ValueError(f"Invalid chunk hash: {hash_hex!r}")
    if not isinstance(key_fingerprint, str) or not _KEY_FP_RE.match(key_fingerprint):
        raise ValueError(f"Invalid chunk key fingerprint: {key_fingerprint!r}")
    return CHUNK_DIR / key_fingerprint / hash_hex[:2] / f"{hash_hex}.gbc"


def _validate_recipe_chunk(entry: Any, sparse: bool = False) -> dict:
    if not isinstance(entry, dict):
        raise ValueError("Invalid chunk entry in recipe")
    hash_hex = entry.get("hash")
    key_fp = entry.get("key_fingerprint")
    size = entry.get("size")
    if not isinstance(hash_hex, str) or not _HASH_RE.match(hash_hex):
        raise ValueError("Invalid chunk hash in recipe")
    if not isinstance(key_fp, str) or not _KEY_FP_RE.match(key_fp):
        raise ValueError("Invalid chunk key fingerprint in recipe")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise ValueError("Invalid chunk size in recipe")
    record = {"hash": hash_hex, "key_fingerprint": key_fp, "size": size}
    if sparse:
        offset = entry.get("offset")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("Invalid chunk offset in recipe")
        record["offset"] = offset
    return record


def _validate_sparse_chunks(
    ranges: list[tuple[int, int]], chunks: list[dict], size: int
) -> None:
    if not ranges:
        if chunks:
            raise ValueError("Sparse recipe has chunks but no data ranges")
        return
    range_index = 0
    position = ranges[0][0]
    for chunk in chunks:
        offset = chunk["offset"]
        length = chunk["size"]
        if length <= 0:
            raise ValueError("Invalid sparse chunk size in recipe")
        while range_index < len(ranges) and offset >= ranges[range_index][0] + ranges[range_index][1]:
            range_offset, range_length = ranges[range_index]
            if position != range_offset + range_length:
                raise ValueError("Sparse chunks do not cover data ranges")
            range_index += 1
            if range_index < len(ranges):
                position = ranges[range_index][0]
        if range_index >= len(ranges):
            raise ValueError("Sparse chunk is outside data ranges")
        range_offset, range_length = ranges[range_index]
        if offset != position or offset + length > range_offset + range_length:
            raise ValueError("Sparse chunks do not match data ranges")
        position += length
    while range_index < len(ranges):
        range_offset, range_length = ranges[range_index]
        if position != range_offset + range_length:
            raise ValueError("Sparse chunks do not cover data ranges")
        range_index += 1
        if range_index < len(ranges):
            position = ranges[range_index][0]


def _parse_recipe_object(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise RuntimeError("Invalid backup recipe format")
    fmt = raw.get("format")
    if fmt not in (RECIPE_FORMAT, SPARSE_RECIPE_FORMAT):
        raise RuntimeError("Invalid backup recipe format")
    chunks_raw = raw.get("chunks")
    if not isinstance(chunks_raw, list):
        raise RuntimeError("Invalid chunk list in backup recipe")
    size = raw.get("size", 0)
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise RuntimeError("Invalid file size in backup recipe")
    if fmt == SPARSE_RECIPE_FORMAT:
        try:
            ranges = validate_sparse_ranges(raw.get("ranges"), size)
            chunks = [_validate_recipe_chunk(item, sparse=True) for item in chunks_raw]
            _validate_sparse_chunks(ranges, chunks, size)
        except ValueError as exc:
            raise RuntimeError(f"Invalid sparse backup recipe: {exc}") from exc
        file_hash = str(raw.get("file_hash", ""))
        if file_hash and not file_hash.startswith(SPARSE_HASH_PREFIX):
            raise RuntimeError("Invalid sparse file hash in backup recipe")
        return {
            "format": fmt, "file_hash": file_hash, "size": size,
            "ranges": ranges, "chunks": chunks,
        }
    try:
        chunks = [_validate_recipe_chunk(item) for item in chunks_raw]
    except ValueError as exc:
        raise RuntimeError(f"Invalid chunk entry in backup recipe: {exc}") from exc
    return {"format": fmt, "file_hash": str(raw.get("file_hash", "")), "size": size, "chunks": chunks}


def recipe_is_sparse(recipe: dict) -> bool:
    return recipe.get("format") == SPARSE_RECIPE_FORMAT


def parse_recipe_bytes(data: bytes) -> dict:
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not read backup recipe: {exc}") from exc
    return _parse_recipe_object(raw)


def load_recipe(path: Path) -> dict:
    try:
        return parse_recipe_bytes(Path(path).read_bytes())
    except OSError as exc:
        raise RuntimeError(f"Could not read backup recipe: {exc}") from exc


def s3_client(
    endpoint: str,
    region: str,
    bucket: str,
    access_key_id: str,
    secret_access_key: str,
    allow_http: bool = False,
    path_style: bool = True,
) -> Any:
    if _engine is None:
        raise RuntimeError("Storage engine is not available")
    return _engine.S3Client(
        endpoint, region, bucket, access_key_id, secret_access_key,
        allow_http, path_style,
    )


def _temp_path(dest: Path) -> Path:
    """Unique temp name per process and thread so parallel copies do not collide."""
    return dest.with_name(f"{dest.name}.{os.getpid()}.{threading.get_ident()}.ghosttmp")


def _write_atomic(dest: Path, payload: bytes) -> None:
    """Flush bytes to disk, then replace the destination atomically."""
    tmp = _temp_path(dest)
    try:
        with open(tmp, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(dest)
        if hasattr(os, "O_DIRECTORY"):
            try:
                dir_fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
    finally:
        tmp.unlink(missing_ok=True)


def write_recipe(dest: Path, recipe: dict, secondary_dest: Optional[Path] = None) -> None:
    payload = json.dumps(recipe, separators=(",", ":"), sort_keys=True).encode("utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(dest, payload)
    if secondary_dest is not None:
        try:
            secondary_dest.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(secondary_dest, payload)
        except OSError as exc:
            logger.warning(f"Secondary SSD recipe copy failed for {dest.name}: {exc}")


class ChunkStore:
    """Reads and writes chunk files for one LocalSyncer instance."""

    def __init__(self, config: Any, crypto: Any, manifest: Any):
        self._config = config
        self._crypto = crypto
        self._manifest = manifest

    @property
    def key_fingerprint(self) -> str:
        if self._crypto.enabled:
            fp = self._crypto.key_fingerprint
            if isinstance(fp, str) and fp:
                return fp
        return "plain"

    def _compression_level(self) -> int:
        value = getattr(self._config, "compression_level", 3)
        if isinstance(value, bool) or not isinstance(value, int):
            return 3
        return max(0, min(22, value))

    def _roots(self) -> list[Path]:
        roots: list[Path] = []
        ssd = getattr(self._config, "ssd_path", "")
        if isinstance(ssd, str) and ssd:
            try:
                roots.append(Path(local_target_path(ssd)))
            except NetworkTargetError as exc:
                raise RuntimeError(str(exc)) from exc
        secondary = getattr(self._config, "secondary_ssd_path", "")
        if isinstance(secondary, str) and secondary:
            try:
                roots.append(Path(local_target_path(secondary)))
            except NetworkTargetError as exc:
                raise RuntimeError(str(exc)) from exc
        return roots

    def _primary_root(self) -> Path:
        roots = self._roots()
        if not roots:
            raise RuntimeError("SSD path is not configured")
        return roots[0]

    def chunk_path(self, root: Path, hash_hex: str, key_fp: str) -> Path:
        return root / chunk_rel_path(hash_hex, key_fp)

    def get_existing(self, hash_hex: str, key_fp: str) -> Optional[dict]:
        """Return stored metadata when a valid chunk file already exists."""
        rel = chunk_rel_path(hash_hex, key_fp)
        primary = self._primary_root() / rel
        if not primary.exists():
            return None
        row = self._manifest.get_chunk(hash_hex, key_fp)
        if not row:
            try:
                blob = primary.read_bytes()
                _, _, flags, original_size = _CHUNK_HEADER.unpack(blob[: _CHUNK_HEADER.size])
            except (OSError, struct.error):
                return None
            row = {
                "hash": hash_hex,
                "key_fingerprint": key_fp,
                "original_size": original_size,
                "stored_size": len(blob),
                "compression": 1 if flags & _FLAG_COMPRESSED else 0,
            }
            self._manifest.add_chunk(
                hash_hex, key_fp, original_size, len(blob),
                1 if flags & _FLAG_COMPRESSED else 0,
            )
        self.ensure_mirror(hash_hex, key_fp)
        return {
            "hash": hash_hex,
            "key_fingerprint": key_fp,
            "original_size": int(row["original_size"]),
            "stored_size": int(row["stored_size"]),
            "compression": int(row["compression"]),
        }

    def ensure_mirror(self, hash_hex: str, key_fp: str) -> None:
        roots = self._roots()
        if len(roots) < 2:
            return
        rel = chunk_rel_path(hash_hex, key_fp)
        source = roots[0] / rel
        target = roots[1] / rel
        if not source.exists() or target.exists():
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(target, source.read_bytes())
        except OSError as exc:
            logger.warning(f"Secondary SSD chunk copy failed for {hash_hex[:8]}…: {exc}")

    def _encode_chunk(self, data: bytes, level: int) -> bytes:
        flags = 0
        payload = data
        if level > 0:
            payload = compress_chunk(payload, level)
            flags |= _FLAG_COMPRESSED
        if self._crypto.enabled:
            payload = self._crypto.encrypt_blob(payload)
            flags |= _FLAG_ENCRYPTED
        return _CHUNK_HEADER.pack(_CHUNK_MAGIC, _CHUNK_VERSION, flags, len(data)) + payload

    def _decode_chunk(self, blob: bytes, hash_hex: str) -> bytes:
        if len(blob) < _CHUNK_HEADER.size:
            raise RuntimeError("Corrupt chunk: file is too short")
        magic, version, flags, original_size = _CHUNK_HEADER.unpack(blob[: _CHUNK_HEADER.size])
        if magic != _CHUNK_MAGIC or version != _CHUNK_VERSION:
            raise RuntimeError("Corrupt chunk: bad header")
        payload = blob[_CHUNK_HEADER.size:]
        if flags & _FLAG_ENCRYPTED:
            if not self._crypto.enabled:
                raise RuntimeError("Chunk is encrypted but no encryption key is configured")
            try:
                payload = self._crypto.decrypt_blob(payload)
            except Exception as exc:
                raise RuntimeError(f"Could not decrypt chunk {hash_hex[:8]}…: {exc}") from exc
        if flags & _FLAG_COMPRESSED:
            try:
                data = decompress_chunk(payload, original_size)
            except Exception as exc:
                raise RuntimeError(f"Could not decompress chunk {hash_hex[:8]}…: {exc}") from exc
        else:
            data = payload
        if len(data) != original_size:
            raise RuntimeError(f"Chunk size mismatch for {hash_hex[:8]}…")
        if hashlib.sha256(data).hexdigest() != hash_hex:
            raise RuntimeError(f"Chunk content hash mismatch for {hash_hex[:8]}…")
        return data

    def store_chunk(self, hash_hex: str, data: bytes, verify: bool = True) -> dict:
        """Write a new chunk to the primary SSD and its mirror. Returns metadata."""
        fp = self.key_fingerprint
        chunk_rel_path(hash_hex, fp)  # validate hash and fingerprint early
        level = self._compression_level()
        blob = self._encode_chunk(data, level)
        roots = self._roots()
        primary = roots[0] / chunk_rel_path(hash_hex, fp)
        primary.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(primary, blob)

        for mirror_root in roots[1:]:
            try:
                mirror = mirror_root / chunk_rel_path(hash_hex, fp)
                mirror.parent.mkdir(parents=True, exist_ok=True)
                _write_atomic(mirror, blob)
            except OSError as exc:
                logger.warning(f"Secondary SSD chunk copy failed for {hash_hex[:8]}…: {exc}")

        if verify:
            try:
                stored = primary.read_bytes()
                checked = self._decode_chunk(stored, hash_hex)
            except Exception as exc:
                primary.unlink(missing_ok=True)
                for mirror_root in roots[1:]:
                    (mirror_root / chunk_rel_path(hash_hex, fp)).unlink(missing_ok=True)
                raise RuntimeError(f"Chunk verification failed after write: {exc}") from exc
            if len(checked) != len(data) or hashlib.sha256(checked).hexdigest() != hash_hex:
                primary.unlink(missing_ok=True)
                raise RuntimeError("Chunk verification failed after write")

        self._manifest.add_chunk(
            hash_hex, fp, len(data), len(blob), 1 if level > 0 else 0
        )
        return {
            "hash": hash_hex,
            "key_fingerprint": fp,
            "original_size": len(data),
            "stored_size": len(blob),
            "compression": 1 if level > 0 else 0,
        }

    def read_chunk(self, hash_hex: str, key_fp: str, roots: Optional[list[Path]] = None) -> bytes:
        rel = chunk_rel_path(hash_hex, key_fp)
        search = roots if roots is not None else self._roots()
        for root in search:
            path = root / rel
            if not path.exists():
                continue
            return self._decode_chunk(path.read_bytes(), hash_hex)
        raise FileNotFoundError(f"Chunk {hash_hex[:8]}… is missing from the SSD")

    def verify_chunk_file(self, root: Path, hash_hex: str, key_fp: str) -> bytes:
        path = root / chunk_rel_path(hash_hex, key_fp)
        if not path.exists():
            raise FileNotFoundError(f"Chunk {hash_hex[:8]}… is missing from the SSD")
        return self._decode_chunk(path.read_bytes(), hash_hex)

    def decode_chunk_blob(self, blob: bytes, hash_hex: str) -> bytes:
        """Decrypt and decompress a chunk blob downloaded from cloud storage."""
        return self._decode_chunk(blob, hash_hex)

    def delete_chunk_files(self, hash_hex: str, key_fp: str) -> None:
        rel = chunk_rel_path(hash_hex, key_fp)
        for root in self._roots():
            path = root / rel
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(f"Could not remove chunk {hash_hex[:8]}…: {exc}")


def remove_empty_dirs(root: Path) -> None:
    """Remove empty shard folders left behind after chunk garbage collection."""
    base = root / CHUNK_DIR
    if not base.exists():
        return
    for path in sorted(base.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass
