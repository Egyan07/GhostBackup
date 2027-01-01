"""
cloud.py — S3-compatible incremental offsite sync and direct cloud restore.

All network traffic goes through the Rust storage engine (S3Client). This module
plans which chunks/files need to be uploaded, encrypts the manifest snapshot,
restores files straight from cloud objects, and provides status helpers for the
API and UI.
"""

import hashlib
import json
import logging
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from chunk_store import (
    ChunkStore,
    chunk_rel_path,
    parse_recipe_bytes,
    recipe_is_sparse,
    s3_client,
    storage_available,
)
from config import ConfigManager
from manifest import ManifestDB
from network_target import NetworkTargetError, local_target_path
from ransomware import is_backups_paused
from syncer import (
    _STREAM_MAGIC,
    LocalSyncer,
    _CryptoHelper,
    _extended_path,
    _hash_file,
    _is_sparse_container,
    _restore_sparse_container,
    _write_sparse_chunks,
    restore_rel_path,
)
from utils import fmt_bytes, fmt_duration

logger = logging.getLogger("cloud")

CLOUD_MANIFEST_KEY = "manifest/ghostbackup.db"
CLOUD_CHUNKS_PREFIX = "chunks/"
CLOUD_FILES_PREFIX = "files/"
CLOUD_IMAGES_PREFIX = "images/"
CLOUD_MANIFEST_PREFIX = "manifest/"


class CloudError(RuntimeError):
    """Raised when cloud sync or restore cannot continue."""


def cloud_chunk_key(hash_hex: str, key_fp: str) -> str:
    rel = chunk_rel_path(hash_hex, key_fp)
    return rel.as_posix().removeprefix(".ghostbackup/")


def cloud_file_key(row: dict) -> str:
    try:
        run_id = int(row.get("run_id") or 0)
        file_id = int(row.get("id") or 0)
    except (TypeError, ValueError) as exc:
        raise CloudError("Invalid file record for cloud restore") from exc
    if run_id <= 0 or file_id <= 0:
        raise CloudError("Invalid file record for cloud restore")
    suffix = "json" if row.get("storage_format") == "chunked" else "bin"
    return f"files/run_{run_id}/{file_id}.{suffix}"


def _cache_dir(config: ConfigManager) -> Path:
    seed = f"{config.cloud_endpoint}|{config.cloud_bucket}|{config.cloud_prefix}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / "GhostBackupCloud" / digest


def clear_manifest_cache(config: ConfigManager) -> None:
    cache_dir = _cache_dir(config)
    for name in ("manifest.db", "manifest.db-wal", "manifest.db-shm",
                 "manifest.db-journal", "manifest.db.tmp", "manifest.download"):
        try:
            (cache_dir / name).unlink(missing_ok=True)
        except OSError:
            pass


def _cfg_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _cfg_bool(value: Any, default: bool = False) -> bool:
    return value if isinstance(value, bool) else default


def cloud_status(config: ConfigManager, syncer: Optional[LocalSyncer] = None) -> dict:
    """Return non-secret cloud status for the API and UI."""
    engine_ok = storage_available()
    syncer_encryption = getattr(syncer, "encryption_active", None) if syncer is not None else None
    if isinstance(syncer_encryption, bool):
        encryption_ok = syncer_encryption
    else:
        raw_encrypted = getattr(config, "encryption_enabled", False)
        encryption_ok = raw_encrypted if isinstance(raw_encrypted, bool) else False

    bucket = _cfg_str(getattr(config, "cloud_bucket", ""))
    endpoint = _cfg_str(getattr(config, "cloud_endpoint", ""))
    region = _cfg_str(getattr(config, "cloud_region", "auto")) or "auto"
    prefix = _cfg_str(getattr(config, "cloud_prefix", "ghostbackup")) or "ghostbackup"
    access_key = _cfg_str(getattr(config, "cloud_access_key_id", ""))
    secret_present = bool(_cfg_str(getattr(config, "cloud_secret_access_key", "")))
    missing = []
    if not bucket:
        missing.append("bucket")
    if not access_key:
        missing.append("access key ID")
    if not secret_present:
        missing.append("secret access key")

    reason = ""
    if not engine_ok:
        reason = "Storage engine is not available"
    elif not encryption_ok:
        reason = "Turn on backup encryption before cloud sync"
    elif missing:
        reason = "Missing cloud settings: " + ", ".join(missing)

    available = engine_ok and encryption_ok and not missing
    lock_days_value = getattr(config, "cloud_lock_days", 30)
    if isinstance(lock_days_value, bool) or not isinstance(lock_days_value, int):
        lock_days_value = 30
    enabled = _cfg_bool(getattr(config, "cloud_enabled", False), False)
    return {
        "enabled": enabled,
        "configured": not missing,
        "available": available,
        "ready": enabled and available,
        "reason": reason,
        "encryption_required": True,
        "encryption_ok": encryption_ok,
        "engine_available": engine_ok,
        "endpoint": endpoint,
        "region": region,
        "bucket": bucket,
        "prefix": prefix,
        "access_key_id": access_key,
        "has_secret": secret_present,
        "path_style": _cfg_bool(getattr(config, "cloud_path_style", True), True),
        "allow_http": _cfg_bool(getattr(config, "cloud_allow_http", False), False),
        "sync_after_backup": _cfg_bool(getattr(config, "cloud_sync_after_backup", True), True),
        "lock_days": max(0, min(3650, lock_days_value)),
    }


class CloudBackend:
    """Thin prefix-aware wrapper around the Rust S3 client."""

    def __init__(self, config: ConfigManager):
        self._config = config
        self.prefix = config.cloud_prefix
        if not storage_available():
            raise CloudError("Storage engine is not available")
        if not config.cloud_bucket:
            raise CloudError("Cloud bucket is not configured")
        if not config.cloud_access_key_id or not config.cloud_secret_access_key:
            raise CloudError("Cloud access key or secret key is missing")
        try:
            self._client = s3_client(
                config.cloud_endpoint,
                config.cloud_region,
                config.cloud_bucket,
                config.cloud_access_key_id,
                config.cloud_secret_access_key,
                allow_http=bool(config.cloud_allow_http),
                path_style=bool(config.cloud_path_style),
            )
        except Exception as exc:
            raise CloudError(f"Could not create cloud client: {exc}") from exc

    def _full_key(self, key: str) -> str:
        return f"{self.prefix}/{key}" if self.prefix else key

    def _relative(self, full_key: str) -> str:
        base = f"{self.prefix}/" if self.prefix else ""
        if base and full_key.startswith(base):
            return full_key[len(base):]
        return full_key

    def put_file(self, key: str, path: Path) -> None:
        try:
            self._client.put_file(self._full_key(key), str(path))
        except Exception as exc:
            raise CloudError(f"Cloud upload failed for {key}: {exc}") from exc

    def put_bytes(self, key: str, data: bytes) -> None:
        try:
            self._client.put(self._full_key(key), data)
        except Exception as exc:
            raise CloudError(f"Cloud upload failed for {key}: {exc}") from exc

    def get_bytes(self, key: str) -> bytes:
        try:
            return bytes(self._client.get(self._full_key(key)))
        except FileNotFoundError as exc:
            raise CloudError(f"Cloud object not found: {key}") from exc
        except Exception as exc:
            raise CloudError(f"Cloud download failed for {key}: {exc}") from exc

    def get_to_file(self, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._client.get_to_file(self._full_key(key), str(path))
        except FileNotFoundError as exc:
            raise CloudError(f"Cloud object not found: {key}") from exc
        except Exception as exc:
            raise CloudError(f"Cloud download failed for {key}: {exc}") from exc

    def delete(self, key: str) -> None:
        try:
            self._client.delete(self._full_key(key))
        except Exception as exc:
            raise CloudError(f"Cloud delete failed for {key}: {exc}") from exc

    def list(self, prefix: str = "") -> list[str]:
        full_prefix = self._full_key(prefix) if prefix else self.prefix
        try:
            keys = self._client.list(full_prefix)
        except Exception as exc:
            raise CloudError(f"Cloud listing failed: {exc}") from exc
        base = f"{self.prefix}/" if self.prefix else ""
        result = []
        for key in keys:
            text = str(key)
            if base:
                if not text.startswith(base):
                    continue
                text = text[len(base):]
            if prefix and not text.startswith(prefix):
                continue
            result.append(text)
        return result

    def list_with_times(self, prefix: str = "") -> dict[str, int]:
        """Return {relative_key: last_modified_unix} for lock-window checks."""
        full_prefix = self._full_key(prefix) if prefix else self.prefix
        try:
            items = self._client.list_details(full_prefix)
        except Exception as exc:
            raise CloudError(f"Cloud listing failed: {exc}") from exc
        base = f"{self.prefix}/" if self.prefix else ""
        result: dict[str, int] = {}
        for key, timestamp in items:
            text = str(key)
            if base:
                if not text.startswith(base):
                    continue
                text = text[len(base):]
            if prefix and not text.startswith(prefix):
                continue
            try:
                result[text] = int(timestamp)
            except (TypeError, ValueError):
                continue
        return result


class CloudSyncer:
    """Incremental sync to S3-compatible storage and direct cloud restore."""

    def __init__(
        self,
        config: ConfigManager,
        manifest: ManifestDB,
        syncer: Optional[LocalSyncer] = None,
    ):
        self._config = config
        self._manifest = manifest
        crypto = getattr(syncer, "_crypto", None) if syncer is not None else None
        if crypto is None:
            crypto = _CryptoHelper(
                config.encryption_key,
                salt=config.hkdf_salt,
                require_encryption=False,
            )
        self._crypto = crypto
        self._chunk_store = ChunkStore(config, crypto, manifest)
        self._backend: Optional[CloudBackend] = None

    def _get_backend(self) -> CloudBackend:
        if self._backend is None:
            self._backend = CloudBackend(self._config)
        return self._backend

    def _require_restore_ready(self) -> None:
        if not storage_available():
            raise CloudError("Storage engine is not available")
        if not self._config.cloud_bucket:
            raise CloudError("Cloud bucket is not configured")
        if not self._config.cloud_access_key_id or not self._config.cloud_secret_access_key:
            raise CloudError("Cloud access key or secret key is missing")
        if not self._crypto.enabled:
            raise CloudError("The encryption key is needed to read cloud backups")

    # ── Sync ──────────────────────────────────────────────────────────────────

    def sync(self) -> dict:
        cfg = self._config
        if not cfg.cloud_enabled:
            raise CloudError("Cloud sync is turned off")
        if is_backups_paused(self._manifest):
            raise CloudError(
                "Backups are paused after a possible ransomware attack. "
                "Check your files, then click Resume backups in Settings."
            )
        if not storage_available():
            raise CloudError("Storage engine is not available")
        if not self._crypto.enabled or self._chunk_store.key_fingerprint == "plain":
            raise CloudError("Cloud sync needs backup encryption")
        backend = self._get_backend()

        ssd_value = cfg.ssd_path
        if not ssd_value:
            raise CloudError("Backup SSD path is not configured")
        try:
            ssd_root = Path(local_target_path(ssd_value))
        except NetworkTargetError as exc:
            raise CloudError(str(exc)) from exc
        current_fp = self._chunk_store.key_fingerprint

        rows = self._manifest.get_all_file_rows_for_cloud()
        desired_files: dict[str, Path] = {}
        desired_chunks: dict[tuple[str, str], Path] = {}
        live_file_ids: set[int] = set()
        live_image_ids: set[int] = set()

        for row in rows:
            backup_path = str(row.get("backup_path") or "")
            if not backup_path:
                continue
            local_path = Path(backup_path)
            if not local_path.exists():
                continue  # pruned or removed locally

            file_fp = str(row.get("key_fingerprint") or "")
            if file_fp != current_fp:
                raise CloudError(
                    f"Backup file '{row.get('name', '')}' is not encrypted with the current key. "
                    "Run a new encrypted backup before cloud sync."
                )
            key = cloud_file_key(row)
            desired_files[key] = local_path
            live_file_ids.add(int(row["id"]))

            if row.get("storage_format") == "chunked":
                refs = self._manifest.get_file_chunks(int(row["id"]))
                for ref in refs:
                    hash_hex = str(ref["chunk_hash"])
                    key_fp = str(ref["key_fingerprint"])
                    if key_fp != current_fp:
                        raise CloudError(
                            f"Backup chunk for '{row.get('name', '')}' uses a different key. "
                            "Run a new encrypted backup before cloud sync."
                        )
                    local_chunk = ssd_root / chunk_rel_path(hash_hex, key_fp)
                    if not local_chunk.exists():
                        raise CloudError(
                            f"Local chunk is missing for '{row.get('name', '')}': {hash_hex[:8]}…"
                        )
                    desired_chunks[(hash_hex, key_fp)] = local_chunk

        get_images = getattr(self._manifest, "get_successful_images_for_cloud", None)
        images = get_images() if callable(get_images) else []
        if not isinstance(images, list):
            images = []
        for image in images:
            if not isinstance(image, dict):
                continue
            image_id = int(image.get("id") or 0)
            recipe_path = str(image.get("recipe_path") or "")
            if image_id <= 0 or not recipe_path:
                continue
            local_path = Path(recipe_path)
            if not local_path.exists():
                continue  # removed locally
            desired_files[f"images/image_{image_id}.json"] = local_path
            live_image_ids.add(image_id)
            for ref in self._manifest.get_image_chunks(image_id):
                hash_hex = str(ref["chunk_hash"])
                key_fp = str(ref["key_fingerprint"])
                if key_fp != current_fp:
                    raise CloudError(
                        f"Image #{image_id} uses a different encryption key. "
                        "Run a new encrypted backup before cloud sync."
                    )
                local_chunk = ssd_root / chunk_rel_path(hash_hex, key_fp)
                if not local_chunk.exists():
                    raise CloudError(
                        f"Local chunk is missing for image #{image_id}: {hash_hex[:8]}…"
                    )
                desired_chunks[(hash_hex, key_fp)] = local_chunk

        wanted_chunks = {
            cloud_chunk_key(hash_hex, key_fp): path
            for (hash_hex, key_fp), path in desired_chunks.items()
        }
        wanted_files = desired_files

        remote_chunk_times = backend.list_with_times(CLOUD_CHUNKS_PREFIX)
        remote_file_times = backend.list_with_times(CLOUD_FILES_PREFIX)
        remote_image_times = backend.list_with_times(CLOUD_IMAGES_PREFIX)
        remote_manifest_times = backend.list_with_times(CLOUD_MANIFEST_PREFIX)
        remote_chunks = set(remote_chunk_times)
        remote_files = set(remote_file_times)
        remote_images = set(remote_image_times)
        remote_manifest = set(remote_manifest_times)
        remote_times: dict[str, int] = {}
        remote_times.update(remote_chunk_times)
        remote_times.update(remote_file_times)
        remote_times.update(remote_image_times)
        remote_times.update(remote_manifest_times)

        uploaded_chunks = 0
        uploaded_files = 0
        bytes_uploaded = 0

        for key in sorted(wanted_chunks):
            if key in remote_chunks:
                continue
            path = wanted_chunks[key]
            backend.put_file(key, path)
            uploaded_chunks += 1
            bytes_uploaded += path.stat().st_size

        for key in sorted(wanted_files):
            if key in remote_files:
                continue
            path = wanted_files[key]
            backend.put_file(key, path)
            uploaded_files += 1
            bytes_uploaded += path.stat().st_size

        with tempfile.TemporaryDirectory(prefix="ghostbackup_cloud_") as tmpdir:
            raw_snapshot = Path(tmpdir) / "ghostbackup.db"
            encrypted_snapshot = Path(tmpdir) / "ghostbackup.gbenc"
            self._manifest.snapshot_to(raw_snapshot)
            self._filter_snapshot_manifest(raw_snapshot, live_file_ids, live_image_ids)
            self._crypto.encrypt_chunks(raw_snapshot, encrypted_snapshot, 1024 * 1024)
            backend.put_file(CLOUD_MANIFEST_KEY, encrypted_snapshot)
            bytes_uploaded += encrypted_snapshot.stat().st_size

        deleted = 0
        locked_kept = 0
        wanted_image_keys = {
            key for key in wanted_files if key.startswith(CLOUD_IMAGES_PREFIX)
        }
        stale_files = {
            key
            for key in (remote_files - set(wanted_files))
            if not key.startswith(CLOUD_IMAGES_PREFIX)
        }
        stale_images = remote_images - wanted_image_keys
        stale_chunks = remote_chunks - set(wanted_chunks)
        extra_manifests = remote_manifest - {CLOUD_MANIFEST_KEY}
        lock_days = getattr(cfg, "cloud_lock_days", 30)
        if isinstance(lock_days, bool) or not isinstance(lock_days, int):
            lock_days = 30
        lock_seconds = max(0, lock_days) * 86400
        now_ts = time.time()
        for key in sorted(stale_files | stale_images | stale_chunks | extra_manifests):
            uploaded_ts = remote_times.get(key)
            if lock_seconds > 0 and (
                uploaded_ts is None or (now_ts - uploaded_ts) < lock_seconds
            ):
                locked_kept += 1
                continue
            backend.delete(key)
            deleted += 1

        clear_manifest_cache(cfg)
        return {
            "uploaded_chunks": uploaded_chunks,
            "uploaded_files": uploaded_files,
            "uploaded_manifest": True,
            "deleted": deleted,
            "locked_kept": locked_kept,
            "bytes_uploaded": bytes_uploaded,
            "chunks": len(wanted_chunks),
            "files": len(wanted_files),
            "synced_at": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    def _filter_snapshot_manifest(
        snapshot_path: Path,
        live_file_ids: set[int],
        live_image_ids: Optional[set[int]] = None,
    ) -> None:
        """Keep only uploaded file and image rows (and their chunks) in the cloud manifest."""
        conn = sqlite3.connect(str(snapshot_path))
        try:
            conn.execute("CREATE TEMP TABLE IF NOT EXISTS live_file_ids (id INTEGER PRIMARY KEY)")
            conn.execute("DELETE FROM live_file_ids")
            if live_file_ids:
                conn.executemany(
                    "INSERT OR IGNORE INTO live_file_ids (id) VALUES (?)",
                    [(file_id,) for file_id in sorted(live_file_ids)],
                )
            conn.execute(
                "DELETE FROM file_chunks WHERE file_id NOT IN (SELECT id FROM live_file_ids)"
            )
            conn.execute(
                "DELETE FROM files WHERE id NOT IN (SELECT id FROM live_file_ids)"
            )
            conn.execute(
                "DELETE FROM runs WHERE id NOT IN (SELECT DISTINCT run_id FROM files)"
            )
            has_images = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='images'"
            ).fetchone()
            if has_images:
                conn.execute(
                    "CREATE TEMP TABLE IF NOT EXISTS live_image_ids (id INTEGER PRIMARY KEY)"
                )
                conn.execute("DELETE FROM live_image_ids")
                image_ids = live_image_ids or set()
                if image_ids:
                    conn.executemany(
                        "INSERT OR IGNORE INTO live_image_ids (id) VALUES (?)",
                        [(image_id,) for image_id in sorted(image_ids)],
                    )
                conn.execute(
                    "DELETE FROM image_chunks WHERE image_id NOT IN (SELECT id FROM live_image_ids)"
                )
                conn.execute(
                    "DELETE FROM images WHERE id NOT IN (SELECT id FROM live_image_ids)"
                )
            conn.execute(
                "DELETE FROM chunks WHERE NOT EXISTS ("
                "SELECT 1 FROM file_chunks fc WHERE fc.chunk_hash = chunks.hash "
                "AND fc.key_fingerprint = chunks.key_fingerprint)"
                " AND NOT EXISTS ("
                "SELECT 1 FROM image_chunks ic WHERE ic.chunk_hash = chunks.hash "
                "AND ic.key_fingerprint = chunks.key_fingerprint)"
            )
            conn.commit()
        finally:
            conn.close()

    # ── Cloud manifest cache ──────────────────────────────────────────────────

    def _validate_manifest_file(self, path: Path) -> None:
        try:
            conn = sqlite3.connect(str(path))
            try:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise CloudError(f"Cloud backup manifest is invalid: {exc}") from exc
        if "runs" not in tables or "files" not in tables:
            raise CloudError("Cloud backup manifest is missing required tables")

    def _fetch_manifest(self, force: bool = False) -> Path:
        self._require_restore_ready()
        cache_dir = _cache_dir(self._config)
        manifest_path = cache_dir / "manifest.db"
        if not force and manifest_path.exists():
            try:
                self._validate_manifest_file(manifest_path)
                return manifest_path
            except CloudError:
                manifest_path.unlink(missing_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        for name in ("manifest.db.tmp", "manifest.download"):
            (cache_dir / name).unlink(missing_ok=True)
        raw_path = cache_dir / "manifest.download"
        backend = self._get_backend()
        backend.get_to_file(CLOUD_MANIFEST_KEY, raw_path)
        try:
            with open(raw_path, "rb") as fh:
                head = fh.read(len(_STREAM_MAGIC))
            if head == _STREAM_MAGIC:
                if not self._crypto.enabled:
                    raise CloudError("Cloud backup manifest is encrypted; encryption key is missing")
                tmp_plain = cache_dir / "manifest.db.tmp"
                try:
                    self._crypto.decrypt_to(raw_path, tmp_plain)
                except Exception as exc:
                    raise CloudError(f"Could not decrypt cloud backup manifest: {exc}") from exc
                tmp_plain.replace(manifest_path)
            elif head.startswith(b"SQLite format 3"):
                raw_path.replace(manifest_path)
            else:
                raise CloudError("Cloud backup manifest is invalid or damaged")
        finally:
            raw_path.unlink(missing_ok=True)
        self._validate_manifest_file(manifest_path)
        return manifest_path

    @staticmethod
    def _format_run_row(row: dict) -> dict:
        run = dict(row)
        run["bytes_human"] = fmt_bytes(int(run.get("bytes_transferred") or 0))
        run["duration_human"] = fmt_duration(int(run.get("duration_seconds") or 0))
        return run

    def list_runs(self, limit: int = 30, force: bool = True) -> list[dict]:
        manifest_path = self._fetch_manifest(force=force)
        conn = sqlite3.connect(str(manifest_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """SELECT id, started_at, finished_at, status, full_backup,
                          files_transferred, files_failed, bytes_transferred,
                          duration_seconds, pruned
                   FROM runs
                   ORDER BY started_at DESC, id DESC
                   LIMIT ?""",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
        return [self._format_run_row(dict(row)) for row in rows]

    @staticmethod
    def _snapshot_file_rows(conn: sqlite3.Connection, run_id: int,
                            library: Optional[str] = None) -> list[dict]:
        where = []
        params: list[Any] = [run_id]
        if library:
            where.append("f.source_label = ?")
            params.append(library)
        sql = (
            "SELECT f.* FROM files f "
            "WHERE f.id = ("
            "  SELECT MAX(f2.id) FROM files f2 "
            "  JOIN runs r2 ON r2.id = f2.run_id "
            "  WHERE f2.source_label = f.source_label "
            "    AND f2.original_path = f.original_path "
            "    AND r2.id <= ? AND r2.status IN ('success', 'partial')"
            ")"
        )
        if where:
            sql += " AND " + " AND ".join(where)
        sql += " ORDER BY f.source_label, f.original_path"
        return [dict(row) for row in conn.execute(sql, tuple(params)).fetchall()]

    @staticmethod
    def _snapshot_library_summary(conn: sqlite3.Connection, run_id: int) -> dict[str, dict]:
        rows = conn.execute(
            """SELECT s.source_label, COUNT(*) AS files_transferred,
                      COALESCE(SUM(s.size), 0) AS bytes
               FROM (
                   SELECT f.source_label, f.size
                   FROM files f
                   WHERE f.id = (
                       SELECT MAX(f2.id) FROM files f2
                       JOIN runs r2 ON r2.id = f2.run_id
                       WHERE f2.source_label = f.source_label
                         AND f2.original_path = f.original_path
                         AND r2.id <= ?
                         AND r2.status IN ('success', 'partial')
                   )
               ) s
               GROUP BY s.source_label
               ORDER BY s.source_label""",
            (run_id,),
        ).fetchall()
        return {
            row["source_label"]: {
                "status": "success",
                "files_transferred": row["files_transferred"],
                "files_failed": 0,
                "size_gb": round((row["bytes"] or 0) / 1073741824, 2),
            }
            for row in rows
        }

    def get_run(self, run_id: int, force: bool = False) -> Optional[dict]:
        manifest_path = self._fetch_manifest(force=force)
        conn = sqlite3.connect(str(manifest_path))
        conn.row_factory = sqlite3.Row
        snapshot_summary: dict[str, dict] = {}
        try:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row:
                snapshot_summary = self._snapshot_library_summary(conn, run_id)
        finally:
            conn.close()
        if not row:
            return None
        run = dict(row)
        summary_raw = run.get("folder_summary") or run.get("library_summary") or "{}"
        try:
            summary = json.loads(summary_raw)
        except (TypeError, json.JSONDecodeError):
            summary = {}
        run["folder_summary"] = summary
        run["library_summary"] = summary
        try:
            run["errors"] = json.loads(run.get("errors") or "[]")
        except (TypeError, json.JSONDecodeError):
            run["errors"] = []
        run["snapshot_summary"] = snapshot_summary
        return self._format_run_row(run)

    def get_files(self, run_id: int, library: Optional[str] = None) -> list[dict]:
        manifest_path = self._fetch_manifest(force=False)
        conn = sqlite3.connect(str(manifest_path))
        conn.row_factory = sqlite3.Row
        try:
            if library:
                rows = conn.execute(
                    "SELECT * FROM files WHERE run_id = ? AND source_label = ?",
                    (run_id, library),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM files WHERE run_id = ?", (run_id,)
                ).fetchall()
        finally:
            conn.close()
        return [dict(row) for row in rows]

    def get_snapshot_files(self, run_id: int, library: Optional[str] = None) -> list[dict]:
        manifest_path = self._fetch_manifest(force=False)
        conn = sqlite3.connect(str(manifest_path))
        conn.row_factory = sqlite3.Row
        try:
            return self._snapshot_file_rows(conn, run_id, library)
        finally:
            conn.close()

    # ── Direct restore from cloud ─────────────────────────────────────────────

    def restore_files(
        self,
        files: list[dict],
        destination: str,
        on_progress: Optional[Callable[[str, int], None]] = None,
        overwrite: bool = False,
        use_original_path: bool = False,
    ) -> dict:
        self._require_restore_ready()
        backend = self._get_backend()
        dest_root = None if use_original_path else Path(destination).resolve()
        if dest_root is not None:
            dest_root.mkdir(parents=True, exist_ok=True)

        restored = 0
        failed = 0
        skipped = 0
        errors: list[dict] = []
        hash_chunk = 65536

        for f in files:
            rel_path = restore_rel_path(f, self._config.get_enabled_sources())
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

            if dest.exists() and not overwrite:
                skipped += 1
                errors.append({
                    "file": str(rel_path),
                    "error": "Skipped: a file with this name is already at the destination",
                })
                continue

            tmp_dest = dest.with_name(dest.name + ".ghostrestore")
            cloud_tmp = dest.with_name(dest.name + ".cloudtmp")
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                key = cloud_file_key(f)
                recipe_hash = ""
                actual_hash = ""
                if f.get("storage_format") == "chunked":
                    recipe = parse_recipe_bytes(backend.get_bytes(key))

                    def _fetch_chunk(entry: dict[str, Any]) -> bytes:
                        chunk_key = cloud_chunk_key(entry["hash"], entry["key_fingerprint"])
                        blob = backend.get_bytes(chunk_key)
                        try:
                            return bytes(self._chunk_store.decode_chunk_blob(blob, entry["hash"]))
                        except Exception as exc:
                            raise RuntimeError(
                                f"Could not decrypt or verify cloud chunk {entry['hash'][:8]}…: {exc}"
                            ) from exc

                    if recipe_is_sparse(recipe):
                        actual_hash = _write_sparse_chunks(
                            recipe,
                            tmp_dest,
                            _fetch_chunk,
                            str(rel_path),
                            on_progress,
                        )
                    else:
                        total = 0
                        with open(_extended_path(tmp_dest), "wb") as fdst:
                            for entry in recipe["chunks"]:
                                data = _fetch_chunk(entry)
                                if len(data) != entry["size"]:
                                    raise RuntimeError("Chunk size does not match backup recipe")
                                fdst.write(data)
                                total += len(data)
                                if on_progress:
                                    on_progress(str(rel_path), len(data))
                        if total != recipe["size"]:
                            raise RuntimeError("Restored size does not match backup recipe")
                    recipe_hash = str(recipe.get("file_hash", ""))
                else:
                    backend.get_to_file(key, cloud_tmp)
                    if _is_sparse_container(cloud_tmp):
                        actual_hash = _restore_sparse_container(
                            self._crypto, cloud_tmp, tmp_dest, str(rel_path), on_progress
                        )
                    else:
                        if self._crypto.enabled:
                            self._crypto.decrypt_to(cloud_tmp, tmp_dest)
                        else:
                            shutil.copyfile(cloud_tmp, tmp_dest)
                        if on_progress:
                            on_progress(str(rel_path), tmp_dest.stat().st_size)

                expected = (f.get("xxhash") or "").strip() or recipe_hash
                if expected:
                    actual = actual_hash or _hash_file(tmp_dest, hash_chunk)
                    if actual != expected:
                        raise RuntimeError(
                            f"Restored file does not match the recorded hash "
                            f"(expected={expected[:8]}… got={actual[:8]}…)"
                        )
                tmp_dest.replace(dest)
                restored += 1
            except (PermissionError, OSError, RuntimeError, ValueError) as exc:
                errors.append({"file": str(rel_path), "error": str(exc)})
                failed += 1
            finally:
                tmp_dest.unlink(missing_ok=True)
                cloud_tmp.unlink(missing_ok=True)

        return {
            "restored": restored,
            "skipped": skipped,
            "failed": failed,
            "errors": errors,
        }
