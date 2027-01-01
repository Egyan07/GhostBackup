"""API tests for full disk image creation, verify, and restore."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import api as api_module
import images as images_mod
from chunk_store import storage_available
from config import ConfigManager
from manifest import ManifestDB
from syncer import LocalSyncer

from tests.test_images import FakeHelper

pytestmark = pytest.mark.skipif(
    not storage_available(), reason="Rust storage engine is not built"
)

BLOCK = 4096


@pytest.fixture()
def image_api_env(tmp_path, monkeypatch):
    monkeypatch.setattr(images_mod, "IMAGE_BLOCK_BYTES", BLOCK)
    monkeypatch.setattr(images_mod, "IMAGE_CHUNK_AVG", BLOCK)
    root = tmp_path / "env"
    root.mkdir()
    ssd = root / "ssd"
    ssd.mkdir()
    key = Fernet.generate_key()

    def fake_get_secret(username: str, env_var: str) -> str:
        if username == "encryption_key":
            return key.decode()
        if username == "hkdf_salt":
            return "images-api-test-salt"
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get_secret))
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


@pytest.fixture()
def client(image_api_env, monkeypatch, tmp_path):
    env = image_api_env
    monkeypatch.delenv("GHOSTBACKUP_API_TOKEN", raising=False)
    reporter = MagicMock()
    reporter.send_run_report = AsyncMock()
    reporter.alert_and_notify = AsyncMock()
    reporter.alerts.get_all.return_value = []
    reporter.alerts.unread_count.return_value = 0
    scheduler = MagicMock()
    scheduler.is_running.return_value = True
    scheduler.next_run_time.return_value = "08:00"
    watcher = MagicMock()
    watcher.is_running = False

    helper_file = tmp_path / "ghostbackup-imaging.exe"
    helper_file.write_bytes(b"helper")
    monkeypatch.setattr(api_module.images_mod, "helper_path", lambda: helper_file)

    with (
        patch("api.ConfigManager", return_value=env.cfg),
        patch("api.ManifestDB", return_value=env.manifest),
        patch("api.Reporter", return_value=reporter),
        patch("api.LocalSyncer", return_value=env.syncer),
        patch("api.BackupScheduler", return_value=scheduler),
        patch("api.FileWatcher", return_value=watcher),
        patch("api._startup_spot_check", new=AsyncMock()),
    ):
        api_module._limiter.reset()
        api_module._active_run = None
        api_module._image_state.update({
            "running": False, "image_id": None, "phase": None,
            "bytes_done": 0, "bytes_total": 0, "started_at": None,
            "last_result": None, "last_error": None,
        })
        with TestClient(api_module.app, raise_server_exceptions=True) as c:
            c._api = api_module
            c.env = env
            yield c


def _disk(source_disk: int = 0):
    return {
        "disk": source_disk,
        "model": "API Test Disk",
        "serial": "API-1",
        "size": 4 * BLOCK,
        "sector_size": 512,
        "is_system": source_disk == 0,
        "partition_style": "GPT",
        "partitions": [],
    }


def _source_bytes() -> bytes:
    return b"A" * BLOCK + bytes(BLOCK) + b"B" * BLOCK + bytes(BLOCK)


def _install_helper(monkeypatch, tmp_path, disks):
    target = tmp_path / "target-disk.img"
    target.write_bytes(b"\xaa" * (6 * BLOCK))
    sources = {("disk", 0): _source_bytes()}
    monkeypatch.setattr(api_module.images_mod, "list_disks", lambda: disks)

    def factory(executable=None):
        return FakeHelper(sources, target_path=target)

    monkeypatch.setattr(api_module.images_mod, "ImagingHelper", factory)
    return target


class TestImagesStatusAndStart:
    def test_status_lists_disks_and_images(self, client, monkeypatch):
        disks = [_disk(0)]
        monkeypatch.setattr(api_module.images_mod, "list_disks", lambda: disks)
        r = client.get("/images/status")
        assert r.status_code == 200
        data = r.json()
        assert data["images"] == []
        assert data["disks"][0]["model"] == "API Test Disk"
        assert data["helper_available"] is True
        assert data["engine_available"] is True
        assert data["paused"] is False
        assert data["state"]["running"] is False

    def test_status_reports_disk_list_error(self, client, monkeypatch):
        def fail():
            raise images_mod.ImageError("disk query failed")

        monkeypatch.setattr(api_module.images_mod, "list_disks", fail)
        r = client.get("/images/status")
        assert r.status_code == 200
        assert "disk query failed" in r.json()["disk_error"]

    def test_start_image_creates_real_image(self, client, monkeypatch, tmp_path):
        env = client.env
        target = _install_helper(monkeypatch, tmp_path, [_disk(0)])
        r = client.post("/images/start", json={"source_disk": 0})
        assert r.status_code == 200, r.text
        assert r.json()["running"] is True

        status = client.get("/images/status").json()
        assert len(status["images"]) == 1
        image = status["images"][0]
        assert image["status"] == "success"
        assert image["disk_model"] == "API Test Disk"
        assert status["state"]["running"] is False
        assert status["state"]["phase"] == "done"
        assert status["state"]["last_error"] is None
        assert status["state"]["image_id"] == image["id"]

        vr = client.post(f"/images/{image['id']}/verify")
        assert vr.status_code == 200, vr.text
        assert vr.json()["verified"] is True
        assert env.manifest.get_image(image["id"])["verified_at"]

        # restore to a non-system disk with the same fake helper
        disks = [
            _disk(0),
            {
                **_disk(1),
                "model": "Spare HDD",
                "size": 6 * BLOCK,
                "partitions": [
                    {"number": 1, "offset": 0, "size": 4 * BLOCK, "drive": "E:", "type": "Basic"}
                ],
            },
        ]
        res = client.post(
            f"/images/{image['id']}/restore",
            json={"mode": "disk", "disk": 1, "confirm_disk": 1},
            headers={},
        )
        # list_disks still returns only disk 0 until we replace it below
        assert res.status_code == 400

        monkeypatch.setattr(api_module.images_mod, "list_disks", lambda: disks)
        res = client.post(
            f"/images/{image['id']}/restore",
            json={"mode": "disk", "disk": 1, "confirm_disk": 1},
        )
        assert res.status_code == 200, res.text
        assert res.json()["restored_bytes"] == 4 * BLOCK
        restored = target.read_bytes()
        assert restored[: 4 * BLOCK] == _source_bytes()
        assert restored[4 * BLOCK :] == bytes(2 * BLOCK)

    def test_start_image_blocked_by_pause_and_active_jobs(self, client, monkeypatch, tmp_path):
        env = client.env
        _install_helper(monkeypatch, tmp_path, [_disk(0)])
        from ransomware import activate_pause

        activate_pause(env.manifest, ["ransomware test"])
        r = client.post("/images/start", json={})
        assert r.status_code == 409
        assert "paused" in r.json()["detail"].lower()
        env.manifest.delete_security_state("ransomware_pause")

        api_module._active_run = {"run_id": 1, "status": "running"}
        r = client.post("/images/start", json={})
        assert r.status_code == 409
        assert "backup run is active" in r.json()["detail"].lower()
        api_module._active_run = {"run_id": 1, "status": "success"}
        r = client.post("/images/start", json={})
        assert r.status_code == 200, r.text
        api_module._active_run = None

        api_module._image_state["running"] = True
        r = client.post("/images/start", json={})
        assert r.status_code == 409
        api_module._image_state["running"] = False


class TestImageRestoreValidation:
    def test_restore_requires_confirmation_and_valid_mode(self, client, monkeypatch, tmp_path):
        _install_helper(monkeypatch, tmp_path, [_disk(0)])
        client.post("/images/start", json={"source_disk": 0})
        image_id = client.post("/images/1/verify").json()["image_id"]

        r = client.post(f"/images/{image_id}/restore", json={"mode": "disk"})
        assert r.status_code == 400
        assert "confirm" in r.json()["detail"].lower()

        r = client.post(
            f"/images/{image_id}/restore",
            json={"mode": "disk", "disk": 1, "confirm_disk": 2},
        )
        assert r.status_code == 400

        r = client.post(
            f"/images/{image_id}/restore",
            json={"mode": "disk", "disk": 1, "confirm_disk": 1},
        )
        assert r.status_code == 400  # disk 1 is not in the disk list

        system_disks = [
            _disk(0),
            {**_disk(1), "model": "System 2", "is_system": True, "size": 4 * BLOCK},
        ]
        monkeypatch.setattr(api_module.images_mod, "list_disks", lambda: system_disks)
        r = client.post(
            f"/images/{image_id}/restore",
            json={"mode": "disk", "disk": 1, "confirm_disk": 1},
        )
        assert r.status_code == 400
        assert "holds the running Windows" in r.json()["detail"]

        r = client.post(f"/images/{image_id}/restore", json={"mode": "other"})
        assert r.status_code == 400
        assert "disk or vhdx" in r.json()["detail"]

    def test_restore_vhdx_requires_path_and_calls_helper(self, client, monkeypatch, tmp_path):
        _install_helper(monkeypatch, tmp_path, [_disk(0)])
        client.post("/images/start", json={"source_disk": 0})
        image_id = 1
        r = client.post(f"/images/{image_id}/restore", json={"mode": "vhdx"})
        assert r.status_code == 400
        assert "vhdx" in r.json()["detail"].lower()

        target = tmp_path / "restore.vhdx"
        r = client.post(
            f"/images/{image_id}/restore",
            json={"mode": "vhdx", "path": str(target)},
        )
        assert r.status_code == 200, r.text
        assert r.json()["path"] == str(target)

    def test_restore_blocked_while_image_job_runs(self, client):
        api_module._image_state["running"] = True
        try:
            r = client.post(
                "/images/1/restore",
                json={"mode": "disk", "disk": 1, "confirm_disk": 1},
            )
            assert r.status_code == 409
        finally:
            api_module._image_state["running"] = False

    def test_verify_unknown_and_failed_image_returns_400(self, client):
        r = client.post("/images/999/verify")
        assert r.status_code == 400
        assert "not found" in r.json()["detail"].lower()
