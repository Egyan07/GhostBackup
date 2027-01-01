"""Tests for automatic restore drills and drill settings."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import restore_drill
from config import ConfigManager


class _StubManifest:
    def __init__(self, files=None, run=None):
        self.files = files if files is not None else [
            {
                "source_label": "Docs",
                "name": "a.txt",
                "original_path": "/data/Docs/a.txt",
                "backup_path": "/ssd/Docs/a.txt",
                "size": 3,
                "xxhash": "aaa",
            },
            {
                "source_label": "Docs",
                "name": "b.txt",
                "original_path": "/data/Docs/b.txt",
                "backup_path": "/ssd/Docs/b.txt",
                "size": 5,
                "xxhash": "bbb",
            },
        ]
        self.run = run if run is not None else {"id": 4}
        self.calls = []

    def get_latest_successful_run(self):
        return self.run

    def get_snapshot_files(self, run_id):
        assert run_id == 4
        return self.files

    def record_drill_result(self, **kwargs):
        self.calls.append(kwargs)
        return 9


class _StubSyncer:
    def __init__(self, result=None):
        self.result = result
        self.temp_dirs = []

    def restore_files(self, files, destination, overwrite=False):
        assert overwrite is True
        self.temp_dirs.append(Path(destination))
        Path(destination, "proof.txt").write_text("x", encoding="utf-8")
        if self.result is not None:
            return self.result
        return {"restored": len(files), "failed": 0, "skipped": 0, "errors": []}


@pytest.fixture(autouse=True)
def _reset_drill_state():
    restore_drill.release_drill()
    yield
    restore_drill.release_drill()


def test_run_restore_drill_success_records_history_and_removes_temp_folder():
    manifest = _StubManifest()
    syncer = _StubSyncer()
    cfg = SimpleNamespace(restore_drill_files_count=1)

    result = restore_drill.run_restore_drill(cfg, manifest, syncer, kind="auto")

    assert result["status"] == "success"
    assert result["kind"] == "auto"
    assert result["files_checked"] == 1
    assert result["files_restored"] == 1
    assert result["run_id"] == 4
    assert "Automatic restore drill" in result["notes"]
    assert syncer.temp_dirs and not syncer.temp_dirs[0].exists()
    assert manifest.calls and manifest.calls[0]["status"] == "success"
    assert manifest.calls[0]["kind"] == "auto"
    assert manifest.calls[0]["files_checked"] == 1
    assert manifest.calls[0]["details"]["temp_dir_removed"] is True


def test_run_restore_drill_failure_records_failed_result():
    manifest = _StubManifest()
    syncer = _StubSyncer({
        "restored": 0, "failed": 2, "skipped": 0,
        "errors": [{"file": "Docs/a.txt", "error": "hash mismatch"}],
    })
    cfg = SimpleNamespace(restore_drill_files_count=2)

    result = restore_drill.run_restore_drill(cfg, manifest, syncer, kind="manual")

    assert result["status"] == "failed"
    assert result["files_failed"] == 2
    assert manifest.calls[0]["status"] == "failed"
    assert manifest.calls[0]["details"]["errors"][0]["error"] == "hash mismatch"


def test_run_restore_drill_without_backups_raises():
    manifest = _StubManifest(files=[], run=None)
    cfg = SimpleNamespace(restore_drill_files_count=3)
    with pytest.raises(RuntimeError, match="No backed-up files"):
        restore_drill.run_restore_drill(cfg, manifest, _StubSyncer())


def test_claim_drill_blocks_second_run_until_released():
    assert restore_drill.claim_drill("manual") is True
    assert restore_drill.claim_drill("auto") is False
    assert restore_drill.get_state()["running"] is True
    restore_drill.release_drill(result={"status": "success"})
    assert restore_drill.get_state()["running"] is False
    assert restore_drill.claim_drill("auto") is True


def test_drill_settings_update_and_validation(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"sources": []}), encoding="utf-8")
    cfg = ConfigManager(config_path=path)
    assert cfg.restore_drill_enabled is True
    assert cfg.restore_drill_interval_days == 30
    assert cfg.restore_drill_files_count == 3
    assert cfg.restore_drill_email_report is True

    ignored = cfg.update({
        "drill_enabled": False,
        "drill_interval_days": 7,
        "drill_files_count": 5,
        "drill_email_report": False,
    })
    assert ignored == []
    assert cfg.restore_drill_enabled is False
    assert cfg.restore_drill_interval_days == 7
    assert cfg.restore_drill_files_count == 5
    assert cfg.restore_drill_email_report is False

    with pytest.raises(ValueError, match="drill_interval_days"):
        cfg.update({"drill_interval_days": 0})
    with pytest.raises(ValueError, match="drill_files_count"):
        cfg.update({"drill_files_count": 51})
    with pytest.raises(ValueError, match="drill_enabled"):
        cfg.update({"drill_enabled": "yes"})
