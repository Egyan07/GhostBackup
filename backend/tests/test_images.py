"""Tests for full disk image creation, verification, restore, and store integration."""

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from cryptography.fernet import Fernet

import images as images_mod
import syncer as syncer_mod
from cloud import CloudSyncer
from config import ConfigManager
from manifest import ManifestDB
from ransomware import activate_pause
from syncer import LocalSyncer

from tests.fake_s3 import FakeS3Server

pytestmark = pytest.mark.skipif(
    not __import__("chunk_store").storage_available(),
    reason="Rust storage engine is not built",
)

DEVICE = r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy7"
BLOCK = 4096


def _set_secrets(monkeypatch, key: bytes | None, cloud_secret: str = "test-secret"):
    def fake_get_secret(username: str, env_var: str) -> str:
        if username == "encryption_key":
            return key.decode() if key else ""
        if username == "hkdf_salt":
            return "images-test-salt"
        if username == "cloud_secret_access_key":
            return cloud_secret
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get_secret))


class FakeHelper:
    def __init__(
        self,
        sources: dict[tuple, bytes],
        target_path: Path | None = None,
        target_size: int | None = None,
    ):
        self.sources = sources
        self.target_path = target_path
        self.target_size = target_size
        self.opened: list[dict] = []
        self.closed = False
        self.writes: list[tuple[int, int]] = []
        self.zeroes: list[tuple[int, int]] = []
        self._file = None
        self._open_size = 0

    def read(self, source, *, disk=None, device=None, offset=0, length=0):
        key = (source, disk if source == "disk" else device)
        data = self.sources.get(key)
        if data is None:
            raise images_mod.ImageError(f"missing fake source {key}")
        chunk = data[offset : offset + length]
        if len(chunk) != length:
            raise images_mod.ImageError("short fake read")
        return bytes(chunk)

    def open_target(self, kind, *, size, disk=None, volumes=None, path=None):
        self.opened.append(
            {"kind": kind, "size": size, "disk": disk, "volumes": volumes, "path": path}
        )
        if kind == "disk":
            if self.target_path is None or not self.target_path.exists():
                raise images_mod.ImageError("fake disk target is missing")
            self._file = open(self.target_path, "r+b")
            self._open_size = (
                self.target_size
                if self.target_size is not None
                else self.target_path.stat().st_size
            )
            target_size = self._open_size
        else:
            assert self.target_path is not None
            self._file = open(self.target_path, "w+b")
            self._file.truncate(size)
            self._open_size = size
        return {"ok": True, "target_size": self._open_size}

    def write(self, offset, data):
        assert self._file is not None
        self._file.seek(offset)
        self._file.write(data)
        self.writes.append((offset, len(data)))

    def zero(self, offset, length):
        assert self._file is not None
        self._file.seek(offset)
        remaining = length
        zeros = b"\x00" * 65536
        while remaining > 0:
            take = min(remaining, len(zeros))
            self._file.write(zeros[:take])
            remaining -= take
        self.zeroes.append((offset, length))

    def close_target(self):
        if self._file is not None:
            self._file.flush()
            self._file.close()
            self._file = None

    def close(self):
        self.closed = True
        self.close_target()


def _nonzero(tag: int, size: int = BLOCK) -> bytes:
    pattern = bytes([(tag + i) % 251 + 1 for i in range(256)])
    return (pattern * (size // 256 + 1))[:size]


@pytest.fixture()
def image_env(tmp_path, monkeypatch):
    monkeypatch.setattr(images_mod, "IMAGE_BLOCK_BYTES", BLOCK)
    monkeypatch.setattr(images_mod, "IMAGE_CHUNK_AVG", BLOCK)
    root = tmp_path / "env"
    root.mkdir()
    ssd = root / "ssd"
    ssd.mkdir()
    key = Fernet.generate_key()
    _set_secrets(monkeypatch, key)
    config_data = {
        "ssd_path": str(ssd),
        "encryption": {"enabled": True},
        "schedule": {
            "time": "08:00", "timezone": "Europe/London",
            "max_job_minutes": 240, "retry_count": 3, "retry_delay_minutes": 30,
        },
        "performance": {"concurrency": 1, "max_file_size_gb": 5, "chunk_size_mb": 4},
        "backup": {
            "verify_checksums": True, "vss_enabled": True,
            "dedup_enabled": True, "compression_level": 3, "exclude_patterns": [],
        },
        "retention": {
            "daily_days": 0, "weekly_days": 0, "guard_days": 0,
            "immutable_days": 0, "auto_prune": False,
        },
        "sources": [],
    }
    config_path = root / "config.yaml"
    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    cfg = ConfigManager(config_path=config_path)
    manifest = ManifestDB(root / "manifest.db")
    syncer = LocalSyncer(cfg, manifest)
    yield SimpleNamespace(root=root, ssd=ssd, cfg=cfg, manifest=manifest, syncer=syncer, key=key)
    try:
        manifest.close()
    except Exception:
        pass


def _disk_layout() -> tuple[list[dict], dict[tuple, bytes], bytes]:
    """One 32 KiB disk: raw boot partition, mounted volume, raw data, raw tail."""
    size = 8 * BLOCK
    p1 = _nonzero(1)                 # raw block 0
    shadow = _nonzero(2) + bytes(BLOCK) + _nonzero(3)
    p3 = _nonzero(4) + bytes(BLOCK)
    tail = bytes(2 * BLOCK)
    raw_disk = bytearray(size)
    raw_disk[0:BLOCK] = p1
    raw_disk[BLOCK : 4 * BLOCK] = b"\x5a" * (3 * BLOCK)  # must NOT be used for mounted volume
    raw_disk[4 * BLOCK : 6 * BLOCK] = p3
    raw_disk[6 * BLOCK : 8 * BLOCK] = tail
    expected = p1 + shadow + p3 + tail
    disks = [
        {
            "disk": 0,
            "model": "Test SSD",
            "serial": "SN-1",
            "size": size,
            "sector_size": 512,
            "is_system": True,
            "partition_style": "GPT",
            "partitions": [
                {"number": 1, "offset": 0, "size": BLOCK, "drive": "", "type": "System"},
                {"number": 2, "offset": BLOCK, "size": 3 * BLOCK, "drive": "C:", "type": "Basic"},
                {"number": 3, "offset": 4 * BLOCK, "size": 2 * BLOCK, "drive": "", "type": "Basic"},
            ],
        }
    ]
    sources = {("disk", 0): bytes(raw_disk), ("shadow", DEVICE): shadow}
    return disks, sources, expected


def _create(env, helper=None, calls=None, **kwargs):
    disks, sources, _ = _disk_layout()
    snap_calls = calls if calls is not None else {"created": [], "deleted": []}

    def snap_create(volume):
        snap_calls["created"].append(volume)
        return {"id": "snap-1", "device": DEVICE}

    def snap_delete(snap_id):
        snap_calls["deleted"].append(snap_id)

    active_helper = helper or FakeHelper(sources)
    image = images_mod.create_image(
        env.cfg,
        env.manifest,
        env.syncer,
        helper=active_helper,
        disk_listing=lambda: disks,
        snapshot_create=snap_create,
        snapshot_delete=snap_delete,
        **kwargs,
    )
    return image, sources, snap_calls


class TestListDisks:
    def test_normalises_powershell_payload(self):
        payload = {
            "disks": [
                {
                    "Number": 1, "FriendlyName": "Disk B", "SerialNumber": "B1",
                    "Size": 200, "IsSystem": False, "PartitionStyle": "GPT",
                    "LogicalSectorSize": 4096,
                },
                {
                    "Number": 0, "FriendlyName": "Disk A", "SerialNumber": "A1",
                    "Size": 100, "IsSystem": True, "PartitionStyle": "MBR",
                    "LogicalSectorSize": None,
                },
            ],
            "partitions": [
                {"DiskNumber": 0, "PartitionNumber": 2, "DriveLetter": "c", "Offset": 50, "Size": 50, "Type": "Basic"},
                {"DiskNumber": 0, "PartitionNumber": 1, "DriveLetter": None, "Offset": 1, "Size": 49, "Type": "System"},
                {"DiskNumber": 1, "PartitionNumber": 1, "DriveLetter": "D:", "Offset": 0, "Size": 200, "Type": "Basic"},
            ],
        }
        disks = images_mod._normalise_disks_payload(payload)
        assert [d["disk"] for d in disks] == [0, 1]
        assert disks[0]["is_system"] is True
        assert disks[0]["sector_size"] == 512
        assert disks[1]["sector_size"] == 4096
        assert [p["number"] for p in disks[0]["partitions"]] == [1, 2]
        assert disks[0]["partitions"][1]["drive"] == "C:"
        assert disks[1]["partitions"][0]["drive"] == "D:"

    def test_normalises_single_disk_object(self, monkeypatch):
        output = json.dumps(
            {
                "disks": {
                    "Number": 0, "FriendlyName": "Solo", "SerialNumber": "S",
                    "Size": 4096, "IsSystem": True, "PartitionStyle": "GPT",
                    "LogicalSectorSize": 512,
                },
                "partitions": {
                    "DiskNumber": 0, "PartitionNumber": 1, "DriveLetter": "C",
                    "Offset": 0, "Size": 4096, "Type": "Basic",
                },
            }
        )
        monkeypatch.setattr(images_mod.os, "name", "nt")
        monkeypatch.setattr(
            images_mod.subprocess, "run",
            lambda *a, **k: SimpleNamespace(returncode=0, stdout=output, stderr=""),
        )
        disks = images_mod.list_disks()
        assert len(disks) == 1
        assert disks[0]["partitions"][0]["drive"] == "C:"

    def test_list_disks_errors_and_non_windows(self, monkeypatch):
        monkeypatch.setattr(images_mod.os, "name", "posix")
        assert images_mod.list_disks() == []
        monkeypatch.setattr(images_mod.os, "name", "nt")
        monkeypatch.setattr(
            images_mod.subprocess, "run",
            lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="no access"),
        )
        with pytest.raises(images_mod.ImageError, match="no access"):
            images_mod.list_disks()
        monkeypatch.setattr(
            images_mod.subprocess, "run",
            lambda *a, **k: SimpleNamespace(returncode=0, stdout="not json", stderr=""),
        )
        with pytest.raises(images_mod.ImageError, match="Could not read the disk list"):
            images_mod.list_disks()


class TestCreateImage:
    def test_create_stores_encrypted_chunks_recipe_and_uses_vss_shadow(self, image_env):
        image, _, calls = _create(image_env)
        assert image["status"] == "success"
        assert image["source_disk"] == 0
        assert image["disk_model"] == "Test SSD"
        assert image["disk_serial"] == "SN-1"
        assert image["disk_size"] == 8 * BLOCK
        assert image["partition_style"] == "GPT"
        assert image["data_bytes"] == 4 * BLOCK
        assert image["chunks_count"] > 0
        assert calls == {"created": ["C:\\"], "deleted": ["snap-1"]}

        recipe_path = Path(image["recipe_path"])
        assert recipe_path.is_file()
        raw_recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
        assert raw_recipe["disk_model"] == "Test SSD"
        assert raw_recipe["disk_serial"] == "SN-1"
        assert raw_recipe["hkdf_salt"] == "aW1hZ2VzLXRlc3Qtc2FsdA=="
        assert raw_recipe["created_at"]
        recipe = images_mod._parse_image_recipe(recipe_path.read_bytes())
        assert recipe["disk_size"] == 8 * BLOCK
        assert recipe["extents"] == [
            {"disk_offset": 0, "length": 2 * BLOCK, "stream_offset": 0},
            {"disk_offset": 3 * BLOCK, "length": 2 * BLOCK, "stream_offset": 2 * BLOCK},
        ]
        chunks = image_env.manifest.get_image_chunks(image["id"])
        assert len(chunks) == len(recipe["chunks"]) == image["chunks_count"]
        assert all(c["key_fingerprint"] != "plain" for c in chunks)
        for entry in chunks:
            rel = __import__("chunk_store").chunk_rel_path(entry["chunk_hash"], entry["key_fingerprint"])
            assert (image_env.ssd / rel).is_file()

    def test_progress_callback_runs(self, image_env):
        seen: list[tuple[int, int]] = []
        image, _, _ = _create(image_env, progress=lambda d, t: seen.append((d, t)))
        assert image["status"] == "success"
        assert seen and seen[-1] == (8 * BLOCK, 8 * BLOCK)

    def test_paused_blocks_image_creation(self, image_env):
        activate_pause(image_env.manifest, ["ransomware test"])
        with pytest.raises(images_mod.ImageError, match="paused"):
            _create(image_env)

    def test_failure_marks_image_failed_and_deletes_snapshot(self, image_env):
        class BrokenHelper(FakeHelper):
            def read(self, *a, **k):
                raise images_mod.ImageError("read failed")

        disks, sources, _ = _disk_layout()
        broken = BrokenHelper(sources)
        calls = {"created": [], "deleted": []}
        with pytest.raises(images_mod.ImageError, match="read failed"):
            _create(image_env, helper=broken, calls=calls)
        assert calls["created"] == ["C:\\"]
        assert calls["deleted"] == ["snap-1"]
        rows = image_env.manifest.list_images()
        assert rows and rows[0]["status"] == "failed"
        assert "read failed" in rows[0]["error"]

    def test_select_source_disk_errors(self, image_env):
        disks, sources, _ = _disk_layout()
        helper = FakeHelper(sources)
        with pytest.raises(images_mod.ImageError, match="not found"):
            images_mod._select_source_disk(disks, 9)
        with pytest.raises(images_mod.ImageError, match="No physical disks"):
            images_mod._select_source_disk([], None)
        no_system = [{**disks[0], "is_system": False}]
        with pytest.raises(images_mod.ImageError, match="system disk"):
            images_mod._select_source_disk(no_system, None)
        disk = images_mod._select_source_disk(disks, 0)
        assert disk["disk"] == 0
        assert helper.read("disk", disk=0, offset=0, length=BLOCK) == sources[("disk", 0)][:BLOCK]

    def test_build_regions_rejects_overlap_and_bad_partitions(self):
        disk = {
            "size": 4 * BLOCK,
            "partitions": [
                {"offset": 0, "size": 2 * BLOCK, "drive": ""},
                {"offset": BLOCK, "size": 2 * BLOCK, "drive": ""},
            ],
        }
        with pytest.raises(images_mod.ImageError, match="overlap"):
            images_mod._build_regions(disk, source_disk=0, snapshot_create=lambda v: {})
        bad = {
            "size": 2 * BLOCK,
            "partitions": [{"offset": BLOCK, "size": 2 * BLOCK, "drive": ""}],
        }
        with pytest.raises(images_mod.ImageError, match="outside"):
            images_mod._build_regions(bad, source_disk=0, snapshot_create=lambda v: {})

    def test_vss_failure_aborts_cleanly(self, image_env):
        disks, sources, _ = _disk_layout()

        def failed_snapshot(volume):
            raise RuntimeError("VSS service is not running")

        with pytest.raises(images_mod.ImageError, match="VSS service"):
            images_mod.create_image(
                image_env.cfg, image_env.manifest, image_env.syncer,
                helper=FakeHelper(sources), disk_listing=lambda: disks,
                snapshot_create=failed_snapshot, snapshot_delete=lambda _id: None,
            )
        assert image_env.manifest.list_images() == []


class TestVerifyAndRestore:
    def test_restore_to_file_round_trip_and_verify(self, image_env, tmp_path):
        image, _, _ = _create(image_env)
        verified = images_mod.verify_image(
            image_env.cfg, image_env.manifest, image_env.syncer, image["id"]
        )
        assert verified["verified"] is True
        assert verified["chunks"] == image["chunks_count"]
        assert image_env.manifest.get_image(image["id"])["verified_at"]

        target = tmp_path / "restore.img"
        helper = FakeHelper({}, target_path=target)
        result = images_mod.restore_to_file(
            image_env.cfg, image_env.manifest, image_env.syncer,
            image["id"], str(target), helper=helper,
        )
        _, _, expected = _disk_layout()
        assert target.read_bytes() == expected
        assert result["restored_bytes"] == len(expected)

    def test_verify_detects_damaged_chunk(self, image_env, tmp_path):
        image, _, _ = _create(image_env)
        recipe = images_mod._parse_image_recipe(Path(image["recipe_path"]).read_bytes())
        first = recipe["chunks"][0]
        rel = __import__("chunk_store").chunk_rel_path(first["hash"], first["key_fingerprint"])
        chunk_file = image_env.ssd / rel
        chunk_file.write_bytes(b"broken")
        with pytest.raises(images_mod.ImageError, match="damaged"):
            images_mod.verify_image(
                image_env.cfg, image_env.manifest, image_env.syncer, image["id"]
            )

    @pytest.mark.skipif(sys.platform != "win32", reason="Recovery tool binary is Windows only")
    def test_recovery_tool_restores_python_created_image(self, image_env, tmp_path):
        repo = Path(__file__).resolve().parents[2]
        candidates = [
            repo / "recovery-tool" / "target" / "release" / "ghostbackup-recovery.exe",
            repo / "recovery-tool" / "target" / "debug" / "ghostbackup-recovery.exe",
        ]
        exe = next((p for p in candidates if p.is_file()), None)
        if exe is None:
            pytest.skip("Recovery tool is not built")
        image, _, _ = _create(image_env)
        _, _, expected = _disk_layout()

        target = tmp_path / "recovery-target.img"
        ok = subprocess.run(
            [
                str(exe),
                "--store", str(image_env.ssd),
                "--image", str(image["id"]),
                "--target-file", str(target),
                "--key", image_env.key.decode(),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert ok.returncode == 0, ok.stderr
        assert target.read_bytes() == expected

        wrong_target = tmp_path / "recovery-wrong-key.img"
        wrong = subprocess.run(
            [
                str(exe),
                "--store", str(image_env.ssd),
                "--image", str(image["id"]),
                "--target-file", str(wrong_target),
                "--key", Fernet.generate_key().decode(),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert wrong.returncode != 0
        assert "Wrong encryption key" in wrong.stderr
        assert not wrong_target.exists()

    def test_restore_to_disk_safety_and_round_trip(self, image_env, tmp_path):
        image, _, _ = _create(image_env)
        _, _, expected = _disk_layout()
        image_size = len(expected)

        target = tmp_path / "spare-hdd.img"
        target.write_bytes(b"\xaa" * (image_size + BLOCK))
        target_disk = {
            "disk": 1,
            "model": "Spare HDD",
            "serial": "SPARE-1",
            "size": image_size + BLOCK,
            "sector_size": 512,
            "is_system": False,
            "partition_style": "GPT",
            "partitions": [{"number": 1, "offset": 0, "size": image_size, "drive": "E:", "type": "Basic"}],
        }
        disks = [target_disk]

        with pytest.raises(images_mod.ImageError, match="confirm"):
            images_mod.restore_to_disk(
                image_env.cfg, image_env.manifest, image_env.syncer,
                image["id"], 1, 2, helper=FakeHelper({}, target_path=target),
                disk_listing=lambda: disks,
            )
        with pytest.raises(images_mod.ImageError, match="holds the running Windows"):
            images_mod.restore_to_disk(
                image_env.cfg, image_env.manifest, image_env.syncer,
                image["id"], 0, 0, helper=FakeHelper({}, target_path=target),
                disk_listing=lambda: [{**target_disk, "disk": 0, "is_system": True}],
            )
        with pytest.raises(images_mod.ImageError, match="smaller"):
            images_mod.restore_to_disk(
                image_env.cfg, image_env.manifest, image_env.syncer,
                image["id"], 1, 1, helper=FakeHelper({}, target_path=target),
                disk_listing=lambda: [{**target_disk, "size": image_size - 1}],
            )
        helper = FakeHelper({}, target_path=target)
        result = images_mod.restore_to_disk(
            image_env.cfg, image_env.manifest, image_env.syncer,
            image["id"], 1, 1, helper=helper, disk_listing=lambda: disks,
        )
        assert helper.opened[0]["kind"] == "disk"
        assert helper.opened[0]["volumes"] == ["E:"]
        assert target.read_bytes() == expected + bytes(BLOCK)
        assert result["restored_bytes"] == image_size

    def test_vhdx_restore_removes_partial_file_on_failure(self, image_env, tmp_path):
        image, _, _ = _create(image_env)
        target = tmp_path / "restore.vhdx"

        class FailingHelper(FakeHelper):
            def write(self, offset, data):
                raise images_mod.ImageError("write failed")

        with pytest.raises(images_mod.ImageError, match="write failed"):
            images_mod.restore_to_file(
                image_env.cfg, image_env.manifest, image_env.syncer,
                image["id"], str(target), kind="vhdx",
                helper=FailingHelper({}, target_path=target),
            )
        assert not target.exists()

    def test_restore_to_file_path_checks(self, image_env, tmp_path):
        image, _, _ = _create(image_env)
        with pytest.raises(images_mod.ImageError, match="absolute"):
            images_mod.restore_to_file(
                image_env.cfg, image_env.manifest, image_env.syncer,
                image["id"], "relative.img", helper=FakeHelper({}),
            )
        with pytest.raises(images_mod.ImageError, match="absolute"):
            images_mod.restore_to_file(
                image_env.cfg, image_env.manifest, image_env.syncer,
                image["id"], "relative.vhdx", kind="vhdx", helper=FakeHelper({}),
            )
        with pytest.raises(images_mod.ImageError, match="not found"):
            images_mod.restore_to_file(
                image_env.cfg, image_env.manifest, image_env.syncer,
                999, str(tmp_path / "x.img"), helper=FakeHelper({}),
            )

    def test_parse_recipe_rejects_bad_data(self):
        with pytest.raises(images_mod.ImageError, match="format"):
            images_mod._parse_image_recipe(b"{}")
        bad = {
            "format": images_mod.RECIPE_FORMAT, "disk_size": 100, "sector_size": 512,
            "extents": [{"disk_offset": 0, "length": 10, "stream_offset": 0}],
            "chunks": [{"hash": "a" * 64, "key_fingerprint": "plain", "size": 5}],
        }
        with pytest.raises(images_mod.ImageError, match="chunks do not match"):
            images_mod._parse_image_recipe(json.dumps(bad).encode())

    def test_image_error_wrapping_and_missing_recipe(self, image_env, tmp_path):
        image, _, _ = _create(image_env)
        image["recipe_path"] = str(tmp_path / "missing.json")
        with pytest.raises(images_mod.ImageError, match="missing"):
            images_mod._load_image_recipe(image_env.manifest, image)

    def test_helper_path_and_launch_errors(self, monkeypatch, tmp_path):
        monkeypatch.delenv("GHOSTBACKUP_IMAGING_HELPER", raising=False)
        monkeypatch.setattr(images_mod, "__file__", str(tmp_path / "backend" / "images.py"))
        with pytest.raises(images_mod.ImageError, match="not built"):
            images_mod.helper_path()
        exe = tmp_path / "ghostbackup-imaging.exe"
        exe.write_bytes(b"x")
        monkeypatch.setenv("GHOSTBACKUP_IMAGING_HELPER", str(exe))
        assert images_mod.helper_path() == exe
        monkeypatch.setattr(images_mod, "_launch_helper", lambda *a, **k: (_ for _ in ()).throw(images_mod.ImageError("Administrator approval was cancelled")))
        with pytest.raises(images_mod.ImageError, match="cancelled"):
            images_mod.ImagingHelper(exe)


class TestCloudAndPruneIntegration:
    def test_prune_gc_keeps_image_chunks_and_cloud_uploads_images(self, image_env, monkeypatch):
        s3 = FakeS3Server("test-bucket").start()
        try:
            monkeypatch.setattr(
                syncer_mod, "AVG_CHUNK_BYTES", 4096
            )
            _set_secrets(monkeypatch, image_env.key)
            image, _, _ = _create(image_env)
            env = image_env
            env.cfg.update({
                "cloud_enabled": True,
                "cloud_endpoint": s3.url,
                "cloud_region": "auto",
                "cloud_bucket": "test-bucket",
                "cloud_prefix": "ghostbackup",
                "cloud_access_key_id": "AKID",
                "cloud_path_style": True,
                "cloud_allow_http": True,
                "cloud_sync_after_backup": True,
            })
            # prune garbage collection must not remove image chunks
            assert env.syncer._collect_garbage_chunks() == 0
            chunks = env.manifest.get_image_chunks(image["id"])
            for entry in chunks:
                rel = __import__("chunk_store").chunk_rel_path(
                    entry["chunk_hash"], entry["key_fingerprint"]
                )
                assert (env.ssd / rel).is_file()

            result = CloudSyncer(env.cfg, env.manifest, env.syncer).sync()
            keys = [k for k in s3.objects if k.startswith("ghostbackup/")]
            assert f"ghostbackup/images/image_{image['id']}.json" in keys
            for entry in chunks:
                rel = __import__("chunk_store").chunk_rel_path(
                    entry["chunk_hash"], entry["key_fingerprint"]
                )
                cloud_key = "ghostbackup/" + rel.as_posix().removeprefix(".ghostbackup/")
                assert cloud_key in keys
            assert result["uploaded_chunks"] >= len(chunks)
        finally:
            s3.stop()

    def test_cloud_snapshot_filter_keeps_only_live_images(self, image_env, tmp_path):
        image, _, _ = _create(image_env)
        snap = tmp_path / "manifest.db"
        image_env.manifest.snapshot_to(snap)
        CloudSyncer._filter_snapshot_manifest(snap, set(), {image["id"]})
        check = ManifestDB(snap)
        try:
            rows = check.list_images()
            assert [r["id"] for r in rows] == [image["id"]]
            assert len(check.get_image_chunks(image["id"])) == image["chunks_count"]
            assert check.get_unreferenced_chunks() == []
        finally:
            check.close()
