"""
manifest.py — GhostBackup SQLite Manifest Database

Thread-safe SQLite wrapper that tracks backup runs, transferred files,
hash caches for incremental detection, structured logs, and an immutable
configuration audit trail for compliance reporting.
"""

import json
import logging
import os
import socket
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from utils import fmt_bytes as _fmt_bytes, fmt_duration as _fmt_duration, path_has_subfolder

logger = logging.getLogger("manifest")

DB_PATH = Path(os.getenv("GHOSTBACKUP_DB_PATH", str(Path(__file__).parent / "ghostbackup.db")))


class ManifestDB:
    """
    Thread-safe SQLite wrapper.
    WAL mode allows safe concurrent reads during backup writes.
    PRAGMA synchronous=FULL protects against data loss on power cut.
    """

    def __init__(self, db_path: Path = DB_PATH):
        self._path = db_path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            str(db_path),
            check_same_thread=False,
            detect_types=sqlite3.PARSE_DECLTYPES,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._record_file_count: int = 0
        self._migrate()
        logger.info(f"ManifestDB ready: {db_path}")

    @property
    def db_path(self) -> Path:
        """Path to the SQLite database file."""
        return self._path

    def backup_to(self, destination: Path) -> None:
        """Write a consistent snapshot of the live database using SQLite backup API."""
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp = destination.with_name(destination.name + ".ghosttmp")
        with self._lock:
            dest_conn = sqlite3.connect(str(tmp))
            try:
                self._conn.backup(dest_conn)
            finally:
                dest_conn.close()
        try:
            with open(tmp, "rb+") as handle:
                os.fsync(handle.fileno())
            os.replace(str(tmp), str(destination))
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    # ── Schema ────────────────────────────────────────────────────────────────

    _SCHEMA_VERSION = 12

    def _migrate(self) -> None:
        with self._lock:
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS schema_version (
                    version INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at          TEXT NOT NULL,
                    finished_at         TEXT,
                    status              TEXT NOT NULL DEFAULT 'running',
                    full_backup         INTEGER NOT NULL DEFAULT 0,
                    files_transferred   INTEGER NOT NULL DEFAULT 0,
                    files_skipped       INTEGER NOT NULL DEFAULT 0,
                    files_failed        INTEGER NOT NULL DEFAULT 0,
                    bytes_transferred   INTEGER NOT NULL DEFAULT 0,
                    duration_seconds    INTEGER,
                    folder_summary      TEXT,
                    errors              TEXT,
                    pruned              INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS files (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id          INTEGER NOT NULL REFERENCES runs(id),
                    source_label    TEXT NOT NULL,
                    name            TEXT NOT NULL,
                    original_path   TEXT NOT NULL,
                    backup_path     TEXT NOT NULL,
                    size            INTEGER NOT NULL DEFAULT 0,
                    xxhash          TEXT,
                    last_modified   REAL,
                    transferred_at  TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS file_hashes (
                    source_path     TEXT PRIMARY KEY,
                    xxhash          TEXT NOT NULL,
                    mtime           REAL NOT NULL,
                    size            INTEGER NOT NULL,
                    backed_up_at    TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS logs (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id      INTEGER NOT NULL REFERENCES runs(id),
                    logged_at   TEXT NOT NULL,
                    level       TEXT NOT NULL,
                    message     TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS config_audit (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    changed_at  TEXT NOT NULL,
                    field       TEXT NOT NULL,
                    old_value   TEXT,
                    new_value   TEXT NOT NULL,
                    machine     TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_files_run      ON files(run_id);
                CREATE INDEX IF NOT EXISTS idx_files_source   ON files(source_label);
                CREATE INDEX IF NOT EXISTS idx_files_orig     ON files(original_path);
                CREATE INDEX IF NOT EXISTS idx_files_versions ON files(source_label, original_path, id DESC);
                CREATE INDEX IF NOT EXISTS idx_logs_run       ON logs(run_id);
                CREATE INDEX IF NOT EXISTS idx_logs_level     ON logs(level);
                CREATE INDEX IF NOT EXISTS idx_runs_status    ON runs(status);
                CREATE INDEX IF NOT EXISTS idx_runs_started   ON runs(started_at DESC);
                CREATE INDEX IF NOT EXISTS idx_hashes_path    ON file_hashes(source_path);
                CREATE INDEX IF NOT EXISTS idx_audit_ts       ON config_audit(changed_at DESC);
            """)
            # Bootstrap schema_version if this is a fresh database
            row = self._conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()
            if row[0] == 0:
                self._conn.execute("INSERT INTO schema_version (version) VALUES (0)")
                self._conn.commit()

        # Apply incremental migrations outside the executescript block
        # so each step can be committed independently
        with self._lock:
            current = self._conn.execute(
                "SELECT version FROM schema_version"
            ).fetchone()[0]

            if current < 1:
                # v1: initial schema (already applied above via CREATE IF NOT EXISTS)
                self._conn.execute(
                    "UPDATE schema_version SET version = 1"
                )
                self._conn.commit()
                current = 1
                logger.info("DB migrated to schema v1")

            if current < 2:
                # v2: add library_summary alias column for backward compat queries
                try:
                    self._conn.execute(
                        "ALTER TABLE runs ADD COLUMN library_summary TEXT"
                    )
                except Exception:
                    pass  # column may already exist on older DBs
                self._conn.execute(
                    "UPDATE schema_version SET version = 2"
                )
                self._conn.commit()
                logger.info("DB migrated to schema v2")

            if current < 3:
                # v3: add key_fingerprint to files — tracks which encryption key was used
                try:
                    self._conn.execute(
                        "ALTER TABLE files ADD COLUMN key_fingerprint TEXT"
                    )
                except Exception:
                    pass  # column may already exist
                self._conn.execute(
                    "UPDATE schema_version SET version = 3"
                )
                self._conn.commit()
                logger.info("DB migrated to schema v3")

            if current < 4:
                self._conn.executescript("""
                    CREATE TABLE IF NOT EXISTS restore_drills (
                        id              INTEGER PRIMARY KEY AUTOINCREMENT,
                        due_date        TEXT NOT NULL,
                        completed_at    TEXT,
                        restore_run_id  INTEGER,
                        notes           TEXT
                    );
                    CREATE INDEX IF NOT EXISTS idx_drills_due
                        ON restore_drills(due_date DESC);
                """)
                self._conn.execute("UPDATE schema_version SET version = 4")
                self._conn.commit()
                logger.info("DB migrated to schema v4 (restore_drills)")
                current = 4

            if current < 5:
                # v5: record the mirror copy on the secondary SSD so prune and
                # verify can reach it
                try:
                    self._conn.execute(
                        "ALTER TABLE files ADD COLUMN secondary_path TEXT"
                    )
                except Exception:
                    pass  # column may already exist
                self._conn.execute("UPDATE schema_version SET version = 5")
                self._conn.commit()
                logger.info("DB migrated to schema v5 (secondary_path)")
                current = 5

            if current < 6:
                # v6: record each backup verification so the weekly check knows
                # when it last ran and the health report can show it
                self._conn.executescript("""
                    CREATE TABLE IF NOT EXISTS verify_runs (
                        id            INTEGER PRIMARY KEY AUTOINCREMENT,
                        ran_at        TEXT NOT NULL,
                        source_label  TEXT NOT NULL DEFAULT 'all',
                        verified      INTEGER NOT NULL DEFAULT 0,
                        failed        INTEGER NOT NULL DEFAULT 0,
                        missing       INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_verify_ran
                        ON verify_runs(ran_at DESC);
                """)
                self._conn.execute("UPDATE schema_version SET version = 6")
                self._conn.commit()
                logger.info("DB migrated to schema v6 (verify_runs)")
                current = 6

            if current < 7:
                # v7: keep alerts in the database so they survive a restart
                self._conn.executescript("""
                    CREATE TABLE IF NOT EXISTS alerts (
                        id          INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at  TEXT NOT NULL,
                        level       TEXT NOT NULL,
                        title       TEXT NOT NULL,
                        body        TEXT NOT NULL,
                        run_id      INTEGER,
                        dismissed   INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_alerts_created
                        ON alerts(created_at DESC);
                """)
                self._conn.execute("UPDATE schema_version SET version = 7")
                self._conn.commit()
                logger.info("DB migrated to schema v7 (alerts)")

            if current < 8:
                # v8: content-defined chunk store and per-file chunk recipes
                try:
                    self._conn.execute(
                        "ALTER TABLE files ADD COLUMN storage_format TEXT NOT NULL DEFAULT 'file'"
                    )
                except Exception:
                    pass  # column may already exist
                self._conn.executescript("""
                    CREATE TABLE IF NOT EXISTS chunks (
                        hash            TEXT NOT NULL,
                        key_fingerprint TEXT NOT NULL,
                        original_size   INTEGER NOT NULL,
                        stored_size     INTEGER NOT NULL,
                        compression     INTEGER NOT NULL DEFAULT 0,
                        created_at      TEXT NOT NULL,
                        PRIMARY KEY (hash, key_fingerprint)
                    );
                    CREATE TABLE IF NOT EXISTS file_chunks (
                        file_id         INTEGER NOT NULL REFERENCES files(id),
                        chunk_index     INTEGER NOT NULL,
                        chunk_hash      TEXT NOT NULL,
                        key_fingerprint TEXT NOT NULL,
                        chunk_size      INTEGER NOT NULL,
                        PRIMARY KEY (file_id, chunk_index)
                    );
                    CREATE INDEX IF NOT EXISTS idx_file_chunks_lookup
                        ON file_chunks(chunk_hash, key_fingerprint);
                    CREATE INDEX IF NOT EXISTS idx_files_format
                        ON files(storage_format);
                """)
                self._conn.execute("UPDATE schema_version SET version = 8")
                self._conn.commit()
                logger.info("DB migrated to schema v8 (chunk store)")
                current = 8

            if current < 9:
                # v9: canary files and ransomware pause state
                self._conn.executescript("""
                    CREATE TABLE IF NOT EXISTS canaries (
                        source_label    TEXT PRIMARY KEY,
                        path            TEXT NOT NULL,
                        expected_hash   TEXT NOT NULL,
                        created_at      TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS security_state (
                        key     TEXT PRIMARY KEY,
                        value   TEXT NOT NULL
                    );
                """)
                self._conn.execute("UPDATE schema_version SET version = 9")
                self._conn.commit()
                logger.info("DB migrated to schema v9 (canaries, security_state)")
                current = 9

            if current < 10:
                # v10: full disk images and their chunk references
                self._conn.executescript("""
                    CREATE TABLE IF NOT EXISTS images (
                        id                INTEGER PRIMARY KEY AUTOINCREMENT,
                        created_at        TEXT NOT NULL,
                        finished_at       TEXT,
                        status            TEXT NOT NULL DEFAULT 'running',
                        source_disk       INTEGER,
                        disk_model        TEXT,
                        disk_serial       TEXT,
                        disk_size         INTEGER NOT NULL DEFAULT 0,
                        sector_size       INTEGER NOT NULL DEFAULT 512,
                        partition_style   TEXT,
                        partitions_json   TEXT,
                        recipe_path       TEXT,
                        chunks_count      INTEGER NOT NULL DEFAULT 0,
                        data_bytes        INTEGER NOT NULL DEFAULT 0,
                        stored_bytes      INTEGER NOT NULL DEFAULT 0,
                        duration_seconds  INTEGER,
                        error             TEXT,
                        verified_at       TEXT
                    );
                    CREATE TABLE IF NOT EXISTS image_chunks (
                        image_id        INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
                        seq             INTEGER NOT NULL,
                        chunk_hash      TEXT NOT NULL,
                        key_fingerprint TEXT NOT NULL,
                        chunk_size      INTEGER NOT NULL,
                        PRIMARY KEY (image_id, seq)
                    );
                    CREATE INDEX IF NOT EXISTS idx_image_chunks_lookup
                        ON image_chunks(chunk_hash, key_fingerprint);
                """)
                self._conn.execute("UPDATE schema_version SET version = 10")
                self._conn.commit()
                logger.info("DB migrated to schema v10 (images)")
                current = 10

            if current < 11:
                # v11: ransomware guard baseline file sets per source
                self._conn.executescript("""
                    CREATE TABLE IF NOT EXISTS source_baselines (
                        source_label TEXT PRIMARY KEY,
                        paths_json   TEXT NOT NULL,
                        updated_at   TEXT NOT NULL
                    );
                """)
                self._conn.execute("UPDATE schema_version SET version = 11")
                self._conn.commit()
                logger.info("DB migrated to schema v11 (source baselines)")
                current = 11

            if current < 12:
                # v12: record automatic restore drill results and details
                for ddl in (
                    "ALTER TABLE restore_drills ADD COLUMN kind TEXT NOT NULL DEFAULT 'manual'",
                    "ALTER TABLE restore_drills ADD COLUMN status TEXT NOT NULL DEFAULT 'success'",
                    "ALTER TABLE restore_drills ADD COLUMN files_checked INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE restore_drills ADD COLUMN files_failed INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE restore_drills ADD COLUMN files_skipped INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE restore_drills ADD COLUMN duration_seconds INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE restore_drills ADD COLUMN details TEXT",
                ):
                    try:
                        self._conn.execute(ddl)
                    except Exception:
                        pass  # column may already exist
                self._conn.execute("UPDATE schema_version SET version = 12")
                self._conn.commit()
                logger.info("DB migrated to schema v12 (restore drill results)")

    # ── WAL maintenance ────────────────────────────────────────────────────────

    def checkpoint(self) -> None:
        """Run a WAL checkpoint to prevent unbounded WAL file growth."""
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(PASSIVE)")

    # ── Run lifecycle ─────────────────────────────────────────────────────────

    def create_run(self, full_backup: bool = False) -> Optional[int]:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO runs (started_at, status, full_backup) VALUES (?, 'running', ?)",
                (datetime.now(timezone.utc).isoformat(), int(full_backup)),
            )
            self._conn.commit()
            run_id = cur.lastrowid
            logger.info(f"Run #{run_id} created")
            return run_id

    def finalize_run(self, run_id: int, run_state: dict) -> None:
        started_at  = run_state.get("started_at", "")
        finished_at = run_state.get("finished_at", datetime.now(timezone.utc).isoformat())
        status      = run_state.get("status", "unknown")
        try:
            dur = int((
                datetime.fromisoformat(finished_at) -
                datetime.fromisoformat(started_at)
            ).total_seconds())
        except Exception:
            dur = 0

        folder_summary = run_state.get("libraries") or run_state.get("folders", {})

        with self._lock:
            self._conn.execute(
                """UPDATE runs SET
                    started_at        = COALESCE(NULLIF(?, ''), started_at),
                    finished_at       = ?,
                    status            = ?,
                    files_transferred = ?,
                    files_skipped     = ?,
                    files_failed      = ?,
                    bytes_transferred = ?,
                    duration_seconds  = ?,
                    folder_summary    = ?,
                    errors            = ?
                WHERE id = ?""",
                (
                    started_at, finished_at, status,
                    run_state.get("files_transferred", 0),
                    run_state.get("files_skipped",     0),
                    run_state.get("files_failed",      0),
                    run_state.get("bytes_transferred", 0),
                    dur,
                    json.dumps(folder_summary),
                    json.dumps(run_state.get("errors", [])),
                    run_id,
                ),
            )
            self._conn.commit()
        logger.info(f"Run #{run_id} finalized — {status}")
        self.checkpoint()

    def recover_interrupted_runs(self) -> list[int]:
        """Mark runs left as running by a previous process as interrupted."""
        now = datetime.now(timezone.utc)
        recovered: list[int] = []
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, started_at, errors FROM runs WHERE status = 'running'"
            ).fetchall()
            for row in rows:
                run_id = int(row["id"])
                errors: list[dict[str, Any]] = []
                try:
                    parsed = json.loads(row["errors"] or "[]")
                    if isinstance(parsed, list):
                        errors = parsed
                except (TypeError, ValueError):
                    pass
                errors.append({
                    "library": "",
                    "error": "Backup was interrupted when GhostBackup closed",
                })
                try:
                    duration = max(
                        0,
                        int((now - datetime.fromisoformat(row["started_at"])).total_seconds()),
                    )
                except (TypeError, ValueError):
                    duration = 0
                self._conn.execute(
                    "UPDATE runs SET status = 'interrupted', finished_at = ?, "
                    "duration_seconds = ?, errors = ? WHERE id = ?",
                    (now.isoformat(), duration, json.dumps(errors), run_id),
                )
                recovered.append(run_id)
            if recovered:
                self._conn.commit()
        return recovered

    def mark_run_pruned(self, run_date_start: str, run_date_end: str) -> None:
        """
        Mark runs within an explicit date range as pruned.
        Args:
            run_date_start: ISO date string, inclusive (e.g. "2026-03-16")
            run_date_end:   ISO date string, exclusive (e.g. "2026-03-17")
        """
        start = run_date_start if "T" in run_date_start else f"{run_date_start}T00:00:00"
        end = run_date_end if "T" in run_date_end else f"{run_date_end}T00:00:00"
        with self._lock:
            self._conn.execute(
                "UPDATE runs SET pruned = 1 WHERE started_at >= ? AND started_at < ?",
                (start, end),
            )
            self._conn.commit()

    # ── File records ──────────────────────────────────────────────────────────

    _COMMIT_EVERY: int = 100

    def record_file(
        self,
        run_id: int,
        file_meta: dict,
        backup_path: str,
        key_fingerprint: Optional[str] = None,
    ) -> Optional[int]:
        with self._lock:
            storage_format = file_meta.get("storage_format") or "file"
            cur = self._conn.execute(
                """INSERT INTO files
                    (run_id, source_label, name, original_path, backup_path,
                     secondary_path, size, xxhash, last_modified, transferred_at,
                     key_fingerprint, storage_format)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    file_meta.get("source_label", file_meta.get("library", "")),
                    file_meta.get("name", ""),
                    file_meta.get("original_path", file_meta.get("path", "")),
                    backup_path,
                    file_meta.get("secondary_path"),
                    file_meta.get("size", 0),
                    file_meta.get("xxhash", ""),
                    file_meta.get("mtime"),
                    datetime.now(timezone.utc).isoformat(),
                    key_fingerprint,
                    storage_format,
                ),
            )
            file_id = cur.lastrowid
            chunks = file_meta.get("chunks") or []
            if file_id is not None and isinstance(chunks, list) and chunks:
                self._conn.executemany(
                    """INSERT INTO file_chunks
                        (file_id, chunk_index, chunk_hash, key_fingerprint, chunk_size)
                       VALUES (?,?,?,?,?)""",
                    [
                        (
                            file_id,
                            index,
                            str(chunk.get("hash", "")),
                            str(chunk.get("key_fingerprint", "plain")),
                            int(chunk.get("size", 0)),
                        )
                        for index, chunk in enumerate(chunks)
                    ],
                )
            self._record_file_count += 1
            if self._record_file_count % self._COMMIT_EVERY == 0:
                self._conn.commit()
            return int(file_id) if file_id is not None else None

    # ── Chunk store bookkeeping ───────────────────────────────────────────────

    def add_chunk(
        self,
        hash_hex: str,
        key_fingerprint: str,
        original_size: int,
        stored_size: int,
        compression: int,
    ) -> None:
        """Record a stored chunk. Commits happen with record_file/flush."""
        with self._lock:
            self._conn.execute(
                """INSERT INTO chunks
                    (hash, key_fingerprint, original_size, stored_size, compression, created_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(hash, key_fingerprint) DO UPDATE SET
                     original_size = excluded.original_size,
                     stored_size   = excluded.stored_size,
                     compression   = excluded.compression,
                     created_at    = excluded.created_at""",
                (
                    hash_hex, key_fingerprint, original_size, stored_size,
                    compression, datetime.now(timezone.utc).isoformat(),
                ),
            )

    def get_chunk(self, hash_hex: str, key_fingerprint: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM chunks WHERE hash = ? AND key_fingerprint = ?",
                (hash_hex, key_fingerprint),
            ).fetchone()
        return dict(row) if row else None

    def remove_file_chunks_by_backup_path(self, backup_path: str) -> int:
        """Drop chunk references for a pruned chunked file. Returns rows removed."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM files WHERE backup_path = ? AND storage_format = 'chunked'",
                (backup_path,),
            ).fetchall()
            removed = 0
            for row in rows:
                cur = self._conn.execute(
                    "DELETE FROM file_chunks WHERE file_id = ?", (row["id"],)
                )
                removed += cur.rowcount
            self._conn.commit()
            return removed

    def get_unreferenced_chunks(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT c.hash, c.key_fingerprint, c.original_size, c.stored_size,
                          c.compression
                   FROM chunks c
                   WHERE NOT EXISTS (
                       SELECT 1 FROM file_chunks fc
                       WHERE fc.chunk_hash = c.hash
                         AND fc.key_fingerprint = c.key_fingerprint
                   )
                   AND NOT EXISTS (
                       SELECT 1 FROM image_chunks ic
                       WHERE ic.chunk_hash = c.hash
                         AND ic.key_fingerprint = c.key_fingerprint
                   )"""
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Full disk images ──────────────────────────────────────────────────────

    def create_image(
        self,
        source_disk: int,
        disk_model: str,
        disk_serial: str,
        disk_size: int,
        sector_size: int,
        partition_style: str,
        partitions: list[dict],
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO images
                    (created_at, status, source_disk, disk_model, disk_serial,
                     disk_size, sector_size, partition_style, partitions_json)
                   VALUES (?, 'running', ?, ?, ?, ?, ?, ?, ?)""",
                (
                    datetime.now(timezone.utc).isoformat(),
                    int(source_disk),
                    str(disk_model),
                    str(disk_serial),
                    int(disk_size),
                    int(sector_size),
                    str(partition_style),
                    json.dumps(partitions),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def add_image_chunks(self, image_id: int, chunks: list[dict]) -> None:
        if not chunks:
            return
        rows = [
            (
                int(image_id),
                index,
                str(chunk["hash"]),
                str(chunk["key_fingerprint"]),
                int(chunk["size"]),
            )
            for index, chunk in enumerate(chunks)
        ]
        with self._lock:
            self._conn.executemany(
                """INSERT OR REPLACE INTO image_chunks
                    (image_id, seq, chunk_hash, key_fingerprint, chunk_size)
                   VALUES (?, ?, ?, ?, ?)""",
                rows,
            )
            self._conn.commit()

    def finalize_image(
        self,
        image_id: int,
        *,
        status: str,
        recipe_path: str = "",
        chunks_count: int = 0,
        data_bytes: int = 0,
        stored_bytes: int = 0,
        duration_seconds: int = 0,
        error: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE images SET
                    finished_at = ?, status = ?, recipe_path = ?, chunks_count = ?,
                    data_bytes = ?, stored_bytes = ?, duration_seconds = ?, error = ?
                   WHERE id = ?""",
                (
                    datetime.now(timezone.utc).isoformat(),
                    status,
                    recipe_path,
                    int(chunks_count),
                    int(data_bytes),
                    int(stored_bytes),
                    int(duration_seconds),
                    error,
                    int(image_id),
                ),
            )
            self._conn.commit()

    def set_image_verified(self, image_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE images SET verified_at = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), int(image_id)),
            )
            self._conn.commit()

    @staticmethod
    def _format_image_row(row: dict) -> dict:
        row["partitions"] = []
        raw = row.get("partitions_json")
        if isinstance(raw, str) and raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    row["partitions"] = parsed
            except (TypeError, json.JSONDecodeError):
                pass
        row["size_human"] = _fmt_bytes(int(row.get("disk_size") or 0))
        row["data_human"] = _fmt_bytes(int(row.get("data_bytes") or 0))
        return row

    def get_image(self, image_id: int) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM images WHERE id = ?", (int(image_id),)
            ).fetchone()
        return self._format_image_row(dict(row)) if row else None

    def list_images(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM images ORDER BY created_at DESC, id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [self._format_image_row(dict(r)) for r in rows]

    def get_successful_images_for_cloud(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM images WHERE status = 'success' ORDER BY id"
            ).fetchall()
        return [self._format_image_row(dict(r)) for r in rows]

    def get_image_chunks(self, image_id: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, chunk_hash, key_fingerprint, chunk_size AS size "
                "FROM image_chunks WHERE image_id = ? ORDER BY seq",
                (int(image_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_chunks(self, keys: list[tuple[str, str]]) -> int:
        if not keys:
            return 0
        with self._lock:
            self._conn.executemany(
                "DELETE FROM chunks WHERE hash = ? AND key_fingerprint = ?", keys
            )
            self._conn.commit()
            return len(keys)

    # ── File hash cache (incremental detection) ───────────────────────────────

    def get_file_hash(self, source_path: str) -> Optional[dict]:
        """Return cached {xxhash, mtime, size} for a source path, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT xxhash, mtime, size FROM file_hashes WHERE source_path = ?",
                (source_path,),
            ).fetchone()
        return dict(row) if row else None

    def save_file_hash(self, source_path: str, xxhash: str,
                       mtime: float, size: int) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO file_hashes (source_path, xxhash, mtime, size, backed_up_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(source_path) DO UPDATE SET
                     xxhash       = excluded.xxhash,
                     mtime        = excluded.mtime,
                     size         = excluded.size,
                     backed_up_at = excluded.backed_up_at""",
                (source_path, xxhash, mtime, size, datetime.now(timezone.utc).isoformat()),
            )
            self._conn.commit()

    def clear_file_hashes(self, source_path_prefix: Optional[str] = None) -> int:
        """
        Clear hash cache entries.
        Pass a source folder path prefix to clear only one source, or None to clear all.
        Example: clear_file_hashes("C:\\\\Projects\\\\Accounts")
        """
        with self._lock:
            if source_path_prefix:
                cur = self._conn.execute(
                    "DELETE FROM file_hashes WHERE source_path LIKE ? ESCAPE '\\'",
                    (f"{_escape_like(source_path_prefix)}%",),
                )
            else:
                cur = self._conn.execute("DELETE FROM file_hashes")
            self._conn.commit()
            return cur.rowcount

    # ── Pruning helpers ───────────────────────────────────────────────────────

    def get_backup_files_for_prune(
        self, source_label: str, older_than_date: str
    ) -> list[dict]:
        """Old copies that are safe to delete: a newer copy exists for the same
        source file, and no other row still points at this stored path."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT f.id AS file_id, f.original_path, f.backup_path,
                          f.secondary_path, f.size, f.storage_format, r.started_at
                   FROM files f
                   JOIN runs r ON r.id = f.run_id
                   WHERE f.source_label = ?
                     AND r.started_at < ?
                     AND EXISTS (
                         SELECT 1 FROM files nf
                         WHERE nf.source_label = f.source_label
                           AND nf.original_path = f.original_path
                           AND nf.id > f.id
                     )
                     AND NOT EXISTS (
                         SELECT 1 FROM files sf
                         WHERE sf.id != f.id AND sf.backup_path = f.backup_path
                     )
                   ORDER BY r.started_at ASC""",
                (source_label, older_than_date),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_versioned_files(
        self,
        search: Optional[str] = None,
        library: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict]:
        """Return the latest version of each backed-up file, with its version count."""
        conditions = ["r.status IN ('success', 'partial')"]
        params: list = []
        if library:
            conditions.append("f.source_label = ?")
            params.append(library)
        if search:
            needle = f"%{_escape_like(search)}%"
            conditions.append(
                "(f.name LIKE ? ESCAPE '\\' OR f.original_path LIKE ? ESCAPE '\\')"
            )
            params.extend([needle, needle])
        params.extend([int(limit), int(offset)])
        where = " AND ".join(conditions)
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT f.id AS file_id, f.run_id, f.source_label, f.name,
                           f.original_path, f.size, f.xxhash, f.last_modified,
                           f.transferred_at, f.key_fingerprint, f.storage_format,
                           r.started_at AS backed_up_at, r.status AS run_status,
                           (SELECT COUNT(*) FROM files f2
                            JOIN runs r2 ON r2.id = f2.run_id
                            WHERE f2.source_label = f.source_label
                              AND f2.original_path = f.original_path
                              AND r2.status IN ('success', 'partial')) AS version_count
                    FROM files f
                    JOIN runs r ON r.id = f.run_id
                    WHERE {where}
                      AND f.id = (
                          SELECT MAX(f3.id) FROM files f3
                          JOIN runs r3 ON r3.id = f3.run_id
                          WHERE f3.source_label = f.source_label
                            AND f3.original_path = f.original_path
                            AND r3.status IN ('success', 'partial')
                      )
                    ORDER BY r.started_at DESC, f.id DESC
                    LIMIT ? OFFSET ?""",
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_file_versions(self, source_label: str, original_path: str) -> list[dict]:
        """Return every saved version of one file, newest first."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT f.id AS file_id, f.run_id, f.source_label, f.name,
                          f.original_path, f.size, f.xxhash, f.last_modified,
                          f.transferred_at, f.key_fingerprint, f.storage_format,
                          r.started_at AS backed_up_at, r.status AS run_status
                   FROM files f
                   JOIN runs r ON r.id = f.run_id
                   WHERE f.source_label = ? AND f.original_path = ?
                     AND r.status IN ('success', 'partial')
                   ORDER BY r.started_at DESC, f.id DESC""",
                (source_label, original_path),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_latest_backed_up_files_for_source(self, source_label: str) -> list[dict]:
        """
        Return the most recent backed-up file record per source file for a
        given source label. Used by verify_backups to check the current copy
        of each file without accessing the connection directly.
        """
        with self._lock:
            rows = self._conn.execute(
                """SELECT DISTINCT f.backup_path, f.secondary_path, f.xxhash, f.name,
                                  f.storage_format
                   FROM files f
                   JOIN runs r ON r.id = f.run_id
                   WHERE f.source_label = ? AND r.status IN ('success', 'partial')
                     AND NOT EXISTS (
                         SELECT 1 FROM files nf
                         JOIN runs nr ON nr.id = nf.run_id
                         WHERE nf.source_label = f.source_label
                           AND nf.original_path = f.original_path
                           AND nr.status IN ('success', 'partial')
                           AND nf.id > f.id
                     )
                   ORDER BY f.transferred_at DESC""",
                (source_label,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Config audit trail ────────────────────────────────────────────────────

    def log_config_change(self, field: str, old_value, new_value) -> None:
        """Record a configuration change in the immutable audit trail."""
        try:
            machine = socket.gethostname()
        except Exception:
            machine = "unknown"
        with self._lock:
            self._conn.execute(
                """INSERT INTO config_audit (changed_at, field, old_value, new_value, machine)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    datetime.now(timezone.utc).isoformat(),
                    field,
                    json.dumps(old_value) if old_value is not None else None,
                    json.dumps(new_value),
                    machine,
                ),
            )
            self._conn.commit()

    def get_config_audit(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM config_audit ORDER BY changed_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Restore drill tracking ───────────────────────────────────────────────

    def record_drill(self, restore_run_id: Optional[int] = None, notes: str = "") -> Optional[int]:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO restore_drills (due_date, completed_at, restore_run_id, notes, kind, status) "
                "VALUES (?, ?, ?, ?, 'restore', 'success')",
                (now, now, restore_run_id, notes),
            )
            self._conn.commit()
            return cur.lastrowid

    def record_drill_result(
        self,
        *,
        kind: str,
        status: str,
        files_checked: int = 0,
        files_failed: int = 0,
        files_skipped: int = 0,
        duration_seconds: int = 0,
        details: Optional[dict] = None,
        restore_run_id: Optional[int] = None,
        notes: str = "",
    ) -> Optional[int]:
        """Record an automatic or manual drill result.

        A failed drill keeps completed_at NULL so it does not reset the
        compliance reminder that counts from the last successful drill.
        """
        now = datetime.now(timezone.utc).isoformat()
        completed_at = now if status == "success" else None
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO restore_drills "
                "(due_date, completed_at, restore_run_id, notes, kind, status, "
                " files_checked, files_failed, files_skipped, duration_seconds, details) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    now, completed_at, restore_run_id, notes, kind, status,
                    files_checked, files_failed, files_skipped, duration_seconds,
                    json.dumps(details or {}),
                ),
            )
            self._conn.commit()
            return cur.lastrowid

    def get_last_drill_completion(self) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT completed_at FROM restore_drills WHERE completed_at IS NOT NULL "
                "ORDER BY completed_at DESC, id DESC LIMIT 1"
            ).fetchone()
        return row["completed_at"] if row else None

    def get_last_drill_result(self) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM restore_drills ORDER BY due_date DESC, id DESC LIMIT 1"
            ).fetchone()
        return self._drill_row(row) if row else None

    def get_drill_history(self, limit: int = 12) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM restore_drills ORDER BY due_date DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._drill_row(r) for r in rows]

    @staticmethod
    def _drill_row(row: Any) -> dict:
        item = dict(row)
        try:
            item["details"] = json.loads(item.get("details") or "{}")
        except (TypeError, ValueError):
            item["details"] = {}
        return item

    # ── Logging ───────────────────────────────────────────────────────────────

    def log(self, run_id: int, level: str, message: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO logs (run_id, logged_at, level, message) VALUES (?,?,?,?)",
                (run_id, datetime.now(timezone.utc).isoformat(), level.upper(), message),
            )
            self._conn.commit()

    def get_logs(self, run_id: int, level: Optional[str] = None,
                 limit: int = 500) -> list[dict]:
        with self._lock:
            if level:
                rows = self._conn.execute(
                    "SELECT * FROM logs WHERE run_id = ? AND level = ? "
                    "ORDER BY logged_at DESC, id DESC LIMIT ?",
                    (run_id, level.upper(), limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM logs WHERE run_id = ? "
                    "ORDER BY logged_at DESC, id DESC LIMIT ?",
                    (run_id, limit),
                ).fetchall()
        return [dict(r) for r in rows]

    # ── Run queries ───────────────────────────────────────────────────────────

    def get_runs(self, limit: int = 30, offset: int = 0) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT id, started_at, finished_at, status, full_backup,
                          files_transferred, files_failed, files_skipped, bytes_transferred,
                          duration_seconds, pruned
                   FROM runs
                   ORDER BY started_at DESC, id DESC
                   LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
        return [self._format_run(dict(r)) for r in rows]

    def get_run(self, run_id: int) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
        if not row:
            return None
        run = dict(row)
        summary_raw = run.get("folder_summary") or run.get("library_summary") or "{}"
        run["folder_summary"]  = json.loads(summary_raw)
        run["library_summary"] = run["folder_summary"]
        run["errors"]          = json.loads(run.get("errors") or "[]")
        return self._format_run(run)

    def get_files(self, run_id: int, library: Optional[str] = None,
                  subfolder: Optional[str] = None) -> list[dict]:
        with self._lock:
            if library:
                rows = self._conn.execute(
                    "SELECT * FROM files WHERE run_id = ? AND source_label = ?",
                    (run_id, library),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM files WHERE run_id = ?", (run_id,)
                ).fetchall()
        result = [dict(r) for r in rows]
        if subfolder:
            result = [
                r for r in result
                if path_has_subfolder(r.get("original_path", ""), subfolder)
            ]
        return result

    def get_snapshot_files(self, run_id: int, library: Optional[str] = None,
                           subfolder: Optional[str] = None) -> list[dict]:
        """Return the latest version of every file backed up up to run_id.

        Uses only file copies from runs with status success or partial.
        Rows from failed, cancelled, or interrupted runs are never used.
        """
        where = []
        params: list = [run_id]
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
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        result = [dict(r) for r in rows]
        if subfolder:
            result = [
                r for r in result
                if path_has_subfolder(r.get("original_path", ""), subfolder)
            ]
        return result

    def get_snapshot_library_summary(self, run_id: int) -> dict[str, dict]:
        """Return per-library file counts and sizes for the snapshot at run_id."""
        with self._lock:
            rows = self._conn.execute(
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

    def get_all_file_rows_for_cloud(self) -> list[dict]:
        """Return file rows with run status for cloud sync planning."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT f.*, r.status AS run_status FROM files f "
                "JOIN runs r ON r.id = f.run_id ORDER BY f.id"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_file_chunks(self, file_id: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT chunk_hash, key_fingerprint, chunk_size FROM file_chunks "
                "WHERE file_id = ? ORDER BY chunk_index", (file_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def snapshot_to(self, destination: Path) -> None:
        """Write a consistent copy of the manifest database to another path."""
        self.backup_to(destination)

    def get_latest_successful_run(self) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE status = 'success' "
                "ORDER BY started_at DESC, id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def get_first_run(self) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs ORDER BY started_at ASC, id ASC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def record_verify(self, verified: int, failed: int, missing: int,
                      source_label: str = "all") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO verify_runs (ran_at, source_label, verified, failed, missing) "
                "VALUES (?, ?, ?, ?, ?)",
                (datetime.now(timezone.utc).isoformat(), source_label,
                 verified, failed, missing),
            )
            self._conn.commit()

    def get_last_verify(self) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM verify_runs ORDER BY ran_at DESC, id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    # ── Security state and canary files ──────────────────────────────────────

    def get_canary(self, source_label: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT source_label, path, expected_hash, created_at "
                "FROM canaries WHERE source_label = ?",
                (source_label,),
            ).fetchone()
        return dict(row) if row else None

    def save_canary(self, source_label: str, path: str, expected_hash: str) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO canaries (source_label, path, expected_hash, created_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(source_label) DO UPDATE SET
                     path = excluded.path,
                     expected_hash = excluded.expected_hash,
                     created_at = excluded.created_at""",
                (
                    source_label,
                    path,
                    expected_hash,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            self._conn.commit()

    def get_security_state(self, key: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM security_state WHERE key = ?", (key,)
            ).fetchone()
        if not row:
            return None
        try:
            value = json.loads(row["value"])
        except (TypeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def set_security_state(self, key: str, value: dict) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO security_state (key, value) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                (key, json.dumps(value)),
            )
            self._conn.commit()

    def delete_security_state(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM security_state WHERE key = ?", (key,))
            self._conn.commit()

    def set_source_baseline(self, source_label: str, paths: list[str]) -> None:
        """Save the current file set for one source as its guard baseline."""
        label = str(source_label).strip()
        if not label:
            return
        clean = sorted({str(p) for p in paths if str(p).strip()})
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                """INSERT INTO source_baselines (source_label, paths_json, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(source_label) DO UPDATE SET
                     paths_json = excluded.paths_json,
                     updated_at = excluded.updated_at""",
                (label, json.dumps(clean), now),
            )
            self._conn.commit()

    def get_source_baseline(self, source_label: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT paths_json, updated_at FROM source_baselines WHERE source_label = ?",
                (source_label,),
            ).fetchone()
        if not row:
            return None
        try:
            raw = json.loads(row["paths_json"])
        except (TypeError, json.JSONDecodeError):
            raw = []
        if not isinstance(raw, list):
            raw = []
        paths = [str(p) for p in raw if str(p).strip()]
        return {
            "source_label": source_label,
            "paths": paths,
            "updated_at": row["updated_at"],
        }

    def get_source_baseline_stats(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT source_label, paths_json, updated_at FROM source_baselines "
                "ORDER BY source_label"
            ).fetchall()
        stats = []
        for row in rows:
            try:
                raw = json.loads(row["paths_json"])
            except (TypeError, json.JSONDecodeError):
                raw = []
            stats.append({
                "source_label": row["source_label"],
                "files": len(raw) if isinstance(raw, list) else 0,
                "updated_at": row["updated_at"],
            })
        return stats

    def get_guard_baseline_paths(self, source_label: str) -> list[str]:
        """Return the saved baseline for a source, or fall back to accepted history."""
        stored = self.get_source_baseline(source_label)
        if stored is not None:
            return [str(p) for p in stored["paths"]]
        with self._lock:
            rows = self._conn.execute(
                """SELECT DISTINCT f.original_path FROM files f
                   JOIN runs r ON r.id = f.run_id
                   WHERE f.source_label = ?
                     AND r.status IN ('success', 'partial')""",
                (source_label,),
            ).fetchall()
        return [str(r["original_path"]) for r in rows if r["original_path"]]

    # ── Alerts ────────────────────────────────────────────────────────────────

    def add_alert(self, level: str, title: str, body: str,
                  run_id: Optional[int] = None) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO alerts (created_at, level, title, body, run_id) "
                "VALUES (?, ?, ?, ?, ?)",
                (datetime.now(timezone.utc).isoformat(), level, title, body, run_id),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def get_alerts(self, include_dismissed: bool = False, limit: int = 200) -> list[dict]:
        sql = "SELECT * FROM alerts"
        if not include_dismissed:
            sql += " WHERE dismissed = 0"
        sql += " ORDER BY id DESC LIMIT ?"
        with self._lock:
            rows = self._conn.execute(sql, (limit,)).fetchall()
        return [
            {
                "id":        r["id"],
                "level":     r["level"],
                "title":     r["title"],
                "body":      r["body"],
                "run_id":    r["run_id"],
                "ts":        r["created_at"],
                "dismissed": bool(r["dismissed"]),
            }
            for r in rows
        ]

    def dismiss_alert(self, alert_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE alerts SET dismissed = 1 WHERE id = ?", (alert_id,)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def dismiss_all_alerts(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE alerts SET dismissed = 1 WHERE dismissed = 0"
            )
            self._conn.commit()
            return cur.rowcount

    def unread_alert_count(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM alerts WHERE dismissed = 0"
            ).fetchone()
        return int(row[0])

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _format_run(run: dict) -> dict:
        run["bytes_human"]    = _fmt_bytes(run.get("bytes_transferred", 0))
        run["duration_human"] = _fmt_duration(run.get("duration_seconds", 0))
        return run

    def flush(self) -> None:
        """Commit any batched writes (record_file, log) to disk."""
        with self._lock:
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.commit()
            self._conn.close()
        logger.info("ManifestDB closed")


# ── Utilities ─────────────────────────────────────────────────────────────────

def _escape_like(value: str) -> str:
    """Escape LIKE special characters in a user-supplied string."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
