"""Tests for chunk_store.py and manifest chunk bookkeeping."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

import chunk_store
from chunk_store import (
    AVG_CHUNK_BYTES,
    CHUNK_DIR,
    RECIPE_FORMAT,
    ChunkStore,
    chunk_rel_path,
    compress_chunk,
    decompress_chunk,
    iter_file_chunks,
    load_recipe,
    remove_empty_dirs,
    storage_available,
    write_recipe,
)
from manifest import ManifestDB
from syncer import _CryptoHelper

pytestmark = pytest.mark.skipif(
    not storage_available(), reason="Rust storage engine is not built"
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture()
def env(tmp_path):
    ssd = tmp_path / "ssd"
    ssd.mkdir()
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    cfg = SimpleNamespace(
        ssd_path=str(ssd),
        secondary_ssd_path="",
        compression_level=3,
        verify_checksums=True,
    )
    manifest = ManifestDB(tmp_path / "manifest.db")
    crypto = _CryptoHelper(None)
    store = ChunkStore(cfg, crypto, manifest)
    yield SimpleNamespace(
        ssd=ssd, mirror=mirror, cfg=cfg, manifest=manifest, store=store,
        crypto=crypto, tmp=tmp_path,
    )
    manifest.close()


class TestChunkStore:
    def test_store_and_read_roundtrip_compressed(self, env):
        data = b"invoice line 100.00\n" * 4000
        digest = _sha(data)
        meta = env.store.store_chunk(digest, data, verify=True)
        assert meta["hash"] == digest
        assert meta["key_fingerprint"] == "plain"
        assert meta["original_size"] == len(data)
        assert meta["stored_size"] < len(data)
        assert meta["compression"] == 1
        assert env.manifest.get_chunk(digest, "plain")["stored_size"] == meta["stored_size"]

        path = env.ssd / chunk_rel_path(digest, "plain")
        assert path.exists()
        blob = path.read_bytes()
        assert blob[:5] == b"GBCH1"
        assert blob[6] & 1  # compressed flag
        assert not (blob[6] & 2)  # not encrypted

        assert env.store.read_chunk(digest, "plain") == data
        assert env.store.verify_chunk_file(env.ssd, digest, "plain") == data
        assert env.store.get_existing(digest, "plain")["original_size"] == len(data)

    def test_no_compression_stores_raw_chunk(self, env):
        env.cfg.compression_level = 0
        data = b"already small" * 20
        digest = _sha(data)
        meta = env.store.store_chunk(digest, data)
        assert meta["compression"] == 0
        blob = (env.ssd / chunk_rel_path(digest, "plain")).read_bytes()
        assert blob[6] == 0
        assert env.store.read_chunk(digest, "plain") == data

    def test_encrypted_chunk_roundtrip_and_wrong_key(self, env):
        env.cfg.compression_level = 0
        key = Fernet.generate_key()
        crypto = _CryptoHelper(key)
        env.store._crypto = crypto
        env.store.key_fingerprint  # noqa: B018 - ensure property works
        data = b"secret accounting data" * 50
        digest = _sha(data)
        meta = env.store.store_chunk(digest, data)
        fp = crypto.key_fingerprint
        assert fp is not None
        assert meta["key_fingerprint"] == fp
        path = env.ssd / chunk_rel_path(digest, fp)
        assert path.exists()
        blob = path.read_bytes()
        assert blob[6] & 2
        assert data not in blob
        assert env.store.read_chunk(digest, fp) == data

        wrong = ChunkStore(env.cfg, _CryptoHelper(Fernet.generate_key()), env.manifest)
        with pytest.raises(RuntimeError, match="decrypt"):
            wrong.read_chunk(digest, fp)

        plain = ChunkStore(env.cfg, _CryptoHelper(None), env.manifest)
        with pytest.raises(RuntimeError, match="encrypted"):
            plain.read_chunk(digest, fp)

    def test_encrypted_chunk_requires_encryption_for_missing_key(self, env):
        key = Fernet.generate_key()
        crypto = _CryptoHelper(key)
        store = ChunkStore(env.cfg, crypto, env.manifest)
        data = b"x" * 100
        digest = _sha(data)
        meta = store.store_chunk(digest, data)
        fp = meta["key_fingerprint"]
        broken = ChunkStore(env.cfg, _CryptoHelper(None), env.manifest)
        with pytest.raises(RuntimeError, match="encrypted"):
            broken.read_chunk(digest, fp)

    def test_store_verify_failure_removes_chunk(self, env, monkeypatch):
        data = b"data"
        digest = _sha(data)
        monkeypatch.setattr(
            ChunkStore, "_decode_chunk",
            lambda self, blob, h: (_ for _ in ()).throw(RuntimeError("bad read")),
        )
        with pytest.raises(RuntimeError, match="verification failed"):
            env.store.store_chunk(digest, data, verify=True)
        assert not (env.ssd / chunk_rel_path(digest, "plain")).exists()
        assert env.manifest.get_chunk(digest, "plain") is None

    def test_store_without_verify_skips_readback(self, env, monkeypatch):
        data = b"data"
        digest = _sha(data)
        monkeypatch.setattr(
            ChunkStore, "_decode_chunk",
            lambda self, blob, h: (_ for _ in ()).throw(RuntimeError("should not run")),
        )
        meta = env.store.store_chunk(digest, data, verify=False)
        assert meta["original_size"] == 4

    def test_get_existing_returns_none_and_repairs_manifest(self, env):
        assert env.store.get_existing("0" * 64, "plain") is None
        data = b"repair me" * 20
        digest = _sha(data)
        env.store.store_chunk(digest, data)
        env.manifest._conn.execute(
            "DELETE FROM chunks WHERE hash = ? AND key_fingerprint = ?", (digest, "plain")
        )
        env.manifest._conn.commit()
        meta = env.store.get_existing(digest, "plain")
        assert meta["stored_size"] > 0
        assert env.manifest.get_chunk(digest, "plain") is not None

    def test_mirror_written_and_repaired(self, env):
        env.cfg.secondary_ssd_path = str(env.mirror)
        data = b"mirror content" * 80
        digest = _sha(data)
        env.store.store_chunk(digest, data)
        rel = chunk_rel_path(digest, "plain")
        assert (env.ssd / rel).exists()
        assert (env.mirror / rel).exists()

        (env.mirror / rel).unlink()
        env.store.get_existing(digest, "plain")
        assert (env.mirror / rel).exists()

        (env.ssd / rel).unlink()
        assert env.store.read_chunk(digest, "plain", roots=[env.ssd, env.mirror]) == data
        (env.mirror / rel).unlink()
        with pytest.raises(FileNotFoundError):
            env.store.read_chunk(digest, "plain", roots=[env.ssd, env.mirror])

    def test_corrupt_chunk_files_fail(self, env):
        data = b"tamper target" * 100
        digest = _sha(data)
        env.store.store_chunk(digest, data)
        path = env.ssd / chunk_rel_path(digest, "plain")
        blob = bytearray(path.read_bytes())
        blob[-1] ^= 0xFF
        path.write_bytes(bytes(blob))
        with pytest.raises(RuntimeError):
            env.store.read_chunk(digest, "plain")

        path.write_bytes(b"GB")
        with pytest.raises(RuntimeError, match="too short"):
            env.store.read_chunk(digest, "plain")
        path.write_bytes(b"NOPE1" + b"\x01\x00" + b"\x00" * 8)
        with pytest.raises(RuntimeError, match="bad header"):
            env.store.read_chunk(digest, "plain")
        path.unlink()
        with pytest.raises(FileNotFoundError):
            env.store.verify_chunk_file(env.ssd, digest, "plain")

    def test_chunk_path_validation(self):
        with pytest.raises(ValueError):
            chunk_rel_path("abc", "plain")
        with pytest.raises(ValueError):
            chunk_rel_path("0" * 64, "bad/fp")
        assert chunk_rel_path("a" * 64, "plain") == Path(
            ".ghostbackup/chunks/plain/aa/" + "a" * 64 + ".gbc"
        )

    def test_delete_chunk_files_and_empty_dirs(self, env):
        data = b"cleanup"
        digest = _sha(data)
        env.store.store_chunk(digest, data)
        env.store.delete_chunk_files(digest, "plain")
        assert not (env.ssd / chunk_rel_path(digest, "plain")).exists()
        remove_empty_dirs(env.ssd)
        assert (env.ssd / CHUNK_DIR).exists()
        assert not list((env.ssd / CHUNK_DIR).rglob("*.gbc"))
        remove_empty_dirs(env.tmp / "no_chunks_dir")

    def test_compression_helpers_and_iter_chunks(self, env):
        data = b"chunk me" * 5000
        compressed = compress_chunk(data, 3)
        assert len(compressed) < len(data)
        assert decompress_chunk(compressed, len(data)) == data
        with pytest.raises(ValueError):
            decompress_chunk(compressed, len(data) + 1)

        file_path = env.tmp / "file.bin"
        file_path.write_bytes(data)
        chunks = list(iter_file_chunks(str(file_path), 4096))
        assert len(chunks) > 1
        assert b"".join(chunk for _, chunk in chunks) == data
        for digest, chunk in chunks:
            assert digest == _sha(chunk)
        empty_file = env.tmp / "empty.bin"
        empty_file.write_bytes(b"")
        assert list(iter_file_chunks(str(empty_file), AVG_CHUNK_BYTES)) == []

    def test_missing_engine_raises(self, env, monkeypatch):
        monkeypatch.setattr(chunk_store, "_engine", None)
        with pytest.raises(RuntimeError, match="Storage engine"):
            next(iter_file_chunks("x"))
        with pytest.raises(RuntimeError, match="Storage engine"):
            compress_chunk(b"x", 3)
        with pytest.raises(RuntimeError, match="Storage engine"):
            decompress_chunk(b"x", 1)


class TestRecipes:
    def test_write_and_load_recipe_with_mirror(self, env):
        dest = env.tmp / "run_1" / "invoice.xlsx"
        mirror = env.mirror / "run_1" / "invoice.xlsx"
        recipe = {
            "format": RECIPE_FORMAT,
            "file_hash": "abcd1234",
            "size": 30,
            "chunks": [
                {"hash": "a" * 64, "key_fingerprint": "plain", "size": 10},
                {"hash": "b" * 64, "key_fingerprint": "plain", "size": 20},
            ],
        }
        write_recipe(dest, recipe, mirror)
        assert dest.exists() and mirror.exists()
        loaded = load_recipe(dest)
        assert loaded["format"] == RECIPE_FORMAT
        assert loaded["file_hash"] == "abcd1234"
        assert loaded["size"] == 30
        assert len(loaded["chunks"]) == 2

    @pytest.mark.parametrize(
        "body",
        [
            "not json",
            json.dumps({"format": "wrong"}),
            json.dumps({"format": RECIPE_FORMAT, "chunks": "bad"}),
            json.dumps({
                "format": RECIPE_FORMAT,
                "chunks": [{"hash": "short", "key_fingerprint": "plain", "size": 1}],
            }),
            json.dumps({
                "format": RECIPE_FORMAT,
                "chunks": [{"hash": "a" * 64, "key_fingerprint": "Bad!", "size": 1}],
            }),
            json.dumps({
                "format": RECIPE_FORMAT,
                "chunks": [{"hash": "a" * 64, "key_fingerprint": "plain", "size": -1}],
            }),
            json.dumps({"format": RECIPE_FORMAT, "chunks": [], "size": "big"}),
        ],
    )
    def test_invalid_recipe_rejected(self, tmp_path, body):
        path = tmp_path / "recipe"
        path.write_text(body, encoding="utf-8")
        with pytest.raises(RuntimeError):
            load_recipe(path)

    def test_missing_recipe_rejected(self, tmp_path):
        with pytest.raises(RuntimeError, match="Could not read"):
            load_recipe(tmp_path / "missing")


class TestManifestChunkBookkeeping:
    def test_chunk_rows_and_file_chunk_refs(self, env):
        manifest = env.manifest
        run = manifest.create_run(full_backup=True)
        assert run is not None
        chunk_hash = "c" * 64
        manifest.add_chunk(chunk_hash, "plain", 100, 40, 1)
        assert manifest.get_chunk(chunk_hash, "plain")["original_size"] == 100
        empty = manifest.get_unreferenced_chunks()
        assert len(empty) == 1

        meta1 = {
            "source_label": "Docs", "name": "a.bin",
            "original_path": "/src/a.bin", "size": 100, "xxhash": "h1",
            "storage_format": "chunked",
            "chunks": [{"hash": chunk_hash, "key_fingerprint": "plain", "size": 100}],
        }
        meta2 = dict(meta1, name="b.bin", original_path="/src/b.bin", xxhash="h2")
        file_id1 = manifest.record_file(run, meta1, "/ssd/a.bin")
        file_id2 = manifest.record_file(run, meta2, "/ssd/b.bin")
        assert file_id1 is not None and file_id2 is not None
        assert manifest.get_unreferenced_chunks() == []
        assert manifest.remove_file_chunks_by_backup_path("/ssd/a.bin") == 1
        assert manifest.get_unreferenced_chunks() == []
        assert manifest.remove_file_chunks_by_backup_path("/ssd/b.bin") == 1
        assert len(manifest.get_unreferenced_chunks()) == 1
        assert manifest.delete_chunks([(chunk_hash, "plain")]) == 1
        assert manifest.get_chunk(chunk_hash, "plain") is None
        assert manifest.delete_chunks([]) == 0

    def test_file_rows_store_format_and_prune_selects_it(self, env):
        manifest = env.manifest
        run1 = manifest.create_run(full_backup=True)
        assert run1 is not None
        meta = {
            "source_label": "Docs", "name": "a.bin",
            "original_path": "/src/a.bin", "size": 10, "xxhash": "h1",
            "storage_format": "chunked", "chunks": [],
        }
        manifest.record_file(run1, meta, "/ssd/run_1/a.bin")
        manifest.flush()
        rows = manifest.get_files(run1)
        assert rows[0]["storage_format"] == "chunked"
        manifest.finalize_run(run1, {"status": "success"})
        run2 = manifest.create_run(full_backup=False)
        assert run2 is not None
        manifest.record_file(run2, dict(meta, xxhash="h2"), "/ssd/run_2/a.bin")
        manifest.flush()
        manifest.finalize_run(run2, {"status": "success"})
        old = manifest.get_backup_files_for_prune("Docs", "2999-01-01")
        assert len(old) == 1
        assert old[0]["storage_format"] == "chunked"
        latest = manifest.get_latest_backed_up_files_for_source("Docs")
        assert latest[0]["storage_format"] == "chunked"
