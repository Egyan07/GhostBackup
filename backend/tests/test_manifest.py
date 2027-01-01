"""
tests/test_manifest.py — Unit tests for ManifestDB

Run with:  pytest backend/tests/test_manifest.py -v
"""

import pytest

from manifest import ManifestDB
from utils import fmt_bytes as _fmt_bytes, fmt_duration as _fmt_duration


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def db(tmp_path):
    """Fresh in-memory-backed ManifestDB for each test."""
    return ManifestDB(db_path=tmp_path / "test.db")


# ── Run lifecycle ─────────────────────────────────────────────────────────────

def test_create_run_returns_id(db):
    run_id = db.create_run(full_backup=False)
    assert run_id == 1


def test_create_multiple_runs_increments_id(db):
    id1 = db.create_run()
    id2 = db.create_run()
    assert id2 == id1 + 1


def test_finalize_run_updates_status(db):
    run_id = db.create_run()
    db.finalize_run(run_id, {
        "started_at":        "2026-01-01T08:00:00",
        "finished_at":       "2026-01-01T08:05:00",
        "status":            "success",
        "files_transferred": 10,
        "files_skipped":     2,
        "files_failed":      0,
        "bytes_transferred": 1024 * 1024,
        "errors":            [],
    })
    run = db.get_run(run_id)
    assert run["status"] == "success"
    assert run["files_transferred"] == 10
    assert run["duration_seconds"] == 300


def test_finalize_run_failed_status(db):
    run_id = db.create_run()
    db.finalize_run(run_id, {
        "started_at": "2026-01-01T08:00:00",
        "finished_at": "2026-01-01T08:01:00",
        "status": "failed",
        "files_transferred": 0,
        "files_skipped": 0,
        "files_failed": 5,
        "bytes_transferred": 0,
        "errors": [{"file": "x.xlsx", "error": "locked"}],
    })
    run = db.get_run(run_id)
    assert run["status"] == "failed"
    assert run["files_failed"] == 5


def test_recover_interrupted_runs_marks_running_runs(tmp_path):
    db = ManifestDB(db_path=tmp_path / "recover.db")
    run_id = db.create_run()
    done_id = db.create_run()
    db.finalize_run(done_id, {
        "started_at": "2026-01-01T08:00:00+00:00",
        "finished_at": "2026-01-01T08:01:00+00:00",
        "status": "success",
    })
    assert db.recover_interrupted_runs() == [run_id]
    run = db.get_run(run_id)
    assert run["status"] == "interrupted"
    assert run["finished_at"]
    assert any("interrupted" in e["error"].lower() for e in run["errors"])
    assert db.get_run(done_id)["status"] == "success"
    assert db.recover_interrupted_runs() == []


def test_get_run_not_found_returns_none(db):
    assert db.get_run(9999) is None


def test_get_runs_returns_list(db):
    db.create_run()
    db.create_run()
    runs = db.get_runs(limit=10)
    assert len(runs) == 2


def test_get_latest_successful_run(db):
    r1 = db.create_run()
    db.finalize_run(r1, {
        "started_at": "2026-01-01T08:00:00", "finished_at": "2026-01-01T08:01:00",
        "status": "success", "files_transferred": 5, "files_skipped": 0,
        "files_failed": 0, "bytes_transferred": 512, "errors": [],
    })
    result = db.get_latest_successful_run()
    assert result is not None
    assert result["id"] == r1


# ── File records ──────────────────────────────────────────────────────────────

def test_record_and_retrieve_file(db):
    run_id = db.create_run()
    db.record_file(run_id, {
        "source_label":  "Accounts",
        "name":          "invoice.xlsx",
        "original_path": "/data/invoice.xlsx",
        "size":          2048,
        "mtime":         1_700_000_000.0,
        "xxhash":        "abc123",
    }, "/backup/Accounts/invoice.xlsx")

    files = db.get_files(run_id)
    assert len(files) == 1
    assert files[0]["name"] == "invoice.xlsx"
    assert files[0]["source_label"] == "Accounts"


def test_record_file_stores_key_fingerprint(db):
    run_id = db.create_run()
    db.record_file(run_id, {
        "source_label":  "Accounts",
        "name":          "contract.pdf",
        "original_path": "/data/contract.pdf",
        "size":          512,
        "mtime":         1_700_000_000.0,
        "xxhash":        "def456",
    }, "/backup/Accounts/contract.pdf", key_fingerprint="abcd1234efgh5678")

    row = db._conn.execute(
        "SELECT key_fingerprint FROM files WHERE name = 'contract.pdf'"
    ).fetchone()
    assert row is not None
    assert row[0] == "abcd1234efgh5678"


def test_get_files_filtered_by_library(db):
    run_id = db.create_run()
    db.record_file(run_id, {
        "source_label": "Accounts", "name": "a.xlsx",
        "original_path": "/data/a.xlsx", "size": 100,
        "mtime": 0.0, "xxhash": "h1",
    }, "/backup/Accounts/a.xlsx")
    db.record_file(run_id, {
        "source_label": "HR", "name": "b.xlsx",
        "original_path": "/data/b.xlsx", "size": 100,
        "mtime": 0.0, "xxhash": "h2",
    }, "/backup/HR/b.xlsx")

    accounts_files = db.get_files(run_id, library="Accounts")
    assert len(accounts_files) == 1
    assert accounts_files[0]["name"] == "a.xlsx"


def test_get_latest_backed_up_files_for_source(db):
    run_id = db.create_run()
    db.record_file(run_id, {
        "source_label": "Accounts", "name": "report.xlsx",
        "original_path": "/data/report.xlsx", "size": 200,
        "mtime": 0.0, "xxhash": "hashxyz",
    }, "/backup/Accounts/report.xlsx")
    db.finalize_run(run_id, {
        "started_at": "2026-01-01T08:00:00", "finished_at": "2026-01-01T08:01:00",
        "status": "success", "files_transferred": 1, "files_skipped": 0,
        "files_failed": 0, "bytes_transferred": 200, "errors": [],
    })

    rows = db.get_latest_backed_up_files_for_source("Accounts")
    assert len(rows) == 1
    assert rows[0]["name"] == "report.xlsx"
    assert rows[0]["xxhash"] == "hashxyz"


def test_get_latest_backed_up_files_returns_only_the_newest_version(db):
    run_1 = db.create_run()
    db.record_file(run_1, {
        "source_label": "Accounts", "name": "report.xlsx",
        "original_path": "/data/report.xlsx", "size": 200,
        "mtime": 0.0, "xxhash": "oldhash",
    }, "/backup/Accounts/run_1/report.xlsx")
    db.finalize_run(run_1, {
        "started_at": "2026-01-01T08:00:00", "finished_at": "2026-01-01T08:01:00",
        "status": "success", "files_transferred": 1, "files_skipped": 0,
        "files_failed": 0, "bytes_transferred": 200, "errors": [],
    })

    run_2 = db.create_run()
    db.record_file(run_2, {
        "source_label": "Accounts", "name": "report.xlsx",
        "original_path": "/data/report.xlsx", "size": 210,
        "mtime": 0.0, "xxhash": "newhash",
    }, "/backup/Accounts/run_2/report.xlsx")
    db.finalize_run(run_2, {
        "started_at": "2026-01-02T08:00:00", "finished_at": "2026-01-02T08:01:00",
        "status": "success", "files_transferred": 1, "files_skipped": 0,
        "files_failed": 0, "bytes_transferred": 210, "errors": [],
    })

    rows = db.get_latest_backed_up_files_for_source("Accounts")
    assert len(rows) == 1
    assert rows[0]["xxhash"] == "newhash"
    assert rows[0]["backup_path"] == "/backup/Accounts/run_2/report.xlsx"


def _finish_snapshot_run(db, run_id, status):
    db.finalize_run(run_id, {
        "started_at": "2026-01-01T08:00:00", "finished_at": "2026-01-01T08:01:00",
        "status": status, "files_transferred": 1, "files_skipped": 0,
        "files_failed": 0, "bytes_transferred": 100, "errors": [],
    })


def test_get_snapshot_files_includes_unchanged_files_from_earlier_runs(db):
    run_1 = db.create_run(full_backup=True)
    db.record_file(run_1, {
        "source_label": "Accounts", "name": "invoice.xlsx",
        "original_path": "/data/Accounts/invoice.xlsx", "size": 100,
        "xxhash": "invoice-old",
    }, "/backup/1/invoice.xlsx")
    db.record_file(run_1, {
        "source_label": "Accounts", "name": "report.xlsx",
        "original_path": "/data/Accounts/report.xlsx", "size": 200,
        "xxhash": "report",
    }, "/backup/1/report.xlsx")
    db.record_file(run_1, {
        "source_label": "Photos", "name": "photo.jpg",
        "original_path": "/data/Photos/photo.jpg", "size": 300,
        "xxhash": "photo",
    }, "/backup/1/photo.jpg")
    _finish_snapshot_run(db, run_1, "success")

    run_2 = db.create_run(full_backup=False)
    db.record_file(run_2, {
        "source_label": "Accounts", "name": "invoice.xlsx",
        "original_path": "/data/Accounts/invoice.xlsx", "size": 120,
        "xxhash": "invoice-new",
    }, "/backup/2/invoice.xlsx")
    _finish_snapshot_run(db, run_2, "success")

    rows = db.get_snapshot_files(run_2)
    by_name = {row["name"]: row for row in rows}
    assert set(by_name) == {"invoice.xlsx", "report.xlsx", "photo.jpg"}
    assert by_name["invoice.xlsx"]["xxhash"] == "invoice-new"
    assert by_name["invoice.xlsx"]["backup_path"] == "/backup/2/invoice.xlsx"
    assert by_name["report.xlsx"]["backup_path"] == "/backup/1/report.xlsx"
    assert [row["name"] for row in db.get_files(run_2)] == ["invoice.xlsx"]

    summary = db.get_snapshot_library_summary(run_2)
    assert summary["Accounts"]["files_transferred"] == 2
    assert summary["Photos"]["files_transferred"] == 1

    old_rows = db.get_snapshot_files(run_1, library="Accounts")
    assert {row["name"] for row in old_rows} == {"invoice.xlsx", "report.xlsx"}
    assert next(
        row for row in old_rows if row["name"] == "invoice.xlsx"
    )["xxhash"] == "invoice-old"
    assert {
        row["name"] for row in db.get_snapshot_files(run_2, subfolder="Accounts")
    } == {"invoice.xlsx", "report.xlsx"}


def test_subfolder_filters_on_path_segments_not_substrings(db):
    run = db.create_run(full_backup=True)
    for name, path in {
        "ok": "/data/Docs/ok.txt",
        "prefix": "/data/MyDocs/prefix.txt",
        "suffix": "/data/Docs2/suffix.txt",
    }.items():
        db.record_file(run, {
            "source_label": "Docs", "name": path.rsplit("/", 1)[-1],
            "original_path": path, "size": 1, "xxhash": name,
        }, f"/backup/{name}")
    _finish_snapshot_run(db, run, "success")
    snap = {r["original_path"] for r in db.get_snapshot_files(run, subfolder="Docs")}
    assert snap == {"/data/Docs/ok.txt"}
    run_files = {
        r["original_path"]
        for r in db.get_files(run, library="Docs", subfolder="Docs")
    }
    assert run_files == {"/data/Docs/ok.txt"}


def test_get_snapshot_files_excludes_failed_cancelled_and_interrupted_runs(db):
    run_1 = db.create_run(full_backup=True)
    db.record_file(run_1, {
        "source_label": "Accounts", "name": "a.txt",
        "original_path": "/data/Accounts/a.txt", "size": 10, "xxhash": "old",
    }, "/backup/1/a.txt")
    _finish_snapshot_run(db, run_1, "success")

    run_2 = db.create_run(full_backup=False)
    db.record_file(run_2, {
        "source_label": "Accounts", "name": "a.txt",
        "original_path": "/data/Accounts/a.txt", "size": 10, "xxhash": "bad",
    }, "/backup/2/a.txt")
    _finish_snapshot_run(db, run_2, "failed")

    run_3 = db.create_run(full_backup=False)
    db.record_file(run_3, {
        "source_label": "Accounts", "name": "b.txt",
        "original_path": "/data/Accounts/b.txt", "size": 10, "xxhash": "b",
    }, "/backup/3/b.txt")
    _finish_snapshot_run(db, run_3, "cancelled")

    run_4 = db.create_run(full_backup=False)
    db.record_file(run_4, {
        "source_label": "Accounts", "name": "c.txt",
        "original_path": "/data/Accounts/c.txt", "size": 10, "xxhash": "c",
    }, "/backup/4/c.txt")
    _finish_snapshot_run(db, run_4, "interrupted")

    run_5 = db.create_run(full_backup=False)
    db.record_file(run_5, {
        "source_label": "Accounts", "name": "d.txt",
        "original_path": "/data/Accounts/d.txt", "size": 10, "xxhash": "partial",
    }, "/backup/5/d.txt")
    _finish_snapshot_run(db, run_5, "partial")

    rows = db.get_snapshot_files(run_5)
    assert {(row["name"], row["xxhash"]) for row in rows} == {
        ("a.txt", "old"),
        ("d.txt", "partial"),
    }
    assert db.get_snapshot_library_summary(run_5)["Accounts"]["files_transferred"] == 2


def test_version_history_excludes_cancelled_and_interrupted_runs(db):
    run_1 = db.create_run(full_backup=True)
    db.record_file(run_1, {
        "source_label": "Accounts", "name": "a.txt",
        "original_path": "/data/Accounts/a.txt", "size": 10, "xxhash": "old",
    }, "/backup/1/a.txt")
    db.record_file(run_1, {
        "source_label": "Accounts", "name": "b.txt",
        "original_path": "/data/Accounts/b.txt", "size": 10, "xxhash": "base",
    }, "/backup/1/b.txt")
    _finish_snapshot_run(db, run_1, "success")

    run_2 = db.create_run(full_backup=False)
    db.record_file(run_2, {
        "source_label": "Accounts", "name": "a.txt",
        "original_path": "/data/Accounts/a.txt", "size": 10, "xxhash": "bad",
    }, "/backup/2/a.txt")
    db.record_file(run_2, {
        "source_label": "Accounts", "name": "c.txt",
        "original_path": "/data/Accounts/c.txt", "size": 10, "xxhash": "cancelled",
    }, "/backup/2/c.txt")
    _finish_snapshot_run(db, run_2, "cancelled")

    run_3 = db.create_run(full_backup=False)
    db.record_file(run_3, {
        "source_label": "Accounts", "name": "b.txt",
        "original_path": "/data/Accounts/b.txt", "size": 10, "xxhash": "interrupted",
    }, "/backup/3/b.txt")
    db.record_file(run_3, {
        "source_label": "Accounts", "name": "d.txt",
        "original_path": "/data/Accounts/d.txt", "size": 10, "xxhash": "interrupted",
    }, "/backup/3/d.txt")
    _finish_snapshot_run(db, run_3, "interrupted")

    run_4 = db.create_run(full_backup=False)
    db.record_file(run_4, {
        "source_label": "Accounts", "name": "a.txt",
        "original_path": "/data/Accounts/a.txt", "size": 10, "xxhash": "partial",
    }, "/backup/4/a.txt")
    _finish_snapshot_run(db, run_4, "partial")

    by_name = {row["name"]: row for row in db.get_versioned_files()}
    assert set(by_name) == {"a.txt", "b.txt"}
    assert by_name["a.txt"]["xxhash"] == "partial"
    assert by_name["a.txt"]["version_count"] == 2
    assert by_name["b.txt"]["xxhash"] == "base"
    assert by_name["b.txt"]["version_count"] == 1

    history = db.get_file_versions("Accounts", "/data/Accounts/a.txt")
    assert [(row["run_id"], row["xxhash"]) for row in history] == [
        (run_4, "partial"),
        (run_1, "old"),
    ]
    assert db.get_file_versions("Accounts", "/data/Accounts/c.txt") == []

    latest = {row["name"]: row for row in db.get_latest_backed_up_files_for_source("Accounts")}
    assert set(latest) == {"a.txt", "b.txt"}
    assert latest["a.txt"]["xxhash"] == "partial"
    assert latest["b.txt"]["xxhash"] == "base"


def test_source_baseline_round_trip_and_stats(db):
    assert db.get_guard_baseline_paths("Docs") == []
    db.set_source_baseline("Docs", ["/data/b.txt", "/data/a.txt", "/data/a.txt"])
    baseline = db.get_source_baseline("Docs")
    assert baseline["paths"] == ["/data/a.txt", "/data/b.txt"]
    assert baseline["updated_at"]
    assert db.get_guard_baseline_paths("Docs") == ["/data/a.txt", "/data/b.txt"]
    stats = db.get_source_baseline_stats()
    assert stats == [{
        "source_label": "Docs", "files": 2, "updated_at": baseline["updated_at"],
    }]
    db.set_source_baseline("Docs", [])
    assert db.get_guard_baseline_paths("Docs") == []


def test_guard_baseline_falls_back_to_accepted_history(db):
    run_1 = db.create_run(full_backup=True)
    db.record_file(run_1, {
        "source_label": "Docs", "name": "a.txt",
        "original_path": "/data/Docs/a.txt", "size": 10, "xxhash": "a",
    }, "/backup/1/a.txt")
    _finish_snapshot_run(db, run_1, "success")

    run_2 = db.create_run(full_backup=False)
    db.record_file(run_2, {
        "source_label": "Docs", "name": "bad.txt",
        "original_path": "/data/Docs/bad.txt", "size": 10, "xxhash": "bad",
    }, "/backup/2/bad.txt")
    _finish_snapshot_run(db, run_2, "failed")

    run_3 = db.create_run(full_backup=False)
    db.record_file(run_3, {
        "source_label": "Docs", "name": "b.txt",
        "original_path": "/data/Docs/b.txt", "size": 10, "xxhash": "b",
    }, "/backup/3/b.txt")
    _finish_snapshot_run(db, run_3, "partial")

    assert set(db.get_guard_baseline_paths("Docs")) == {
        "/data/Docs/a.txt", "/data/Docs/b.txt",
    }


# ── Hash cache ────────────────────────────────────────────────────────────────

def test_get_file_hash_missing_returns_none(db):
    assert db.get_file_hash("/data/nonexistent.xlsx") is None


def test_save_and_retrieve_file_hash(db):
    db.save_file_hash("/data/file.xlsx", "hash1", 1_700_000_000.0, 1024)
    cached = db.get_file_hash("/data/file.xlsx")
    assert cached is not None
    assert cached["xxhash"] == "hash1"
    assert cached["size"] == 1024


def test_save_file_hash_overwrites_on_conflict(db):
    db.save_file_hash("/data/file.xlsx", "old_hash", 0.0, 100)
    db.save_file_hash("/data/file.xlsx", "new_hash", 1.0, 200)
    cached = db.get_file_hash("/data/file.xlsx")
    assert cached["xxhash"] == "new_hash"


def test_clear_file_hashes_by_prefix(db):
    db.save_file_hash("/data/accounts/file1.xlsx", "h1", 0.0, 100)
    db.save_file_hash("/data/accounts/file2.xlsx", "h2", 0.0, 100)
    db.save_file_hash("/data/other/file3.xlsx",    "h3", 0.0, 100)

    removed = db.clear_file_hashes("/data/accounts")
    assert removed == 2
    assert db.get_file_hash("/data/other/file3.xlsx") is not None
    assert db.get_file_hash("/data/accounts/file1.xlsx") is None


def test_clear_all_file_hashes(db):
    db.save_file_hash("/data/a.xlsx", "h1", 0.0, 10)
    db.save_file_hash("/data/b.xlsx", "h2", 0.0, 10)
    removed = db.clear_file_hashes()
    assert removed == 2


# ── Pruning ───────────────────────────────────────────────────────────────────

def _record_run(db, started_at, backup_path, original_path="/data/old.xlsx", name="old.xlsx"):
    run_id = db.create_run()
    db.record_file(run_id, {
        "source_label": "Accounts", "name": name,
        "original_path": original_path, "size": 50,
        "mtime": 0.0, "xxhash": "hh",
    }, backup_path)
    db.finalize_run(run_id, {
        "started_at": started_at, "finished_at": started_at,
        "status": "success", "files_transferred": 1, "files_skipped": 0,
        "files_failed": 0, "bytes_transferred": 50, "errors": [],
    })
    return run_id


def test_get_backup_files_for_prune_excludes_recent(db):
    _record_run(db, "2020-01-01T08:00:00", "/backup/Accounts/run_1/old.xlsx")
    _record_run(db, "2020-02-01T08:00:00", "/backup/Accounts/run_2/old.xlsx")

    # Cutoff in the future — the old copy is superseded, so include it
    rows = db.get_backup_files_for_prune("Accounts", "2030-01-01T00:00:00")
    assert len(rows) == 1
    assert rows[0]["backup_path"] == "/backup/Accounts/run_1/old.xlsx"

    # Cutoff before the runs — should not include anything
    rows = db.get_backup_files_for_prune("Accounts", "2019-01-01T00:00:00")
    assert len(rows) == 0


def test_prune_query_keeps_the_latest_copy_of_each_file(db):
    _record_run(db, "2020-01-01T08:00:00", "/backup/Accounts/run_1/only.xlsx",
                original_path="/data/only.xlsx", name="only.xlsx")
    rows = db.get_backup_files_for_prune("Accounts", "2030-01-01T00:00:00")
    assert rows == [], "The only copy of a file must never be offered for pruning"


def test_prune_query_skips_a_path_still_shared_with_a_newer_run(db):
    _record_run(db, "2020-01-01T08:00:00", "/backup/Accounts/old.xlsx")
    _record_run(db, "2020-02-01T08:00:00", "/backup/Accounts/old.xlsx")
    rows = db.get_backup_files_for_prune("Accounts", "2030-01-01T00:00:00")
    assert rows == [], "A shared path belongs to the newer run too"


def test_mark_run_pruned(db):
    run_id = db.create_run()
    db.finalize_run(run_id, {
        "started_at": "2026-03-01T08:00:00", "finished_at": "2026-03-01T08:01:00",
        "status": "success", "files_transferred": 0, "files_skipped": 0,
        "files_failed": 0, "bytes_transferred": 0, "errors": [],
    })
    db.mark_run_pruned("2026-03-01", "2026-03-02")
    run = db.get_run(run_id)
    assert run["pruned"] == 1


# ── Config audit ──────────────────────────────────────────────────────────────

def test_log_and_retrieve_config_change(db):
    db.log_config_change("ssd_path", "/old/path", "/new/path")
    audit = db.get_config_audit()
    assert len(audit) == 1
    assert audit[0]["field"] == "ssd_path"


def test_config_audit_ordered_most_recent_first(db):
    db.log_config_change("field_a", None, "value_1")
    db.log_config_change("field_b", None, "value_2")
    audit = db.get_config_audit()
    assert audit[0]["field"] == "field_b"


# ── Logging ───────────────────────────────────────────────────────────────────

def test_log_and_retrieve_all_levels(db):
    run_id = db.create_run()
    db.log(run_id, "INFO",    "Scan started")
    db.log(run_id, "WARNING", "File skipped")
    db.log(run_id, "ERROR",   "File failed")

    all_logs = db.get_logs(run_id)
    assert len(all_logs) == 3


def test_get_logs_filtered_by_level(db):
    run_id = db.create_run()
    db.log(run_id, "INFO",  "ok")
    db.log(run_id, "ERROR", "bad")

    error_logs = db.get_logs(run_id, level="ERROR")
    assert len(error_logs) == 1
    assert error_logs[0]["level"] == "ERROR"


# ── Utilities ─────────────────────────────────────────────────────────────────

# ── Flush ────────────────────────────────────────────────────────────────────

def test_flush_commits_pending(tmp_path):
    """Call record_file() multiple times, call flush(), verify data is persisted."""
    db_path = tmp_path / "flush_test.db"
    db = ManifestDB(db_path=db_path)

    run_id = db.create_run()

    # record_file does NOT auto-commit — data is pending
    db.record_file(run_id, {
        "source_label": "Accounts", "name": "a.xlsx",
        "original_path": "/data/a.xlsx", "size": 100,
        "mtime": 1_700_000_000.0, "xxhash": "h1",
    }, "/backup/Accounts/a.xlsx")

    db.record_file(run_id, {
        "source_label": "Accounts", "name": "b.xlsx",
        "original_path": "/data/b.xlsx", "size": 200,
        "mtime": 1_700_000_001.0, "xxhash": "h2",
    }, "/backup/Accounts/b.xlsx")

    # Flush to commit pending writes
    db.flush()
    db.close()

    # Reopen from disk and verify all records were persisted
    db2 = ManifestDB(db_path=db_path)
    files = db2.get_files(run_id)
    assert len(files) == 2
    names = {f["name"] for f in files}
    assert names == {"a.xlsx", "b.xlsx"}
    db2.close()


@pytest.mark.parametrize("b, expected_unit", [
    (0,             "B"),
    (512,           "B"),
    (2048,          "KB"),
    (2 * 1024**2,   "MB"),
    (2 * 1024**3,   "GB"),
])
def test_fmt_bytes(b, expected_unit):
    assert expected_unit in _fmt_bytes(b)


@pytest.mark.parametrize("seconds, expected", [
    (0,    "—"),
    (30,   "30s"),
    (90,   "1m 30s"),
    (3661, "1h 1m 1s"),
])
def test_fmt_duration(seconds, expected):
    assert _fmt_duration(seconds) == expected


# ── Schema migration ──────────────────────────────────────────────────────────

def test_schema_version_is_set_on_fresh_db(tmp_path):
    db = ManifestDB(tmp_path / "test.db")
    row = db._conn.execute("SELECT version FROM schema_version").fetchone()
    assert row is not None
    assert row[0] == ManifestDB._SCHEMA_VERSION


def test_schema_migration_idempotent(tmp_path):
    """Creating ManifestDB twice on the same file must not raise."""
    ManifestDB(tmp_path / "test.db")
    ManifestDB(tmp_path / "test.db")  # should not raise or duplicate version rows


def test_db_path_property(tmp_path):
    db = ManifestDB(tmp_path / "test.db")
    assert db.db_path == tmp_path / "test.db"


# ── Restore drills ───────────────────────────────────────────────────────────

class TestRestoreDrills:

    def test_record_drill(self, db):
        drill_id = db.record_drill(restore_run_id=1, notes="test drill")
        assert drill_id > 0

    def test_get_last_drill_completion_none(self, db):
        result = db.get_last_drill_completion()
        assert result is None

    def test_get_last_drill_completion_after_record(self, db):
        db.record_drill(notes="first drill")
        result = db.get_last_drill_completion()
        assert result is not None
        # Should be a valid ISO timestamp
        from datetime import datetime
        datetime.fromisoformat(result)

    def test_record_drill_result_keeps_failed_rows_out_of_completion(self, db):
        first = db.record_drill_result(
            kind="auto", status="success", files_checked=3, files_failed=0,
            details={"run_id": 5},
        )
        assert first > 0
        db.record_drill_result(
            kind="auto", status="failed", files_checked=3, files_failed=2,
            details={"errors": [{"file": "a.txt", "error": "hash mismatch"}]},
        )
        history = db.get_drill_history(limit=12)
        assert history[0]["status"] == "failed"
        assert history[0]["details"]["errors"][0]["file"] == "a.txt"
        assert history[1]["status"] == "success"
        assert db.get_last_drill_completion() == history[1]["completed_at"]
        assert db.get_last_drill_result()["status"] == "failed"

    def test_get_drill_history(self, db):
        db.record_drill(notes="drill 1")
        db.record_drill(notes="drill 2")
        db.record_drill(notes="drill 3")
        history = db.get_drill_history(limit=12)
        assert isinstance(history, list)
        assert len(history) == 3
        # Most recent first (reverse chronological)
        assert history[0]["notes"] == "drill 3"
        assert history[-1]["notes"] == "drill 1"

    def test_schema_v4_migration(self, db):
        row = db._conn.execute("SELECT version FROM schema_version").fetchone()
        assert row[0] >= 4


def test_get_first_run_is_none_when_empty(db):
    assert db.get_first_run() is None


def test_get_first_run_returns_the_oldest_run(db):
    first = db.create_run()
    db.create_run()
    assert db.get_first_run()["id"] == first


def test_record_and_read_last_verify(db):
    assert db.get_last_verify() is None
    db.record_verify(5, 1, 0)
    db.record_verify(6, 0, 0, "Accounts")
    last = db.get_last_verify()
    assert last["verified"] == 6
    assert last["source_label"] == "Accounts"
    assert last["ran_at"]


def test_alerts_persist_and_dismiss(db):
    first = db.add_alert("warn", "First", "Body one", run_id=2)
    second = db.add_alert("info", "Second", "Body two")
    assert db.unread_alert_count() == 2
    alerts = db.get_alerts()
    assert [a["id"] for a in alerts] == [second, first]
    assert alerts[0]["ts"]
    assert db.dismiss_alert(first) is True
    assert db.unread_alert_count() == 1
    assert len(db.get_alerts()) == 1
    assert len(db.get_alerts(include_dismissed=True)) == 2
    assert db.dismiss_all_alerts() == 1
    assert db.unread_alert_count() == 0


def test_backup_to_writes_consistent_snapshot(db, tmp_path):
    import sqlite3

    run_id = db.create_run()
    destination = tmp_path / "snapshots" / "manifest.db"
    db.backup_to(destination)
    assert destination.is_file()
    assert not destination.with_name(destination.name + ".ghosttmp").exists()

    snap = sqlite3.connect(str(destination))
    try:
        rows = snap.execute("SELECT id, status FROM runs").fetchall()
    finally:
        snap.close()
    assert rows == [(run_id, "running")]

    # A second snapshot replaces the old file atomically.
    db.finalize_run(run_id, {"status": "success", "finished_at": "2026-12-22T10:00:00+00:00"})
    db.backup_to(destination)
    snap = sqlite3.connect(str(destination))
    try:
        status = snap.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()[0]
    finally:
        snap.close()
    assert status == "success"
