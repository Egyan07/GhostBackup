"""Tests for the headless CLI backup, verify, restore and status commands."""

import json
from pathlib import Path

import pytest
import yaml
from cryptography.fernet import Fernet

import cli
from config import ConfigManager


@pytest.fixture()
def cli_env(tmp_path, monkeypatch):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    data = (b"cli-test-data-" * 5000) + bytes(range(256)) * 8
    (source / "notes.txt").write_bytes(data)
    (source / "nested").mkdir()
    (source / "nested" / "small.bin").write_bytes(b"nested-payload")

    key = Fernet.generate_key()

    def fake_get(username: str, _env_var: str) -> str:
        if username == "encryption_key":
            return key.decode("ascii")
        if username == "hkdf_salt":
            return "cli-test-salt"
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get))
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({
        "ssd_path": str(target),
        "secondary_ssd_path": "",
        "encryption": {"enabled": True},
        "performance": {"concurrency": 1, "max_file_size_gb": 5, "chunk_size_mb": 1},
        "backup": {
            "verify_checksums": True,
            "dedup_enabled": True,
            "version_count": 2,
            "exclude_patterns": [],
        },
        "logging": {"level": "INFO", "retention_days": 365, "log_dir": str(tmp_path / "logs")},
        "sources": [{"label": "Docs", "path": str(source), "enabled": True}],
    }), encoding="utf-8")
    return {
        "tmp": tmp_path,
        "source": source,
        "target": target,
        "config": config_path,
        "db": tmp_path / "manifest.db",
        "key": key,
    }


def _run(cli_env, capsys, *args):
    rc = cli.main([
        "--config", str(cli_env["config"]),
        "--db", str(cli_env["db"]),
        *args,
    ])
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else {}
    return rc, payload


def test_cli_backup_verify_restore_and_status(cli_env, capsys):
    restore_dir = cli_env["tmp"] / "restore"

    rc, backup = _run(cli_env, capsys, "backup", "--full")
    assert rc == 0, backup
    assert backup["status"] == "success"
    assert backup["files_transferred"] == 2
    run_id = backup["run_id"]

    rc, verify = _run(cli_env, capsys, "verify")
    assert rc == 0, verify
    assert verify["failed"] == 0 and verify["missing"] == 0
    assert verify["verified"] >= 2

    rc, dry = _run(
        cli_env, capsys, "restore", "--run-id", str(run_id),
        "--library", "Docs", "--destination", str(restore_dir), "--dry-run",
    )
    assert rc == 0, dry
    assert dry["dry_run"] is True and dry["files_to_restore"] == 2
    assert not restore_dir.exists()

    rc, restored = _run(
        cli_env, capsys, "restore", "--run-id", str(run_id),
        "--library", "Docs", "--destination", str(restore_dir),
    )
    assert rc == 0, restored
    assert restored["files_restored"] == 2 and restored["files_failed"] == 0
    assert (restore_dir / "notes.txt").read_bytes() == (cli_env["source"] / "notes.txt").read_bytes()
    assert (restore_dir / "nested" / "small.bin").read_bytes() == b"nested-payload"

    rc, status = _run(cli_env, capsys, "status")
    assert rc == 0, status
    assert status["status"] == "ok"
    assert status["encryption_active"] is True
    assert status["last_successful_run"]["run_id"] == run_id


def test_cli_incremental_backup_skips_unchanged(cli_env, capsys):
    rc, first = _run(cli_env, capsys, "backup", "--full")
    assert rc == 0, first
    rc, second = _run(cli_env, capsys, "backup")
    assert rc == 0, second
    assert second["files_transferred"] == 0
    assert second["files_skipped"] == 2


def test_cli_reports_missing_target(cli_env, capsys):
    config_path = cli_env["tmp"] / "broken.yaml"
    config_path.write_text(yaml.safe_dump({
        "ssd_path": str(cli_env["tmp"] / "missing-target"),
        "encryption": {"enabled": False},
        "sources": [{"label": "Docs", "path": str(cli_env["source"]), "enabled": True}],
    }), encoding="utf-8")
    rc = cli.main([
        "--config", str(config_path),
        "--db", str(cli_env["db"]),
        "backup",
    ])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert rc == 1
    assert payload["status"] == "error"
    assert "does not exist" in payload["error"].lower()
