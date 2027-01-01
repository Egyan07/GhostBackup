"""console_agent.py — Sends summary heartbeats from a backup PC to the console."""

import json
import logging
import platform
import ssl
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import psutil

from config import ConfigManager
from network_target import NetworkTargetError, local_target_path
from ransomware import is_backups_paused

logger = logging.getLogger("console_agent")
APP_VERSION = "4.2.1"

_state_lock = threading.Lock()
_state: dict[str, Any] = {
    "last_sync": None,
    "last_result": None,
    "last_error": None,
}


class ConsoleAgentError(RuntimeError):
    pass


def validate_console_url(url: str, allow_http: bool = False) -> str:
    clean = str(url or "").strip().rstrip("/")
    if not clean:
        raise ConsoleAgentError("Console URL is required.")
    parsed = urlparse(clean)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ConsoleAgentError("Console URL must start with https:// (or http:// for local tests).")
    if parsed.username or parsed.password:
        raise ConsoleAgentError("Do not put user names or passwords in the console URL.")
    if parsed.scheme == "http" and not allow_http:
        raise ConsoleAgentError("Console URL must use https://. Enable HTTP only for local tests.")
    if len(clean) > 300:
        raise ConsoleAgentError("Console URL is too long.")
    return clean


def _post_json(
    url: str, payload: dict, token: Optional[str] = None, timeout: int = 15
) -> dict:
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    kwargs: dict[str, Any] = {"timeout": timeout}
    if url.lower().startswith("https://"):
        kwargs["context"] = ssl.create_default_context()
    try:
        with urllib.request.urlopen(request, **kwargs) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            raw_err = exc.read().decode("utf-8")
            parsed = json.loads(raw_err)
            detail = str(parsed.get("detail") or "")
        except Exception:
            detail = ""
        raise ConsoleAgentError(detail or f"Console returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ConsoleAgentError(f"Could not reach console: {exc.reason}") from exc
    except TimeoutError as exc:
        raise ConsoleAgentError("Console request timed out.") from exc
    except ValueError as exc:
        raise ConsoleAgentError("Console returned an invalid response.") from exc


def _run_summary(run: dict) -> dict:
    return {
        "id": int(run.get("id") or 0),
        "started_at": str(run.get("started_at") or ""),
        "finished_at": str(run.get("finished_at") or ""),
        "status": str(run.get("status") or ""),
        "files_transferred": int(run.get("files_transferred") or 0),
        "files_skipped": int(run.get("files_skipped") or 0),
        "files_failed": int(run.get("files_failed") or 0),
        "bytes_transferred": int(run.get("bytes_transferred") or 0),
        "duration_seconds": int(run.get("duration_seconds") or 0),
    }


def build_summary(cfg: ConfigManager, manifest: Any, syncer: Any = None) -> dict:
    """Build a summary report. Never includes file names, paths, or alert bodies."""
    runs: list[dict] = []
    alerts: list[dict] = []
    if manifest is not None:
        try:
            runs = [_run_summary(run) for run in manifest.get_runs(limit=20)]
        except Exception as exc:
            logger.debug("Could not read runs for console summary: %s", exc)
        try:
            alert_rows = manifest.get_alerts(include_dismissed=False, limit=20)
            alerts = [
                {
                    "id": int(alert.get("id") or 0),
                    "level": str(alert.get("level") or "info"),
                    "title": str(alert.get("title") or "")[:200],
                    "created_at": str(alert.get("ts") or alert.get("created_at") or ""),
                }
                for alert in (alert_rows or [])
                if isinstance(alert, dict) and alert.get("id") is not None
            ]
        except Exception as exc:
            logger.debug("Could not read alerts for console summary: %s", exc)

    disk: dict[str, Optional[int]] = {"total_bytes": None, "free_bytes": None}
    ssd_path = getattr(cfg, "ssd_path", "")
    if isinstance(ssd_path, str) and ssd_path:
        try:
            local_ssd = local_target_path(ssd_path)
        except NetworkTargetError:
            local_ssd = ""
        if local_ssd and Path(local_ssd).exists():
            try:
                usage = psutil.disk_usage(local_ssd)
                disk = {"total_bytes": int(usage.total), "free_bytes": int(usage.free)}
            except OSError:
                pass

    paused = False
    try:
        paused = bool(is_backups_paused(manifest)) if manifest is not None else False
    except Exception:
        paused = False

    drill: Optional[dict] = None
    if manifest is not None:
        try:
            history = manifest.get_drill_history(limit=1)
            last_ok = manifest.get_last_drill_completion()
            row = history[0] if isinstance(history, list) and history else None
            if isinstance(row, dict) or isinstance(last_ok, str):
                row = row if isinstance(row, dict) else {}
                drill = {
                    "last_completed": last_ok if isinstance(last_ok, str) else None,
                    "status": str(row.get("status") or ("success" if last_ok else "")),
                    "files_checked": int(row.get("files_checked") or 0),
                    "files_failed": int(row.get("files_failed") or 0),
                    "checked_at": str(row.get("due_date") or last_ok or ""),
                    "interval_days": int(getattr(cfg, "restore_drill_interval_days", 30) or 30),
                }
        except Exception as exc:
            logger.debug("Could not read drill history for console summary: %s", exc)

    return {
        "machine_name": (platform.node() or "")[:120],
        "app_version": APP_VERSION,
        "disk": disk,
        "health": {
            "encryption_enabled": bool(getattr(cfg, "encryption_enabled", False)),
            "backups_paused": paused,
        },
        "runs": runs,
        "alerts": alerts,
        "drill": drill,
    }


def send_heartbeat(cfg: ConfigManager, manifest: Any, syncer: Any = None) -> dict:
    url = validate_console_url(
        getattr(cfg, "console_url", ""),
        bool(getattr(cfg, "console_allow_http", False)),
    )
    token = str(getattr(cfg, "console_agent_token", "") or "").strip()
    if not token:
        raise ConsoleAgentError("This PC is not enrolled with the console yet.")
    payload = build_summary(cfg, manifest, syncer)
    try:
        result = _post_json(f"{url}/api/agents/heartbeat", payload, token=token)
    except ConsoleAgentError as exc:
        with _state_lock:
            _state["last_error"] = str(exc)
        raise
    with _state_lock:
        _state["last_error"] = None
        _state["last_result"] = {"ok": True, "agent_id": result.get("agent_id")}
        from datetime import datetime, timezone

        _state["last_sync"] = datetime.now(timezone.utc).isoformat()
    return result


def enroll_agent(
    cfg: ConfigManager,
    manifest: Any,
    url: str,
    agent_name: str,
    code: str,
    allow_http: bool = False,
) -> dict:
    clean_url = validate_console_url(url, allow_http)
    name = str(agent_name or "").strip()
    if not name or len(name) > 80:
        raise ConsoleAgentError("Agent name must be 1-80 characters.")
    clean_code = str(code or "").strip()
    if not clean_code:
        raise ConsoleAgentError("Enrollment code is required.")
    payload = {
        "code": clean_code,
        "name": name,
        "machine_name": (platform.node() or "")[:120],
        "app_version": APP_VERSION,
    }
    result = _post_json(f"{clean_url}/api/agents/enroll", payload)
    token = str(result.get("agent_token") or "")
    if not token:
        raise ConsoleAgentError("Console did not return an agent token.")
    if not ConfigManager.save_secret("console_agent_token", token):
        raise ConsoleAgentError(
            "Could not save the agent token in the system credential store. "
            "Set GHOSTBACKUP_CONSOLE_AGENT_TOKEN instead."
        )
    return {
        "agent_id": result.get("agent_id"),
        "name": result.get("name") or name,
    }


def console_status(cfg: ConfigManager, manifest: Any = None) -> dict:
    with _state_lock:
        state = dict(_state)
    raw_token = getattr(cfg, "console_agent_token", "")
    token = raw_token.strip() if isinstance(raw_token, str) else ""
    enabled = getattr(cfg, "console_enabled", False)
    url = getattr(cfg, "console_url", "")
    agent_name = getattr(cfg, "console_agent_name", "")
    allow_http = getattr(cfg, "console_allow_http", False)
    interval = getattr(cfg, "console_interval_seconds", 60)
    return {
        "enabled": enabled if isinstance(enabled, bool) else False,
        "url": url if isinstance(url, str) else "",
        "agent_name": agent_name if isinstance(agent_name, str) else "",
        "allow_http": allow_http if isinstance(allow_http, bool) else False,
        "interval_seconds": interval if isinstance(interval, int) else 60,
        "connected": bool(token),
        "last_sync": state.get("last_sync"),
        "last_result": state.get("last_result"),
        "last_error": state.get("last_error"),
    }


def reset_state_for_tests() -> None:
    with _state_lock:
        _state.update({"last_sync": None, "last_result": None, "last_error": None})
