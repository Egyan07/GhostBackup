"""
tests/test_secondary_ssd.py — The mirror copy on the second SSD

The mirror used to be written and then forgotten: its path never reached the
manifest, so prune never deleted it and verify never checked it. These tests
pin the three places that have to know about it.
"""

from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from manifest import ManifestDB
from syncer import LocalSyncer, _hash_file


# ── Helpers ──────────────────────────────────────────────────────────────────

def _cfg(ssd: Path, secondary: Path):
    cfg = MagicMock()
    cfg.ssd_path                  = str(ssd)
    cfg.secondary_ssd_path        = str(secondary)
    cfg.encryption_key            = None
    cfg.hkdf_salt                 = b"ghostbackup-stream-v1"
    cfg.encryption_config_enabled = False
    cfg.encryption_enabled        = False
    cfg.chunk_size_bytes          = 65536
    cfg.verify_checksums          = True
    cfg.exclude_patterns          = []
    cfg.max_file_size_bytes       = 5 * 1024 ** 3
    cfg.immutable_days            = 7
    cfg.get_enabled_sources.return_value = [{"label": "Accounts"}]
    return cfg


def _meta(src: Path) -> dict:
    stat = src.stat()
    return {
        "source_label":  "Accounts",
        "name":          src.name,
        "original_path": str(src),
        "rel_path":      src.name,
        "size":          stat.st_size,
        "mtime":         stat.st_mtime,
        "xxhash":        _hash_file(src, 65536),
    }


@pytest.fixture
def db(tmp_path):
    database = ManifestDB(tmp_path / "test.db")
    yield database
    database.close()


# ── copy_file records the mirror ─────────────────────────────────────────────

def test_copy_file_records_secondary_path(tmp_path):
    src = tmp_path / "src" / "invoice.xlsx"
    src.parent.mkdir()
    src.write_bytes(b"invoice")

    cfg = _cfg(tmp_path / "primary", tmp_path / "mirror")
    manifest = MagicMock()
    syncer = LocalSyncer(config=cfg, manifest=manifest)

    meta = _meta(src)
    primary = syncer.copy_file(meta, run_id=1)

    expected = Path(cfg.secondary_ssd_path) / "Accounts" / "run_1" / "invoice.xlsx"
    assert (Path(cfg.secondary_ssd_path) / "Accounts" / "run_1" / "invoice.xlsx").exists()
    assert meta.get("secondary_path") == str(expected)
    assert Path(primary) == Path(cfg.ssd_path) / "Accounts" / "run_1" / "invoice.xlsx"
    assert Path(primary).exists()


def test_copy_file_omits_secondary_path_when_mirror_is_off(tmp_path):
    src = tmp_path / "src" / "invoice.xlsx"
    src.parent.mkdir()
    src.write_bytes(b"invoice")

    cfg = _cfg(tmp_path / "primary", tmp_path / "mirror")
    cfg.secondary_ssd_path = ""
    syncer = LocalSyncer(config=cfg, manifest=MagicMock())

    meta = _meta(src)
    syncer.copy_file(meta, run_id=1)

    assert "secondary_path" not in meta


def test_copy_file_leaves_secondary_path_out_when_mirror_fails(tmp_path):
    src = tmp_path / "src" / "invoice.xlsx"
    src.parent.mkdir()
    src.write_bytes(b"invoice")

    cfg = _cfg(tmp_path / "primary", tmp_path / "mirror")
    syncer = LocalSyncer(config=cfg, manifest=MagicMock())

    real_copy = syncer.copy_file

    def failing_mirror(file_meta, run_id, **kwargs):
        if kwargs.get("_skip_secondary"):
            raise RuntimeError("mirror drive gone")
        return real_copy(file_meta, run_id, **kwargs)

    syncer.copy_file = failing_mirror  # type: ignore[method-assign]

    meta = _meta(src)
    syncer.copy_file(meta, run_id=1)

    assert "secondary_path" not in meta, "A failed mirror must not be recorded"


# ── manifest stores it ───────────────────────────────────────────────────────

def test_record_file_stores_secondary_path(db):
    meta = {
        "source_label":   "Accounts",
        "name":           "invoice.xlsx",
        "original_path":  r"C:\Clients\invoice.xlsx",
        "xxhash":         "abc123",
        "size":           10,
        "mtime":          1700000000.0,
        "secondary_path": r"E:\GhostBackup\Accounts\invoice.xlsx",
    }
    run_id = db.create_run()
    assert run_id is not None
    db.record_file(run_id, meta, r"D:\GhostBackup\Accounts\run_1\invoice.xlsx")

    files = db.get_files(run_id)
    assert files[0]["secondary_path"] == meta["secondary_path"]

    # A newer copy makes the first copy a prune candidate.
    run_2 = db.create_run()
    db.record_file(run_2, meta, r"D:\GhostBackup\Accounts\run_2\invoice.xlsx")

    prune_rows = db.get_backup_files_for_prune("Accounts", "2999-01-01T00:00:00+00:00")
    assert prune_rows[0]["secondary_path"] == meta["secondary_path"]


def test_schema_version_is_at_least_five(db):
    row = db._conn.execute("SELECT version FROM schema_version").fetchone()
    assert row[0] >= 5


# ── prune reaches the mirror ─────────────────────────────────────────────────

def test_prune_deletes_the_mirror_copy(tmp_path, db):
    primary = tmp_path / "primary.xlsx"
    mirror = tmp_path / "mirror.xlsx"
    primary.write_bytes(b"data")
    mirror.write_bytes(b"data")

    old_ts = (datetime.now(timezone.utc) - timedelta(days=3000)).isoformat()
    manifest = MagicMock()
    manifest.get_backup_files_for_prune.return_value = [{
        "backup_path":    str(primary),
        "secondary_path": str(mirror),
        "started_at":     old_ts,
    }]

    syncer = LocalSyncer(config=_cfg(tmp_path / "p", tmp_path / "m"), manifest=manifest)
    result = syncer.prune_old_backups(daily_days=365, weekly_days=2555, guard_days=7)

    assert result["removed"] == 1
    assert not primary.exists()
    assert not mirror.exists(), "The mirror must be pruned with the primary"


def test_prune_keeps_the_mirror_of_a_weekly_snapshot(tmp_path):
    primary = tmp_path / "primary.xlsx"
    mirror = tmp_path / "mirror.xlsx"
    primary.write_bytes(b"data")
    mirror.write_bytes(b"data")

    old_ts = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    manifest = MagicMock()
    manifest.get_backup_files_for_prune.return_value = [{
        "backup_path":    str(primary),
        "secondary_path": str(mirror),
        "started_at":     old_ts,
    }]

    syncer = LocalSyncer(config=_cfg(tmp_path / "p", tmp_path / "m"), manifest=manifest)
    result = syncer.prune_old_backups(daily_days=365, weekly_days=2555, guard_days=7)

    assert result["weekly_kept"] == 1
    assert primary.exists()
    assert mirror.exists()


# ── verify checks the mirror ─────────────────────────────────────────────────

def test_verify_reports_a_missing_mirror(tmp_path):
    primary = tmp_path / "primary.xlsx"
    primary.write_bytes(b"data")
    digest = _hash_file(primary, 65536)

    manifest = MagicMock()
    manifest.get_latest_backed_up_files_for_source.return_value = [{
        "backup_path":    str(primary),
        "secondary_path": str(tmp_path / "gone.xlsx"),
        "xxhash":         digest,
        "name":           "primary.xlsx",
    }]

    syncer = LocalSyncer(config=_cfg(tmp_path / "p", tmp_path / "m"), manifest=manifest)
    result = syncer.verify_backups()

    assert result["verified"] == 1
    assert result["missing"] == 1
    assert any("missing" in e["error"].lower() for e in result["errors"])


def test_verify_catches_a_corrupt_mirror(tmp_path):
    primary = tmp_path / "primary.xlsx"
    mirror = tmp_path / "mirror.xlsx"
    primary.write_bytes(b"data")
    mirror.write_bytes(b"DATA")  # same size, different bytes
    digest = _hash_file(primary, 65536)

    manifest = MagicMock()
    manifest.get_latest_backed_up_files_for_source.return_value = [{
        "backup_path":    str(primary),
        "secondary_path": str(mirror),
        "xxhash":         digest,
        "name":           "primary.xlsx",
    }]

    syncer = LocalSyncer(config=_cfg(tmp_path / "p", tmp_path / "m"), manifest=manifest)
    result = syncer.verify_backups()

    assert result["verified"] == 1
    assert result["failed"] == 1
    assert "mismatch" in result["errors"][0]["error"].lower()


def test_verify_files_checks_the_mirror_too(tmp_path):
    primary = tmp_path / "primary.xlsx"
    primary.write_bytes(b"data")
    digest = _hash_file(primary, 65536)

    syncer = LocalSyncer(config=_cfg(tmp_path / "p", tmp_path / "m"), manifest=MagicMock())
    result = syncer.verify_files([{
        "backup_path":    str(primary),
        "secondary_path": str(tmp_path / "gone.xlsx"),
        "xxhash":         digest,
        "name":           "primary.xlsx",
    }], count_files=True)

    assert result["verified"] == 1
    assert result["missing"] == 1
    assert result["files_verified"] == 0
    assert result["files_missing"] == 1


def test_verify_files_reports_file_counts_separate_from_copies(tmp_path):
    primary = tmp_path / "primary.xlsx"
    primary.write_bytes(b"data")
    mirror = tmp_path / "mirror.xlsx"
    mirror.write_bytes(b"data")
    digest = _hash_file(primary, 65536)

    syncer = LocalSyncer(config=_cfg(tmp_path / "p", tmp_path / "m"), manifest=MagicMock())
    result = syncer.verify_files([{
        "backup_path":    str(primary),
        "secondary_path": str(mirror),
        "xxhash":         digest,
        "name":           "primary.xlsx",
    }], count_files=True)

    assert result["verified"] == 2
    assert result["files_verified"] == 1
    assert result["files_failed"] == 0
    assert result["files_missing"] == 0
