"""State file helpers for the GhostBackup background service."""

from __future__ import annotations

import json
import os
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Union

import psutil

SERVICE_STATE_FILENAME = "ghostbackup-service.json"


def default_state_path(config_path: Optional[Union[str, Path]] = None) -> Path:
    override = os.getenv("GHOSTBACKUP_SERVICE_STATE_FILE")
    if override:
        return Path(override).expanduser()
    raw_path: Optional[Union[str, Path]] = config_path
    if raw_path is None:
        raw_path = os.getenv("GHOSTBACKUP_CONFIG")
    if raw_path:
        candidate = Path(raw_path).expanduser().resolve()
        parent = candidate.parent
        data_dir = parent.parent if parent.name == "config" else parent
        return data_dir / SERVICE_STATE_FILENAME
    return Path(__file__).resolve().parent / SERVICE_STATE_FILENAME


def _state_path(
    config_path: Optional[Union[str, Path]] = None,
    state_path: Optional[Union[str, Path]] = None,
) -> Path:
    if state_path is not None:
        return Path(state_path).expanduser()
    return default_state_path(config_path)


def read_service_state(
    config_path: Optional[Union[str, Path]] = None,
    state_path: Optional[Union[str, Path]] = None,
) -> Optional[dict[str, Any]]:
    path = _state_path(config_path, state_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _pid_alive(pid: Any) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        return bool(psutil.pid_exists(pid))
    except Exception:
        return False


def machine_state_path() -> Optional[Path]:
    if os.name != "nt":
        return None
    raw = os.getenv("PROGRAMDATA") or r"C:\ProgramData"
    return Path(raw) / "GhostBackup" / SERVICE_STATE_FILENAME


def _running_at(path: Path) -> bool:
    data = read_service_state(state_path=path)
    if not data or data.get("status") != "running":
        return False
    return _pid_alive(data.get("pid"))


def is_service_running(
    config_path: Optional[Union[str, Path]] = None,
    state_path: Optional[Union[str, Path]] = None,
) -> bool:
    if _running_at(_state_path(config_path, state_path)):
        return True
    if state_path is None:
        machine_file = machine_state_path()
        if machine_file is not None and _running_at(machine_file):
            return True
    return False


def write_service_state(
    config_path: Optional[Union[str, Path]] = None,
    state_path: Optional[Union[str, Path]] = None,
    *,
    mode: str = "daemon",
    log_file: Optional[Union[str, Path]] = None,
) -> Path:
    path = _state_path(config_path, state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": "running",
        "pid": os.getpid(),
        "mode": mode,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "hostname": socket.gethostname(),
        "config_path": str(Path(config_path).expanduser().resolve()) if config_path else "",
        "log_file": str(log_file) if log_file else "",
    }
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    temp.replace(path)
    return path


def clear_service_state(
    config_path: Optional[Union[str, Path]] = None,
    state_path: Optional[Union[str, Path]] = None,
    *,
    pid: Optional[int] = None,
) -> None:
    path = _state_path(config_path, state_path)
    data = read_service_state(config_path, state_path)
    if data is not None:
        recorded = data.get("pid")
        owner = os.getpid() if pid is None else pid
        if recorded != owner:
            return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def service_status(
    config_path: Optional[Union[str, Path]] = None,
    state_path: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    path = _state_path(config_path, state_path)
    data = read_service_state(config_path, state_path)
    running = bool(data and data.get("status") == "running" and _pid_alive(data.get("pid")))
    if not running and state_path is None:
        machine_file = machine_state_path()
        if machine_file is not None:
            machine_data = read_service_state(state_path=machine_file)
            if (
                machine_data
                and machine_data.get("status") == "running"
                and _pid_alive(machine_data.get("pid"))
            ):
                path = machine_file
                data = machine_data
                running = True
    result: dict[str, Any] = {
        "running": running,
        "state_file": str(path),
        "mode": data.get("mode") if data else None,
        "pid": data.get("pid") if data else None,
        "started_at": data.get("started_at") if data else None,
        "config_path": data.get("config_path") if data else None,
        "log_file": data.get("log_file") if data else None,
        "stale": bool(data and not running),
    }
    return result
