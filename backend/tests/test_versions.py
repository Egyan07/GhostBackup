"""Tests for per-file version history and retention tiers."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

from manifest import ManifestDB
from syncer import LocalSyncer


def _finalize(db: ManifestDB, run_id: int, started: str, status: str = "success") -> None:
    db.finalize_run(run_id, {
        "started_at": started,
        "finished_at": started,
        "status": status,
        "files_transferred": 1,
        "files_skipped": 0,
        "files_failed": 0,
        "bytes_transferred": 10,
        "errors": [],
    })


def _record(
    db: ManifestDB,
    run_id: int,
    name: str,
    original_path: str,
    backup_path: str,
    size: int,
    xxhash: str,
    library: str = "Clients",
) -> int:
    file_id = db.record_file(
        run_id,
        {
            "source_label": library,
            "name": name,
            "original_path": original_path,
            "size": size,
            "mtime": 1700000000.0,
            "xxhash": xxhash,
            "storage_format": "chunked",
        },
        backup_path,
        key_fingerprint="fp",
    )
    assert file_id is not None
    return file_id


def test_versioned_files_lists_latest_with_count_and_history(tmp_path):
    db = ManifestDB(tmp_path / "versions.db")
    try:
        run1 = db.create_run()
        _record(db, run1, "invoice.xlsx", "/data/Clients/invoice.xlsx",
                "/ssd/run_1/invoice.xlsx", 10, "hash1")
        _finalize(db, run1, "2026-01-01T08:00:00+00:00")

        run2 = db.create_run()
        _record(db, run2, "invoice.xlsx", "/data/Clients/invoice.xlsx",
                "/ssd/run_2/invoice.xlsx", 20, "hash2")
        _record(db, run2, "notes.txt", "/data/Clients/notes.txt",
                "/ssd/run_2/notes.txt", 5, "hash3")
        _finalize(db, run2, "2026-01-02T08:00:00+00:00")

        failed = db.create_run()
        _record(db, failed, "invoice.xlsx", "/data/Clients/invoice.xlsx",
                "/ssd/run_3/invoice.xlsx", 30, "hash4")
        _finalize(db, failed, "2026-01-03T08:00:00+00:00", status="failed")

        latest = db.get_versioned_files()
        assert len(latest) == 2
        by_name = {row["name"]: row for row in latest}
        assert by_name["invoice.xlsx"]["version_count"] == 2
        assert by_name["invoice.xlsx"]["size"] == 20
        assert by_name["invoice.xlsx"]["run_id"] == run2
        assert by_name["notes.txt"]["version_count"] == 1

        assert len(db.get_versioned_files(search="invoice")) == 1
        assert len(db.get_versioned_files(library="Other")) == 0
        assert len(db.get_versioned_files(limit=1)) == 1

        history = db.get_file_versions("Clients", "/data/Clients/invoice.xlsx")
        assert [row["run_id"] for row in history] == [run2, run1]
        assert [row["size"] for row in history] == [20, 10]
    finally:
        db.close()


def test_versioned_files_escapes_like_wildcards(tmp_path):
    db = ManifestDB(tmp_path / "versions.db")
    try:
        run = db.create_run()
        _record(db, run, "report_100%.txt", "/data/Clients/report_100%.txt",
                "/ssd/run_1/report.txt", 10, "h1")
        _record(db, run, "other.txt", "/data/Clients/other.txt",
                "/ssd/run_1/other.txt", 10, "h2")
        _finalize(db, run, "2026-01-01T08:00:00+00:00")

        results = db.get_versioned_files(search="%")
        assert [row["name"] for row in results] == ["report_100%.txt"]
    finally:
        db.close()


def _prune_cfg():
    cfg = MagicMock()
    cfg.get_enabled_sources.return_value = [{"label": "Accounts"}]
    cfg.secondary_ssd_path = ""
    cfg.encryption_key = None
    cfg.encryption_enabled = False
    cfg.encryption_config_enabled = False
    cfg.immutable_days = 7
    cfg.retention_all_versions_days = 30
    return cfg


def test_prune_keeps_all_versions_daily_versions_and_weekly_snapshots(tmp_path):
    now = datetime.now(timezone.utc)
    rows = []
    files = {}

    def add(name: str, original: str, when: datetime) -> Path:
        path = tmp_path / name
        path.write_bytes(name.encode())
        files[name] = path
        rows.append({
            "file_id": len(rows) + 1,
            "original_path": original,
            "backup_path": str(path),
            "started_at": when.isoformat(),
        })
        return path

    # Within the 30-day all-versions window: never removed even if returned.
    recent = add("recent.xlsx", "/data/a.xlsx", now - timedelta(days=10))

    # Daily tier: two versions on the same day keep only the newest, a version
    # on another day is also kept.
    day = (now - timedelta(days=40)).replace(hour=8, minute=0, second=0, microsecond=0)
    older_same_day = add("day-old.xlsx", "/data/b.xlsx", day)
    newest_same_day = add("day-new.xlsx", "/data/b.xlsx", day + timedelta(hours=2))
    other_day = add("day-other.xlsx", "/data/b.xlsx", day - timedelta(days=2))

    # Weekly tier past the 365-day daily window: newest in the ISO week stays.
    monday = now - timedelta(days=400)
    monday -= timedelta(days=monday.weekday())
    monday = monday.replace(hour=2, minute=0, second=0, microsecond=0)
    older_in_week = add("week-old.xlsx", "/data/c.xlsx", monday)
    newer_in_week = add("week-new.xlsx", "/data/c.xlsx", monday + timedelta(days=2))

    # Past the 7-year weekly window: both versions are removed.
    ancient1 = add("ancient1.xlsx", "/data/d.xlsx", now - timedelta(days=3000))
    ancient2 = add("ancient2.xlsx", "/data/d.xlsx", now - timedelta(days=2900))

    manifest = MagicMock()
    manifest.get_backup_files_for_prune.return_value = rows
    syncer = LocalSyncer(config=_prune_cfg(), manifest=manifest)

    result = syncer.prune_old_backups(
        daily_days=365, weekly_days=2555, guard_days=7, all_versions_days=30,
    )

    assert result["removed"] == 4
    assert result["daily_kept"] == 2
    assert result["weekly_kept"] == 1
    assert recent.exists()
    assert not older_same_day.exists()
    assert newest_same_day.exists()
    assert other_day.exists()
    assert not older_in_week.exists()
    assert newer_in_week.exists()
    assert not ancient1.exists() and not ancient2.exists()
