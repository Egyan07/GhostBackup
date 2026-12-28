"""Tests for sparse file backup, restore, verification and large sparse files."""

import json
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from cryptography.fernet import Fernet

from chunk_store import (
    SPARSE_HASH_PREFIX,
    open_sparse_writer,
    parse_recipe_bytes,
    sparse_available,
    storage_available,
)
from config import ConfigManager
from manifest import ManifestDB
from syncer import LocalSyncer

pytestmark = pytest.mark.skipif(
    not storage_available() or not sparse_available(),
    reason="Rust storage engine with sparse support is not built",
)

SPARSE_EXTENTS = sys.platform in ("win32", "linux")


def _set_secret(monkeypatch, key: bytes | None) -> None:
    def fake_get_secret(username: str, env_var: str) -> str:
        if username == "encryption_key":
            return key.decode() if key else ""
        if username == "hkdf_salt":
            return "sparse-test-salt"
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get_secret))


@pytest.fixture()
def env_factory(tmp_path, monkeypatch):
    opened: list[ManifestDB] = []

    def _make(*, encryption: bool = False, dedup: bool = True) -> SimpleNamespace:
        root = tmp_path / f"env_{len(opened)}"
        root.mkdir()
        source = root / "source"
        source.mkdir()
        ssd = root / "ssd"
        ssd.mkdir()
        config_path = root / "config.yaml"
        key = Fernet.generate_key() if encryption else None
        _set_secret(monkeypatch, key)
        config_data = {
            "ssd_path": str(ssd),
            "secondary_ssd_path": "",
            "encryption": {"enabled": encryption},
            "schedule": {
                "time": "08:00", "timezone": "Europe/London",
                "max_job_minutes": 240, "retry_count": 3, "retry_delay_minutes": 30,
            },
            "performance": {
                "concurrency": 1, "max_file_size_gb": 2048, "chunk_size_mb": 4,
            },
            "backup": {
                "verify_checksums": True,
                "dedup_enabled": dedup,
                "compression_level": 3,
                "exclude_patterns": [],
            },
            "retention": {
                "daily_days": 0, "weekly_days": 0, "guard_days": 0,
                "immutable_days": 0, "auto_prune": False,
            },
            "sources": [{"label": "Docs", "path": str(source), "enabled": True}],
        }
        config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
        cfg = ConfigManager(config_path=config_path)
        manifest = ManifestDB(root / "manifest.db")
        opened.append(manifest)
        syncer = LocalSyncer(cfg, manifest)
        return SimpleNamespace(
            root=root, source=source, ssd=ssd, config_path=config_path,
            cfg=cfg, manifest=manifest, syncer=syncer, key=key,
        )

    yield _make
    for manifest in opened:
        manifest.close()


def _make_sparse(path: Path, size: int, blocks: list[tuple[int, bytes]]) -> None:
    writer = open_sparse_writer(str(path), size)
    if not writer.sparse:
        del writer
        pytest.skip("The test disk cannot create sparse files")
    for offset, data in blocks:
        writer.write(offset, data)
    writer.finish()
    del writer


def _backup(env, *, force_full: bool = True):
    changed, skipped = env.syncer.scan_source(
        {"label": "Docs", "path": str(env.source)}, force_full=force_full
    )
    run_id = env.manifest.create_run(full_backup=True)
    assert run_id is not None
    paths = []
    for file_meta in changed:
        backup_path = env.syncer.copy_file(file_meta, run_id)
        env.manifest.record_file(
            run_id, file_meta, backup_path,
            key_fingerprint=env.syncer.key_fingerprint,
        )
        paths.append(backup_path)
    env.manifest.flush()
    started = str(env.manifest.get_run(run_id)["started_at"])
    env.manifest.finalize_run(run_id, {
        "started_at": started,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "status": "success",
        "files_transferred": len(changed),
        "files_skipped": skipped,
        "files_failed": 0,
        "bytes_transferred": sum(int(f["size"]) for f in changed),
    })
    return run_id, changed, paths, skipped


def _chunk_bytes(root: Path) -> int:
    base = root / ".ghostbackup" / "chunks"
    if not base.exists():
        return 0
    return sum(path.stat().st_size for path in base.rglob("*.gbc"))


def _check_sparse_content(path: Path, size: int, blocks: list[tuple[int, bytes]]) -> None:
    assert path.stat().st_size == size
    # Spot check that the large gaps restore as zeros.
    with open(path, "rb") as handle:
        handle.seek(size // 4)
        assert handle.read(32) == b"\x00" * 32
    for offset, data in blocks:
        with open(path, "rb") as handle:
            handle.seek(offset)
            assert handle.read(len(data)) == data


@pytest.mark.skipif(not SPARSE_EXTENTS, reason="Sparse extent detection requires Windows NTFS or Linux")
@pytest.mark.parametrize("encryption", [False, True])
def test_sparse_chunked_backup_restore_verify(env_factory, encryption):
    env = env_factory(encryption=encryption, dedup=True)
    size = 8 * 1024 * 1024
    rng = random.Random(11)
    blocks = [
        (0, rng.randbytes(70_000)),
        (4 * 1024 * 1024, rng.randbytes(80_000)),
        (size - 100, rng.randbytes(100)),
    ]
    source_file = env.source / "large-sparse.bin"
    _make_sparse(source_file, size, blocks)

    sparse_hash = env.syncer.hash_file(source_file)
    assert sparse_hash.startswith(SPARSE_HASH_PREFIX)

    run_id, changed, paths, _ = _backup(env)
    assert len(changed) == 1
    assert changed[0]["xxhash"] == sparse_hash
    assert changed[0]["storage_format"] == "chunked"

    recipe_path = Path(paths[0])
    recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
    assert recipe["format"] == "gbchunk2"
    assert recipe["hash_type"] == "sparse1"
    assert recipe["file_hash"] == sparse_hash
    assert recipe["size"] == size
    assert recipe["ranges"]
    assert sum(length for _, length in recipe["ranges"]) < size
    assert all("offset" in chunk for chunk in recipe["chunks"])
    assert recipe_path.stat().st_size < 64 * 1024
    assert _chunk_bytes(env.ssd) < size // 2

    rows = env.manifest.get_files(run_id)
    dest = env.root / "restored"
    result = env.syncer.restore_files(rows, str(dest))
    assert result["restored"] == 1 and result["failed"] == 0
    restored = dest / "large-sparse.bin"
    _check_sparse_content(restored, size, blocks)

    assert env.syncer.verify_files(rows)["verified"] == 1
    assert env.syncer.verify_files(rows)["failed"] == 0
    verify_all = env.syncer.verify_backups()
    assert verify_all["verified"] == 1
    assert verify_all["failed"] == 0 and verify_all["missing"] == 0

    # An unchanged sparse file is skipped by the cached sparse hash.
    changed_again, skipped = env.syncer.scan_source(
        {"label": "Docs", "path": str(env.source)}, force_full=False
    )
    assert changed_again == []
    assert skipped == 1


@pytest.mark.skipif(not SPARSE_EXTENTS, reason="Sparse extent detection requires Windows NTFS or Linux")
@pytest.mark.parametrize("encryption", [False, True])
def test_sparse_whole_file_backup_restore_verify(env_factory, encryption):
    env = env_factory(encryption=encryption, dedup=False)
    size = 4 * 1024 * 1024
    marker = b"SPARSE-SECRET-MARKER" * 100
    blocks = [(0, marker), (2 * 1024 * 1024, b"tail-data-" * 150)]
    source_file = env.source / "whole-sparse.bin"
    _make_sparse(source_file, size, blocks)

    sparse_hash = env.syncer.hash_file(source_file)
    assert sparse_hash.startswith(SPARSE_HASH_PREFIX)

    run_id, changed, paths, _ = _backup(env)
    assert len(changed) == 1
    assert changed[0]["xxhash"] == sparse_hash
    assert changed[0].get("storage_format") in (None, "file")

    backup_path = Path(paths[0])
    backup_bytes = backup_path.read_bytes()
    assert backup_bytes[:5] == b"GBSP1"
    assert backup_path.stat().st_size < size // 2
    if encryption:
        assert b"SPARSE-SECRET-MARKER" not in backup_bytes

    rows = env.manifest.get_files(run_id)
    dest = env.root / "restored"
    result = env.syncer.restore_files(rows, str(dest))
    assert result["restored"] == 1 and result["failed"] == 0
    _check_sparse_content(dest / "whole-sparse.bin", size, blocks)

    assert env.syncer.verify_files(rows)["verified"] == 1
    assert env.syncer.verify_files(rows)["failed"] == 0
    verify_all = env.syncer.verify_backups()
    assert verify_all["verified"] == 1
    assert verify_all["failed"] == 0 and verify_all["missing"] == 0

    corrupt = bytearray(backup_bytes)
    corrupt[-1] ^= 0xFF
    backup_path.write_bytes(corrupt)
    assert env.syncer.verify_files(rows)["failed"] == 1
    bad_dest = env.root / "bad_restore"
    bad_result = env.syncer.restore_files(rows, str(bad_dest))
    assert bad_result["failed"] == 1 and bad_result["restored"] == 0
    assert not (bad_dest / "whole-sparse.bin").exists()


@pytest.mark.skipif(not SPARSE_EXTENTS, reason="Sparse extent detection requires Windows NTFS or Linux")
def test_1tb_sparse_file_backup_restore_is_small_and_fast(env_factory):
    env = env_factory(encryption=True, dedup=True)
    size = 1 << 40  # 1 TiB
    blocks = [(0, b"A" * 4096), (size - 4096, b"B" * 512)]
    source_file = env.source / "one-terabyte-sparse.bin"
    _make_sparse(source_file, size, blocks)
    assert source_file.stat().st_size == size

    run_id, changed, paths, _ = _backup(env)
    assert len(changed) == 1 and changed[0]["xxhash"].startswith(SPARSE_HASH_PREFIX)
    recipe = json.loads(Path(paths[0]).read_text(encoding="utf-8"))
    assert recipe["format"] == "gbchunk2"
    assert recipe["size"] == size
    assert sum(length for _, length in recipe["ranges"]) < 2 * 1024 * 1024
    assert Path(paths[0]).stat().st_size < 64 * 1024
    assert _chunk_bytes(env.ssd) < 2 * 1024 * 1024

    rows = env.manifest.get_files(run_id)
    assert env.syncer.verify_files(rows)["verified"] == 1
    assert env.syncer.verify_backups()["verified"] == 1

    dest = env.root / "restored"
    result = env.syncer.restore_files(rows, str(dest))
    assert result["restored"] == 1 and result["failed"] == 0
    restored = dest / "one-terabyte-sparse.bin"
    assert restored.stat().st_size == size
    with open(restored, "rb") as handle:
        handle.seek(0)
        assert handle.read(4096) == b"A" * 4096
        handle.seek(512 * 1024 ** 3)
        assert handle.read(16) == b"\x00" * 16
        handle.seek(size - 4096)
        assert handle.read(512) == b"B" * 512

        # Keep the 1 TiB file untouched until the test ends; cleanup removes it.
    assert env.syncer.verify_files(rows)["verified"] == 1


@pytest.mark.skipif(not SPARSE_EXTENTS, reason="Sparse extent detection requires Windows NTFS or Linux")
def test_sparse_chunked_corruption_is_detected(env_factory):
    from chunk_store import chunk_rel_path

    env = env_factory(encryption=False, dedup=True)
    size = 4 * 1024 * 1024
    blocks = [(0, b"A" * 5000), (2 * 1024 * 1024, b"B" * 5000)]
    _make_sparse(env.source / "sparse.bin", size, blocks)
    run_id, _changed, paths, _ = _backup(env)
    recipe = json.loads(Path(paths[0]).read_text(encoding="utf-8"))
    chunk = recipe["chunks"][0]
    chunk_file = env.ssd / chunk_rel_path(chunk["hash"], chunk["key_fingerprint"])
    raw = bytearray(chunk_file.read_bytes())
    raw[0] ^= 0xFF
    chunk_file.write_bytes(raw)

    rows = env.manifest.get_files(run_id)
    assert env.syncer.verify_files(rows)["failed"] == 1
    dest = env.root / "bad_restore"
    result = env.syncer.restore_files(rows, str(dest))
    assert result["failed"] == 1 and result["restored"] == 0
    assert not (dest / "sparse.bin").exists()


class TestSparseRecipeValidation:
    def _chunk(self, offset: int, size: int) -> dict:
        return {
            "hash": "a" * 64,
            "key_fingerprint": "plain",
            "size": size,
            "offset": offset,
        }

    def test_parses_valid_sparse_recipe(self):
        recipe = parse_recipe_bytes(json.dumps({
            "format": "gbchunk2",
            "hash_type": "sparse1",
            "file_hash": SPARSE_HASH_PREFIX + "0" * 64,
            "size": 1000,
            "ranges": [[100, 100], [700, 50]],
            "chunks": [self._chunk(100, 60), self._chunk(160, 40), self._chunk(700, 50)],
        }).encode())
        assert recipe["format"] == "gbchunk2"
        assert recipe["ranges"] == [(100, 100), (700, 50)]
        assert recipe["chunks"][0]["offset"] == 100

    def test_parses_fully_sparse_recipe(self):
        recipe = parse_recipe_bytes(json.dumps({
            "format": "gbchunk2",
            "hash_type": "sparse1",
            "file_hash": SPARSE_HASH_PREFIX + "0" * 64,
            "size": 1 << 40,
            "ranges": [],
            "chunks": [],
        }).encode())
        assert recipe["ranges"] == []
        assert recipe["chunks"] == []

    @pytest.mark.parametrize("mutate", [
        lambda r: r.update(file_hash="not-sparse"),
        lambda r: r.update(ranges=[[700, 100], [100, 100]]),
        lambda r: r.update(ranges=[[100, 0]]),
        lambda r: r.update(ranges=[[100, 2000]]),
        lambda r: r["chunks"][0].update(offset=101),
        lambda r: r["chunks"][0].update(size=61),
        lambda r: r["chunks"].pop(),
        lambda r: r["chunks"].append({"hash": "a" * 64, "key_fingerprint": "plain", "size": 1, "offset": 200}),
    ])
    def test_rejects_bad_sparse_recipes(self, mutate):
        raw = {
            "format": "gbchunk2",
            "hash_type": "sparse1",
            "file_hash": SPARSE_HASH_PREFIX + "0" * 64,
            "size": 1000,
            "ranges": [[100, 100], [700, 50]],
            "chunks": [self._chunk(100, 60), self._chunk(160, 40), self._chunk(700, 50)],
        }
        mutate(raw)
        with pytest.raises(RuntimeError):
            parse_recipe_bytes(json.dumps(raw).encode())
