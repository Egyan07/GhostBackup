"""
tests/test_syncer_scan.py — Unit tests for LocalSyncer.scan_source

Run with:  pytest backend/tests/test_syncer_scan.py -v
"""

import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from syncer import LocalSyncer


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_config(
    exclude_patterns=None,
    max_file_size_gb=5,
    concurrency=4,
):
    cfg = MagicMock()
    cfg.exclude_patterns    = exclude_patterns or []
    cfg.max_file_size_bytes = max_file_size_gb * 1024 ** 3
    cfg.chunk_size_bytes    = 65536
    cfg.ssd_path            = "/tmp/fake_ssd"
    cfg.encryption_key            = None
    cfg.hkdf_salt                 = b"ghostbackup-stream-v1"
    cfg.encryption_enabled        = False
    cfg.encryption_config_enabled = False
    return cfg


def _make_manifest():
    m = MagicMock()
    # By default no cached hashes — everything appears changed
    m.get_file_hash.return_value = None
    return m


@pytest.fixture
def source_dir(tmp_path):
    """A real temporary directory used as the backup source."""
    return tmp_path


@pytest.fixture
def syncer():
    cfg = _make_config()
    mani = _make_manifest()
    return LocalSyncer(config=cfg, manifest=mani)


def _write(dir_: Path, name: str, content: bytes = b"data") -> Path:
    p = dir_ / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return p


# ── Basic scanning ────────────────────────────────────────────────────────────

class TestScanSourceBasic:
    def test_empty_source_returns_zero_changed(self, syncer, source_dir):
        changed, skipped = syncer.scan_source({"label": "Test", "path": str(source_dir)})
        assert changed == []
        assert skipped == 0

    def test_single_file_detected_as_changed(self, syncer, source_dir):
        _write(source_dir, "invoice.xlsx")
        changed, _ = syncer.scan_source({"label": "Test", "path": str(source_dir)})
        assert len(changed) == 1
        assert changed[0]["name"] == "invoice.xlsx"

    def test_scan_collects_all_present_paths_when_requested(self, syncer, source_dir):
        _write(source_dir, "invoice.xlsx")
        _write(source_dir, "report.pdf")
        present: list[str] = []
        changed, _ = syncer.scan_source(
            {"label": "Test", "path": str(source_dir)},
            present_paths=present,
        )
        assert len(changed) == 2
        assert set(present) == {
            str(source_dir / "invoice.xlsx"),
            str(source_dir / "report.pdf"),
        }

    def test_scan_present_paths_include_unchanged_files(self, source_dir):
        cfg = _make_config(exclude_patterns=["*.tmp"])
        mani = _make_manifest()
        syncer = LocalSyncer(config=cfg, manifest=mani)
        _write(source_dir, "a.txt")
        _write(source_dir, "b.txt")
        first, _ = syncer.scan_source({"label": "Test", "path": str(source_dir)})
        b_meta = next(item for item in first if item["name"] == "b.txt")
        mani.get_file_hash.side_effect = lambda path: {
            "xxhash": b_meta["xxhash"],
            "mtime": b_meta["mtime"],
            "size": b_meta["size"],
        } if path.endswith("b.txt") else None
        _write(source_dir, "a.txt", b"changed")
        present: list[str] = []
        changed, _ = syncer.scan_source(
            {"label": "Test", "path": str(source_dir)}, present_paths=present
        )
        assert [item["name"] for item in changed] == ["a.txt"]
        assert set(present) == {
            str(source_dir / "a.txt"), str(source_dir / "b.txt"),
        }

    def test_multiple_files_all_detected(self, syncer, source_dir):
        _write(source_dir, "a.xlsx")
        _write(source_dir, "b.xlsx")
        _write(source_dir, "c.docx")
        changed, _ = syncer.scan_source({"label": "Test", "path": str(source_dir)})
        assert len(changed) == 3

    def test_nested_files_detected(self, syncer, source_dir):
        _write(source_dir, "sub/folder/report.xlsx")
        changed, _ = syncer.scan_source({"label": "Test", "path": str(source_dir)})
        assert len(changed) == 1
        assert changed[0]["name"] == "report.xlsx"

    def test_directories_not_counted_as_files(self, syncer, source_dir):
        (source_dir / "empty_dir").mkdir()
        changed, skipped = syncer.scan_source({"label": "Test", "path": str(source_dir)})
        assert changed == []
        assert skipped == 0

    def test_file_meta_contains_required_keys(self, syncer, source_dir):
        _write(source_dir, "report.xlsx", b"content")
        changed, _ = syncer.scan_source({"label": "Accounts", "path": str(source_dir)})
        meta = changed[0]
        for key in ("source_label", "name", "original_path", "rel_path", "size", "mtime", "xxhash"):
            assert key in meta, f"missing key: {key}"

    def test_source_label_propagated_to_file_meta(self, syncer, source_dir):
        _write(source_dir, "file.xlsx")
        changed, _ = syncer.scan_source({"label": "HR Payroll", "path": str(source_dir)})
        assert changed[0]["source_label"] == "HR Payroll"

    def test_file_size_recorded_correctly(self, syncer, source_dir):
        content = b"A" * 1234
        _write(source_dir, "sized.bin", content)
        changed, _ = syncer.scan_source({"label": "T", "path": str(source_dir)})
        assert changed[0]["size"] == 1234

    def test_source_not_found_raises(self, syncer):
        with pytest.raises(FileNotFoundError):
            syncer.scan_source({"label": "T", "path": "/nonexistent/path/xyz"})


# ── Exclusion patterns ────────────────────────────────────────────────────────

class TestScanSourceExclusions:
    def test_excluded_file_counted_as_skipped(self, source_dir):
        cfg = _make_config(exclude_patterns=["*.tmp"])
        s = LocalSyncer(config=cfg, manifest=_make_manifest())
        _write(source_dir, "tempfile.tmp")
        changed, skipped = s.scan_source({"label": "T", "path": str(source_dir)})
        assert changed == []
        assert skipped == 1

    def test_non_excluded_file_not_skipped(self, source_dir):
        cfg = _make_config(exclude_patterns=["*.tmp"])
        s = LocalSyncer(config=cfg, manifest=_make_manifest())
        _write(source_dir, "real.xlsx")
        changed, skipped = s.scan_source({"label": "T", "path": str(source_dir)})
        assert len(changed) == 1
        assert skipped == 0

    def test_excluded_folder_skips_all_children(self, source_dir):
        cfg = _make_config(exclude_patterns=["node_modules"])
        s = LocalSyncer(config=cfg, manifest=_make_manifest())
        _write(source_dir, "node_modules/lodash/index.js")
        _write(source_dir, "node_modules/react/index.js")
        _write(source_dir, "src/main.js")
        changed, skipped = s.scan_source({"label": "T", "path": str(source_dir)})
        assert len(changed) == 1
        assert skipped == 2

    def test_multiple_patterns_all_applied(self, source_dir):
        cfg = _make_config(exclude_patterns=["*.tmp", "Thumbs.db", ".git"])
        s = LocalSyncer(config=cfg, manifest=_make_manifest())
        _write(source_dir, "file.tmp")
        _write(source_dir, "Thumbs.db")
        _write(source_dir, ".git/config")
        _write(source_dir, "real.xlsx")
        changed, skipped = s.scan_source({"label": "T", "path": str(source_dir)})
        assert len(changed) == 1
        assert changed[0]["name"] == "real.xlsx"
        assert skipped == 3


class TestScanSourceLockedFiles:
    def test_locked_changed_file_is_reported_as_error(self, source_dir, monkeypatch):
        cfg = _make_config()
        syncer = LocalSyncer(config=cfg, manifest=_make_manifest())
        _write(source_dir, "locked.xlsx", b"new content")

        def raise_locked(_path, _chunk):
            raise PermissionError("[WinError 32] The process cannot access the file")

        monkeypatch.setattr("syncer._hash_file", raise_locked)
        errors: list[dict] = []
        warnings: list[dict] = []
        changed, skipped = syncer.scan_source(
            {"label": "Docs", "path": str(source_dir)},
            scan_errors=errors,
            scan_warnings=warnings,
        )
        assert changed == []
        assert skipped == 0
        assert warnings == []
        assert len(errors) == 1
        assert errors[0]["file"] == "locked.xlsx"
        assert errors[0]["library"] == "Docs"
        assert errors[0]["rel_path"] == "locked.xlsx"
        assert "locked" in errors[0]["error"].lower()

    def test_locked_unchanged_file_adds_warning_and_skips(self, source_dir, monkeypatch):
        cfg = _make_config()
        manifest = _make_manifest()
        syncer = LocalSyncer(config=cfg, manifest=manifest)
        f = _write(source_dir, "stable.xlsx", b"stable")
        stat = f.stat()
        manifest.get_file_hash.return_value = {
            "xxhash": "cached-hash",
            "mtime": stat.st_mtime,
            "size": stat.st_size,
        }

        def raise_locked(_path, _chunk):
            raise PermissionError("[WinError 32] The process cannot access the file")

        monkeypatch.setattr("syncer._hash_file", raise_locked)
        errors: list[dict] = []
        warnings: list[dict] = []
        changed, skipped = syncer.scan_source(
            {"label": "Docs", "path": str(source_dir)},
            scan_errors=errors,
            scan_warnings=warnings,
        )
        assert changed == []
        assert skipped == 1
        assert errors == []
        assert len(warnings) == 1
        assert warnings[0]["file"] == "stable.xlsx"
        assert "locked" in warnings[0]["error"].lower()


# ── Incremental detection (hash cache) ───────────────────────────────────────

class TestScanSourceIncremental:
    def test_unchanged_file_skipped_when_hash_matches(self, source_dir):
        cfg  = _make_config()
        mani = _make_manifest()
        s    = LocalSyncer(config=cfg, manifest=mani)
        f    = _write(source_dir, "stable.xlsx", b"stable content")
        stat = f.stat()

        from syncer import _hash_file
        file_hash = _hash_file(f, cfg.chunk_size_bytes)
        mani.get_file_hash.return_value = {
            "xxhash": file_hash,
            "mtime":  stat.st_mtime,
            "size":   stat.st_size,
        }

        changed, skipped = s.scan_source({"label": "T", "path": str(source_dir)})
        assert changed == []
        assert skipped == 1

    def test_changed_file_detected_when_hash_differs(self, source_dir):
        cfg  = _make_config()
        mani = _make_manifest()
        s    = LocalSyncer(config=cfg, manifest=mani)
        f    = _write(source_dir, "changed.xlsx", b"new content")
        stat = f.stat()

        # Cache reports an old hash
        mani.get_file_hash.return_value = {
            "xxhash": "old_hash_value",
            "mtime":  stat.st_mtime,
            "size":   stat.st_size,
        }

        changed, _ = s.scan_source({"label": "T", "path": str(source_dir)})
        assert len(changed) == 1

    def test_force_full_ignores_hash_cache(self, source_dir):
        cfg  = _make_config()
        mani = _make_manifest()
        s    = LocalSyncer(config=cfg, manifest=mani)
        f    = _write(source_dir, "file.xlsx", b"data")
        stat = f.stat()

        from syncer import _hash_file
        file_hash = _hash_file(f, cfg.chunk_size_bytes)
        # Even though cache matches exactly, force_full should include the file
        mani.get_file_hash.return_value = {
            "xxhash": file_hash,
            "mtime":  stat.st_mtime,
            "size":   stat.st_size,
        }

        changed, _ = s.scan_source({"label": "T", "path": str(source_dir)}, force_full=True)
        assert len(changed) == 1


# ── Max file size guard ───────────────────────────────────────────────────────

class TestScanSourceSizeLimit:
    def test_oversized_file_skipped(self, source_dir):
        # Set a tiny max (1 byte) to trigger the guard with any real file
        cfg = _make_config()
        cfg.max_file_size_bytes = 10  # 10 bytes limit
        s = LocalSyncer(config=cfg, manifest=_make_manifest())
        _write(source_dir, "big.bin", b"A" * 100)  # 100 bytes — over limit
        warnings: list[dict] = []
        changed, skipped = s.scan_source(
            {"label": "T", "path": str(source_dir)}, scan_warnings=warnings
        )
        assert changed == []
        assert skipped == 1
        assert len(warnings) == 1
        assert warnings[0]["kind"] == "oversized"
        assert warnings[0]["file"] == "big.bin"
        assert warnings[0]["size"] == 100
        assert "too large" in warnings[0]["error"].lower()

    def test_zero_max_size_means_no_limit(self, source_dir):
        cfg = _make_config()
        cfg.max_file_size_bytes = 0
        s = LocalSyncer(config=cfg, manifest=_make_manifest())
        _write(source_dir, "big.bin", b"A" * 1024)
        warnings: list[dict] = []
        changed, skipped = s.scan_source(
            {"label": "T", "path": str(source_dir)}, scan_warnings=warnings
        )
        assert [item["name"] for item in changed] == ["big.bin"]
        assert skipped == 0
        assert warnings == []

    def test_file_within_size_limit_included(self, source_dir):
        cfg = _make_config()
        cfg.max_file_size_bytes = 1000
        s = LocalSyncer(config=cfg, manifest=_make_manifest())
        _write(source_dir, "small.xlsx", b"A" * 100)
        changed, _ = s.scan_source({"label": "T", "path": str(source_dir)})
        assert len(changed) == 1


# ── VSS shadow mapping ────────────────────────────────────────────────────────

def test_scan_and_copy_read_from_shadow_snapshot(tmp_path, monkeypatch):
    """Files come from the snapshot, but original paths and destinations stay live."""
    import syncer as syncer_module

    source = tmp_path / "live"
    source.mkdir()
    live_file = _write(source, "Clients/2024/invoice.xlsx", b"live-data")

    shadow = tmp_path / "shadow"
    _write(shadow, "Clients/2024/invoice.xlsx", b"snapshot-data")

    def fake_map(path, _mapping):
        p = Path(path)
        try:
            rel = p.relative_to(source)
        except ValueError:
            return None
        return str(shadow / rel)

    monkeypatch.setattr(syncer_module, "map_to_shadow", fake_map)

    cfg = _make_config()
    cfg.ssd_path = str(tmp_path / "ssd")
    cfg.secondary_ssd_path = ""
    cfg.verify_checksums = True
    s = LocalSyncer(config=cfg, manifest=_make_manifest())
    s.set_shadow_map({"/": str(shadow)})

    changed, skipped = s.scan_source({"label": "Accounts", "path": str(source)})
    assert skipped == 0
    assert len(changed) == 1
    assert changed[0]["original_path"] == str(live_file)
    assert changed[0]["rel_path"].replace("\\", "/") == "Clients/2024/invoice.xlsx"

    backup_path = s.copy_file(changed[0], run_id=7)
    assert Path(backup_path).read_bytes() == b"snapshot-data"
    assert live_file.read_bytes() == b"live-data"

    s.clear_shadow_map()
    assert s._read_path(live_file) == live_file


def test_scan_falls_back_to_live_folder_when_shadow_root_is_missing(tmp_path, monkeypatch):
    import syncer as syncer_module

    source = tmp_path / "live"
    _write(source, "a.txt", b"live")

    monkeypatch.setattr(
        syncer_module, "map_to_shadow",
        lambda path, _m: str(tmp_path / "missing-shadow"),
    )
    s = LocalSyncer(config=_make_config(), manifest=_make_manifest())
    s.set_shadow_map({"/": str(tmp_path / "missing-shadow")})
    changed, _ = s.scan_source({"label": "Test", "path": str(source)})
    assert len(changed) == 1
    assert changed[0]["name"] == "a.txt"
