"""Tests for background service state, runner lifecycle and CLI status."""

import json
import threading
import time
from pathlib import Path

import yaml

import service_runner
import service_state
from service_state import (
    clear_service_state,
    is_service_running,
    service_status,
    write_service_state,
)


def _write_config(tmp_path: Path) -> Path:
    target = tmp_path / "target"
    target.mkdir(exist_ok=True)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({
        "ssd_path": str(target),
        "encryption": {"enabled": False},
        "watcher": {"enabled": False},
        "logging": {"level": "INFO", "retention_days": 365, "log_dir": str(tmp_path / "logs")},
        "sources": [],
    }), encoding="utf-8")
    return config_path


def test_service_state_lifecycle(tmp_path):
    config_path = _write_config(tmp_path)
    state_file = tmp_path / "service-state.json"
    assert is_service_running(config_path, state_file) is False
    assert service_status(config_path, state_file)["running"] is False

    write_service_state(config_path, state_file, mode="daemon")
    try:
        assert is_service_running(config_path, state_file) is True
        status = service_status(config_path, state_file)
        assert status["running"] is True
        assert status["mode"] == "daemon"
        assert status["pid"] > 0
    finally:
        clear_service_state(config_path, state_file)
    assert is_service_running(config_path, state_file) is False

    state_file.write_text(json.dumps({
        "status": "running",
        "pid": 99999999,
        "mode": "daemon",
    }), encoding="utf-8")
    stale = service_status(config_path, state_file)
    assert stale["running"] is False
    assert stale["stale"] is True


def test_machine_state_marker_is_detected(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    machine_file = tmp_path / "machine-state.json"
    write_service_state(state_path=machine_file, mode="windows-service")
    try:
        monkeypatch.setattr(service_state, "machine_state_path", lambda: machine_file)
        assert is_service_running(config_path) is True
    finally:
        clear_service_state(state_path=machine_file)
    monkeypatch.setattr(service_state, "machine_state_path", lambda: machine_file)
    assert is_service_running(config_path) is False


def test_service_status_cli(tmp_path, capsys):
    config_path = _write_config(tmp_path)
    state_file = tmp_path / "state.json"

    rc = service_runner.main([
        "status", "--config", str(config_path), "--state-file", str(state_file),
    ])
    assert rc == 1
    assert json.loads(capsys.readouterr().out)["running"] is False

    write_service_state(config_path, state_file, mode="daemon")
    try:
        rc = service_runner.main([
            "status", "--config", str(config_path), "--state-file", str(state_file),
        ])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["running"] is True
        assert payload["pid"] > 0
    finally:
        clear_service_state(config_path, state_file)


def test_service_runner_starts_and_cleans_up_state(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    state_file = tmp_path / "service-state.json"
    log_file = tmp_path / "service.log"
    monkeypatch.setenv("GHOSTBACKUP_TEST_SERVICE", "1")
    errors: list[BaseException] = []

    runner = service_runner.ServiceRunner(
        config_path=config_path,
        db_path=tmp_path / "manifest.db",
        state_path=state_file,
        log_file=log_file,
        mode="daemon",
    )

    def target():
        try:
            runner.run()
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while time.time() < deadline and not is_service_running(config_path, state_file):
        if not thread.is_alive():
            break
        time.sleep(0.05)
    assert is_service_running(config_path, state_file) is True, errors
    runner.request_stop()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert not errors
    assert is_service_running(config_path, state_file) is False
    assert log_file.is_file()


def test_service_runner_can_run_backup_job(tmp_path):
    import asyncio

    import api as api_module

    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "file.txt").write_text("service backup payload", encoding="utf-8")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({
        "ssd_path": str(target),
        "encryption": {"enabled": False},
        "watcher": {"enabled": False},
        "performance": {"concurrency": 1, "max_file_size_gb": 5, "chunk_size_mb": 1},
        "backup": {"verify_checksums": True, "dedup_enabled": True, "exclude_patterns": []},
        "logging": {"level": "INFO", "retention_days": 365, "log_dir": str(tmp_path / "logs")},
        "sources": [{"label": "Docs", "path": str(source), "enabled": True}],
    }), encoding="utf-8")
    state_file = tmp_path / "service-state.json"
    runner = service_runner.ServiceRunner(
        config_path=config_path,
        db_path=tmp_path / "manifest.db",
        state_path=state_file,
        log_file=tmp_path / "service.log",
    )
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not is_service_running(config_path, state_file):
            time.sleep(0.05)
        assert is_service_running(config_path, state_file) is True
        loop = runner._loop
        assert loop is not None
        future = asyncio.run_coroutine_threadsafe(
            api_module.run_backup_job(full=True, sources=[]), loop
        )
        future.result(timeout=20)
        manifest = runner._manifest
        assert manifest is not None
        runs = manifest.get_runs(limit=5)
        assert runs and runs[0]["status"] == "success"
        assert runs[0]["files_transferred"] == 1
    finally:
        runner.request_stop()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert is_service_running(config_path, state_file) is False


def test_windows_service_wrapper_needs_pywin32(capsys):
    import service_windows

    if service_windows.HAVE_PYWIN32:
        return
    assert service_windows.main() == 1
    assert "pywin32 is required" in capsys.readouterr().out
