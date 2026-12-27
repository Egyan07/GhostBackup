"""
tests/test_syncer_restore.py — Unit tests for LocalSyncer.restore_files

Run with:  pytest backend/tests/test_syncer_restore.py -v
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from syncer import LocalSyncer, _hash_file


# ── Helpers ──────────────────────────────────────────────────────────────────

def _make_config(
    ssd_path="/tmp/fake_ssd",
    encryption_key=None,
    sources=None,
):
    cfg = MagicMock()
    cfg.ssd_path              = ssd_path
    cfg.secondary_ssd_path    = ""
    cfg.encryption_key        = encryption_key
    cfg.hkdf_salt             = b"ghostbackup-stream-v1"
    cfg.encryption_config_enabled = bool(encryption_key)
    cfg.encryption_enabled    = bool(encryption_key)
    cfg.chunk_size_bytes      = 65536
    cfg.verify_checksums      = False
    cfg.exclude_patterns      = []
    cfg.max_file_size_bytes   = 5 * 1024 ** 3
    cfg.get_enabled_sources.return_value = sources or []
    return cfg


def _make_manifest():
    m = MagicMock()
    m.get_file_hash.return_value = None
    return m


def _write(dir_: Path, name: str, content: bytes = b"data") -> Path:
    p = dir_ / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return p


# ── Tests ────────────────────────────────────────────────────────────────────

class TestRestoreBasic:
    def test_restore_basic(self, tmp_path):
        """Create a backed-up file, restore it, verify content."""
        backup_dir  = tmp_path / "backup"
        restore_dir = tmp_path / "restore"

        content = b"important document content"
        backup_file = _write(backup_dir, "Accounts/report.xlsx", content)

        cfg = _make_config(sources=[{"label": "Accounts", "path": "/data"}])
        s   = LocalSyncer(config=cfg, manifest=_make_manifest())

        files = [{
            "backup_path":   str(backup_file),
            "original_path": "/data/report.xlsx",
            "source_label":  "Accounts",
            "name":          "report.xlsx",
        }]

        result = s.restore_files(files, str(restore_dir))
        assert result["restored"] == 1
        assert result["failed"] == 0

        # Verify restored content matches
        restored_file = restore_dir / "report.xlsx"
        assert restored_file.exists()
        assert restored_file.read_bytes() == content

    def test_restore_creates_dest_dirs(self, tmp_path):
        """Verify destination directory structure is created on restore."""
        backup_dir  = tmp_path / "backup"
        restore_dir = tmp_path / "restore"

        backup_file = _write(backup_dir, "file.txt", b"nested restore")

        cfg = _make_config()
        s   = LocalSyncer(config=cfg, manifest=_make_manifest())

        files = [{
            "backup_path": str(backup_file),
            "name":        "deep/sub/file.txt",
        }]

        result = s.restore_files(files, str(restore_dir))
        assert result["restored"] == 1
        assert (restore_dir / "deep" / "sub" / "file.txt").exists()

    def test_restore_missing_backup_reports_failure(self, tmp_path):
        """Restoring a file whose backup doesn't exist reports failure."""
        restore_dir = tmp_path / "restore"

        cfg = _make_config()
        s   = LocalSyncer(config=cfg, manifest=_make_manifest())

        files = [{
            "backup_path": "/nonexistent/backup/file.xlsx",
            "name":        "file.xlsx",
        }]

        result = s.restore_files(files, str(restore_dir))
        assert result["failed"] == 1
        assert result["restored"] == 0
        assert any("not found" in e["error"] for e in result["errors"])


class TestRestoreEncryption:
    def test_restore_with_decryption(self, tmp_path):
        """Backup encrypted, restore, verify decrypted content matches original."""
        pytest.importorskip("cryptography")
        from cryptography.fernet import Fernet

        source_dir  = tmp_path / "source"
        ssd_dir     = tmp_path / "ssd"
        restore_dir = tmp_path / "restore"
        source_dir.mkdir()
        ssd_dir.mkdir()

        content = b"confidential payroll data " * 50
        src_file = _write(source_dir, "payroll.xlsx", content)

        key  = Fernet.generate_key()
        meta = {
            "source_label":  "HR",
            "name":          "payroll.xlsx",
            "original_path": str(src_file),
            "rel_path":      "payroll.xlsx",
            "size":          src_file.stat().st_size,
            "mtime":         src_file.stat().st_mtime,
            "xxhash":        _hash_file(src_file),
        }

        cfg = _make_config(
            ssd_path=str(ssd_dir),
            encryption_key=key,
            sources=[{"label": "HR", "path": str(source_dir)}],
        )
        cfg.verify_checksums = True
        mani = _make_manifest()
        s    = LocalSyncer(config=cfg, manifest=mani)

        # Copy (encrypts)
        backup_path = s.copy_file(meta, run_id=1)

        # Restore (decrypts)
        files = [{
            "backup_path":   backup_path,
            "original_path": str(src_file),
            "source_label":  "HR",
            "name":          "payroll.xlsx",
        }]
        result = s.restore_files(files, str(restore_dir))
        assert result["restored"] == 1

        restored = restore_dir / "payroll.xlsx"
        assert restored.read_bytes() == content


class TestRestorePathTraversal:
    def test_restore_path_traversal_blocked(self, tmp_path):
        """Attempt restore with '..' in name, verify it's blocked."""
        backup_dir  = tmp_path / "backup"
        restore_dir = tmp_path / "restore"

        backup_file = _write(backup_dir, "legit.txt", b"data")

        cfg = _make_config()
        s   = LocalSyncer(config=cfg, manifest=_make_manifest())

        files = [{
            "backup_path": str(backup_file),
            "name":        "../../etc/passwd",
        }]

        result = s.restore_files(files, str(restore_dir))
        assert result["failed"] == 1
        assert any("traversal" in e["error"].lower() for e in result["errors"])


# ── Hash check on restore ────────────────────────────────────────────────────

def _restore_syncer():
    cfg = _make_config()
    return LocalSyncer(config=cfg, manifest=_make_manifest())


def test_restore_rejects_a_corrupt_backup(tmp_path):
    """A backup that no longer hashes right must fail, not restore."""
    backup = _write(tmp_path / "ssd", "invoice.xlsx", b"damaged bytes")
    dest = tmp_path / "restored"

    syncer = _restore_syncer()
    result = syncer.restore_files(
        [{
            "backup_path":  str(backup),
            "name":         "invoice.xlsx",
            "xxhash":       "0000000000000000",   # does not match the file
        }],
        str(dest),
    )

    assert result["restored"] == 0
    assert result["failed"] == 1
    assert "hash" in result["errors"][0]["error"].lower()
    assert not (dest / "invoice.xlsx").exists(), "A bad file must not land in the destination"
    assert not list(dest.glob("*.ghostrestore")), "The temp file must be cleaned up"


def test_restore_accepts_a_backup_that_hashes_right(tmp_path):
    content = b"the real invoice"
    backup = _write(tmp_path / "ssd", "invoice.xlsx", content)
    dest = tmp_path / "restored"

    syncer = _restore_syncer()
    result = syncer.restore_files(
        [{
            "backup_path":  str(backup),
            "name":         "invoice.xlsx",
            "xxhash":       _hash_file(backup, 65536),
        }],
        str(dest),
    )

    assert result["restored"] == 1
    assert result["failed"] == 0
    assert (dest / "invoice.xlsx").read_bytes() == content


def test_restore_without_a_recorded_hash_still_restores(tmp_path):
    """Older rows have no xxhash; restore must not block on them."""
    backup = _write(tmp_path / "ssd", "old.xlsx", b"legacy")
    dest = tmp_path / "restored"

    syncer = _restore_syncer()
    result = syncer.restore_files(
        [{"backup_path": str(backup), "name": "old.xlsx"}],
        str(dest),
    )

    assert result["restored"] == 1
    assert (dest / "old.xlsx").exists()


# ── Existing files at the destination ────────────────────────────────────────

def test_restore_leaves_an_existing_file_alone(tmp_path):
    """A file already at the destination is not replaced unless asked."""
    content = b"backup copy"
    backup = _write(tmp_path / "ssd", "invoice.xlsx", content)
    dest = tmp_path / "restored"
    dest.mkdir()
    current = dest / "invoice.xlsx"
    current.write_bytes(b"the version on disk now")

    syncer = _restore_syncer()
    result = syncer.restore_files(
        [{
            "backup_path": str(backup),
            "name":        "invoice.xlsx",
            "xxhash":      _hash_file(backup, 65536),
        }],
        str(dest),
    )

    assert result["restored"] == 0
    assert result["skipped"] == 1
    assert current.read_bytes() == b"the version on disk now", "The on-disk file must not change"


def test_restore_replaces_an_existing_file_when_asked(tmp_path):
    backup = _write(tmp_path / "ssd", "invoice.xlsx", b"backup copy")
    dest = tmp_path / "restored"
    dest.mkdir()
    current = dest / "invoice.xlsx"
    current.write_bytes(b"old")

    syncer = _restore_syncer()
    result = syncer.restore_files(
        [{
            "backup_path": str(backup),
            "name":        "invoice.xlsx",
            "xxhash":      _hash_file(backup, 65536),
        }],
        str(dest),
        overwrite=True,
    )

    assert result["restored"] == 1
    assert result["skipped"] == 0
    assert current.read_bytes() == b"backup copy"


def test_restore_keeps_folder_tree_when_source_folder_is_gone(tmp_path):
    """A removed source folder must not flatten same-named files into one path."""
    backup_a = _write(tmp_path / "ssd", "a.bin", b"A")
    backup_b = _write(tmp_path / "ssd", "b.bin", b"B")
    dest = tmp_path / "restored"

    syncer = _restore_syncer()  # no sources configured
    result = syncer.restore_files(
        [
            {"backup_path": str(backup_a), "name": "file.txt",
             "original_path": "/data/Clients/2024/file.txt", "source_label": "X"},
            {"backup_path": str(backup_b), "name": "file.txt",
             "original_path": "/data/Clients/2025/file.txt", "source_label": "X"},
        ],
        str(dest),
    )

    assert result["restored"] == 2
    assert (dest / "data" / "Clients" / "2024" / "file.txt").read_bytes() == b"A"
    assert (dest / "data" / "Clients" / "2025" / "file.txt").read_bytes() == b"B"


def test_restore_rejects_a_target_outside_the_destination(tmp_path):
    """A sibling folder whose name starts with the restore folder is still outside it."""
    backup = _write(tmp_path / "ssd", "evil.txt", b"x")
    dest = tmp_path / "restored"

    syncer = _restore_syncer()
    result = syncer.restore_files(
        [{"backup_path": str(backup), "name": "../restored2/evil.txt"}],
        str(dest),
    )

    assert result["failed"] == 1
    assert "traversal" in result["errors"][0]["error"].lower()
    assert not (tmp_path / "restored2" / "evil.txt").exists()


def test_restore_to_original_location(tmp_path):
    backup = _write(tmp_path / "ssd", "invoice.xlsx", b"invoice-data")
    original = tmp_path / "source" / "2024" / "invoice.xlsx"
    syncer = LocalSyncer(_make_config(), _make_manifest())
    files = [{
        "name": "invoice.xlsx",
        "original_path": str(original),
        "backup_path": str(backup),
        "source_label": "Accounts",
        "xxhash": _hash_file(backup, 65536),
    }]
    result = syncer.restore_files(files, "", use_original_path=True)
    assert result["restored"] == 1
    assert original.read_bytes() == b"invoice-data"


def test_restore_encrypted_file_reports_progress(tmp_path):
    from cryptography.fernet import Fernet

    key = Fernet.generate_key()
    cfg = _make_config(encryption_key=key)
    syncer = LocalSyncer(config=cfg, manifest=_make_manifest())
    content = b"secret invoice data " * 400
    src = _write(tmp_path / "source", "enc.bin", content)
    backup = tmp_path / "ssd" / "enc.bin.enc"
    backup.parent.mkdir(parents=True, exist_ok=True)
    syncer._crypto.encrypt_chunks(src, backup, chunk_bytes=1024)
    dest = tmp_path / "restored"
    calls: list[tuple[str, int]] = []

    result = syncer.restore_files(
        [{"backup_path": str(backup), "name": "enc.bin"}],
        str(dest),
        on_progress=lambda path, size: calls.append((path, size)),
    )

    assert result["restored"] == 1
    assert (dest / "enc.bin").read_bytes() == content
    assert sum(size for _, size in calls) == len(content)
    assert calls[0][0] == "enc.bin"


def test_restore_to_original_location_skips_existing_file(tmp_path):
    backup = _write(tmp_path / "ssd", "invoice.xlsx", b"new")
    original = _write(tmp_path / "source", "invoice.xlsx", b"old")
    syncer = LocalSyncer(_make_config(), _make_manifest())
    files = [{
        "name": "invoice.xlsx",
        "original_path": str(original),
        "backup_path": str(backup),
        "source_label": "Accounts",
    }]
    result = syncer.restore_files(files, "", use_original_path=True)
    assert result["skipped"] == 1
    assert original.read_bytes() == b"old"
