"""Tests for encrypted atomic manifest snapshots."""

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

import snapshots
from manifest import ManifestDB
from snapshots import (
    is_encrypted_manifest_snapshot,
    read_manifest_snapshot,
    write_manifest_snapshot,
)


def _cfg(tmp_path, *, encrypted=True, key=None):
    return SimpleNamespace(
        ssd_path=str(tmp_path / "ssd"),
        encryption_enabled=encrypted,
        encryption_key=(key or Fernet.generate_key()) if encrypted else None,
        hkdf_salt=b"snapshot-test-salt",
    )


def _manifest(tmp_path):
    manifest = ManifestDB(tmp_path / "live.db")
    run_id = manifest.create_run()
    manifest.finalize_run(
        run_id, {"status": "success", "finished_at": "2026-12-22T10:00:00+00:00"}
    )
    return manifest


def test_encrypted_snapshot_round_trip(tmp_path):
    manifest = _manifest(tmp_path)
    cfg = _cfg(tmp_path)
    dest = tmp_path / "store" / ".ghostbackup" / "ghostbackup.db"
    try:
        assert write_manifest_snapshot(manifest, cfg, dest) is True
        assert dest.is_file()
        assert is_encrypted_manifest_snapshot(dest) is True
        with open(dest, "rb") as fh:
            assert fh.read(6) == b"GBENC1"
        # No plaintext SQLite header or file name leaks in the snapshot.
        raw = dest.read_bytes()
        assert b"SQLite format 3" not in raw
        assert b"live.db" not in raw
        assert not list(dest.parent.glob("*.ghosttmp"))

        restored = tmp_path / "restored.db"
        assert read_manifest_snapshot(dest, cfg, restored) is True
        conn = sqlite3.connect(str(restored))
        try:
            rows = conn.execute("SELECT status FROM runs").fetchall()
        finally:
            conn.close()
        assert rows == [("success",)]
        assert not list(restored.parent.glob("*.ghosttmp"))

        # Without the key the snapshot cannot be read.
        unlocked = SimpleNamespace(encryption_enabled=False, encryption_key=None)
        with pytest.raises(ValueError, match="encryption key"):
            read_manifest_snapshot(dest, unlocked, tmp_path / "blocked.db")
        assert not (tmp_path / "blocked.db").exists()
    finally:
        manifest.close()


def test_plain_snapshot_when_encryption_is_off(tmp_path):
    manifest = _manifest(tmp_path)
    cfg = _cfg(tmp_path, encrypted=False)
    dest = tmp_path / "plain" / "ghostbackup.db"
    try:
        assert write_manifest_snapshot(manifest, cfg, dest) is False
        assert is_encrypted_manifest_snapshot(dest) is False
        with open(dest, "rb") as fh:
            assert fh.read(15) == b"SQLite format 3"

        restored = tmp_path / "restored-plain.db"
        assert read_manifest_snapshot(dest, cfg, restored) is False
        conn = sqlite3.connect(str(restored))
        try:
            assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        finally:
            conn.close()

        # A new key can still read an older plaintext snapshot.
        assert read_manifest_snapshot(dest, _cfg(tmp_path), restored) is False
    finally:
        manifest.close()


def test_mock_config_without_real_key_falls_back_to_plain(tmp_path):
    class WeirdCfg:
        encryption_enabled = "yes"
        encryption_key = "not-bytes"

    manifest = _manifest(tmp_path)
    dest = tmp_path / "weird.db"
    try:
        assert write_manifest_snapshot(manifest, WeirdCfg(), dest) is False
        assert is_encrypted_manifest_snapshot(dest) is False
    finally:
        manifest.close()


def test_api_manifest_backup_to_ssd_is_encrypted(tmp_path):
    import api

    manifest = _manifest(tmp_path)
    cfg = _cfg(tmp_path)
    try:
        asyncio.run(api._backup_manifest_to_ssd(cfg=cfg, manifest=manifest))
        dest_dir = tmp_path / "ssd" / ".ghostbackup"
        latest = dest_dir / "ghostbackup.db"
        assert latest.is_file()
        assert is_encrypted_manifest_snapshot(latest) is True
        timestamped = list(dest_dir.glob("ghostbackup_*.db"))
        assert timestamped and all(is_encrypted_manifest_snapshot(p) for p in timestamped)
        restored = tmp_path / "api-restored.db"
        assert read_manifest_snapshot(latest, cfg, restored) is True
        conn = sqlite3.connect(str(restored))
        try:
            assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        finally:
            conn.close()
    finally:
        manifest.close()
