"""
api.py — GhostBackup FastAPI Local IPC Server

Runs on http://127.0.0.1:<GHOSTBACKUP_API_PORT> and is spawned by the Electron
main process. All endpoints except /health require an X-API-Key header
matching the token injected via the GHOSTBACKUP_API_TOKEN environment
variable at startup.
"""

import asyncio
import csv
import hmac
import http.client
import io
import json
import logging
import os
import random
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional, cast

import uvicorn
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from slowapi import Limiter
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from cloud import (
    CLOUD_MANIFEST_PREFIX,
    CloudBackend,
    CloudError,
    CloudSyncer,
    cloud_status,
)
from config import ConfigManager
import images as images_mod
import recovery_media as recovery_media_mod
from manifest import ManifestDB
from ransomware import (
    activate_pause,
    check_source_canaries,
    clear_guard_skip,
    copy_to_offline,
    evaluate_source_guard,
    is_backups_paused,
    offline_status,
    pause_alert_body,
    resume_backups,
    security_status,
)
from reporter import (
    Reporter,
    AlertLevel,
    build_drill_report_html,
    build_health_report_html,
)
from restore_drill import claim_drill, get_state as drill_get_state, run_drill_job
from network_target import (
    NetworkTargetError,
    is_unc_path,
    local_target_path,
    probe_target_writable,
)
from service_state import is_service_running
from scheduler import BackupScheduler, run_verification
from syncer import LocalSyncer, get_ssd_status, restore_rel_path
from watcher import FileWatcher
from vss import ShadowSession, cleanup_stale_snapshots, vss_status
import console_agent
import snapshots
from errors import raise_gb
from utils import path_has_subfolder

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("api")
API_PORT = int(os.getenv("GHOSTBACKUP_API_PORT", "8765"))

_config:     Optional[ConfigManager]   = None
_manifest:   Optional[ManifestDB]      = None
_scheduler:  Optional[BackupScheduler] = None
_reporter:   Optional[Reporter]        = None
_syncer:     Optional[LocalSyncer]     = None
_watcher:    Optional[FileWatcher]     = None
_active_run: Optional[dict]  = None
_run_in_progress: bool = False  # true until the run worker has fully exited
_RUN_ACTIVE_STATUSES = ("running", "cancelling")
_run_mutex:  threading.Lock = threading.Lock()  # protects _active_run mutations from thread pool
_restore_active = False
_restore_state_lock: threading.Lock = threading.Lock()
_restore_state: dict[str, Any] = {
    "active": False,
    "status": "idle",
    "phase": "idle",
    "current_file": "",
    "files_total": 0,
    "bytes_total": 0,
    "bytes_done": 0,
    "overall_pct": 0,
    "started_at": None,
    "finished_at": None,
    "source": None,
    "run_id": None,
    "destination": "",
    "restored": 0,
    "failed": 0,
    "skipped": 0,
    "error": "",
}
_cloud_state: dict[str, Any] = {
    "syncing": False,
    "started_at": None,
    "last_sync": None,
    "last_result": None,
    "last_error": None,
}
_cloud_state_lock: threading.Lock = threading.Lock()
_offline_state: dict[str, Any] = {
    "copying": False,
    "started_at": None,
    "last_copy": None,
    "last_result": None,
    "last_error": None,
}
_offline_state_lock: threading.Lock = threading.Lock()
_image_state: dict[str, Any] = {
    "running": False,
    "image_id": None,
    "phase": None,
    "bytes_done": 0,
    "bytes_total": 0,
    "started_at": None,
    "last_result": None,
    "last_error": None,
}
_image_state_lock: threading.Lock = threading.Lock()
_media_state: dict[str, Any] = {
    "running": False,
    "mode": None,
    "drive_letter": None,
    "iso_path": None,
    "phase": None,
    "started_at": None,
    "finished_at": None,
    "last_result": None,
    "last_error": None,
    "log_path": None,
}
_media_state_lock: threading.Lock = threading.Lock()


def _service_is_running(cfg: Optional[ConfigManager] = None) -> bool:
    active_cfg = cfg or _config
    if active_cfg is None:
        return False
    path = getattr(active_cfg, "config_path", None)
    if not isinstance(path, (str, Path)):
        return False
    try:
        return is_service_running(path)
    except Exception:
        return False


def _get_active_run_snapshot() -> Optional[dict]:
    """Thread-safe snapshot of the current active run."""
    with _run_mutex:
        return dict(_active_run) if _active_run else None


def _run_is_active_locked() -> bool:
    """True while a run is running, cancelling, or finishing cleanup. Hold _run_mutex."""
    return _run_in_progress or bool(
        _active_run and _active_run.get("status") in _RUN_ACTIVE_STATUSES
    )


def _run_is_active() -> bool:
    """Thread-safe check for an active or cancelling run."""
    with _run_mutex:
        return _run_is_active_locked()


def _recover_interrupted_runs(manifest: "ManifestDB", reporter: "Reporter") -> list[int]:
    """Mark stale running runs from a previous process and add one warning alert."""
    recovered = manifest.recover_interrupted_runs()
    if not isinstance(recovered, list) or not recovered:
        return []
    runs_text = ", ".join(f"#{rid}" for rid in recovered)
    logger.warning(f"Marked interrupted backup run(s): {runs_text}")
    reporter.alerts.add(
        "warn",
        "Backup interrupted",
        f"GhostBackup closed during backup run {runs_text}. Start a new backup when ready.",
    )
    return recovered

# ── Rate limiter ──────────────────────────────────────────────────────────────
_limiter = Limiter(key_func=get_remote_address)


# ── Dependency providers ──────────────────────────────────────────────────────

def provide_config() -> Optional[ConfigManager]:
    return _config


def get_manifest() -> Optional[ManifestDB]:
    return _manifest


def get_scheduler() -> Optional[BackupScheduler]:
    return _scheduler


def get_reporter() -> Optional[Reporter]:
    return _reporter


def get_syncer() -> Optional[LocalSyncer]:
    return _syncer


def get_watcher() -> Optional[FileWatcher]:
    return _watcher


async def _desktop_notify(title: str, body: str) -> None:
    """Forward a notification to the Electron notification server on port 8766."""
    def _blocking_notify():
        conn = http.client.HTTPConnection("127.0.0.1", 8766, timeout=2)
        conn.request(
            "POST", "/notify",
            body=json.dumps({"title": title, "body": body}),
            headers={
                "Content-Type": "application/json",
                "X-API-Key": os.getenv("GHOSTBACKUP_API_TOKEN", ""),
            },
        )
        conn.getresponse()
        conn.close()

    try:
        await asyncio.to_thread(_blocking_notify)
    except Exception as e:
        logger.debug(f"Desktop notification failed: {e}")


async def _startup_spot_check(syncer: LocalSyncer, manifest: ManifestDB,
                              reporter: Reporter) -> None:
    """Spot-check 5 random files from the last successful backup at startup."""
    try:
        last_run = manifest.get_latest_successful_run()
        if not last_run:
            logger.info("Startup spot-check: no previous backups — skipping")
            return

        all_files = manifest.get_files(last_run["id"])
        if not all_files:
            return

        sample_size = min(5, len(all_files))
        sample = random.sample(all_files, sample_size)

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None, lambda: syncer.verify_files(sample, count_files=True)
        )
        files_verified = result.get("files_verified", result["verified"])
        files_failed = result.get("files_failed", result["failed"])
        files_missing = result.get("files_missing", result["missing"])

        if files_failed or files_missing:
            await reporter.alert_and_notify(
                level="critical",
                title="Startup integrity check FAILED",
                body=(
                    f"Spot-checked {sample_size} files from last backup: "
                    f"{files_failed} corrupt, {files_missing} missing. "
                    f"Run a full Verify Integrity check immediately."
                ),
                send_email=True,
            )
            logger.error(f"Startup spot-check FAILED: {result}")
        else:
            logger.info(f"Startup spot-check: {files_verified}/{sample_size} files OK")
    except Exception as e:
        logger.warning(f"Startup spot-check error: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _config, _manifest, _scheduler, _reporter, _syncer, _watcher

    logger.info("GhostBackup API starting…")

    _config   = ConfigManager()
    _manifest = ManifestDB()
    _config.set_manifest(_manifest)
    service_owns_background = _service_is_running(_config)

    _reporter  = Reporter(_config, manifest=_manifest)
    _syncer    = LocalSyncer(_config, _manifest)
    _scheduler = BackupScheduler(_config, run_backup_job, reporter=_reporter)

    if service_owns_background:
        logger.info(
            "Background service is running — scheduler and watcher stay off in the desktop backend"
        )
    else:
        _recover_interrupted_runs(_manifest, _reporter)

    _reporter.set_notify_callback(_desktop_notify)
    _scheduler.set_manifest(_manifest)
    _scheduler.set_syncer(_syncer)
    if not service_owns_background:
        _scheduler.start()

    loop = asyncio.get_running_loop()
    _watcher = FileWatcher(_config, run_backup_job, loop)
    if (
        not service_owns_background
        and _config.get_enabled_sources()
        and _config.watcher_enabled
    ):
        try:
            _watcher.start()
        except Exception as e:
            logger.warning(f"FileWatcher failed to start: {e}")

    if _syncer.encryption_active:
        logger.info("Backup encryption: ACTIVE")
    else:
        logger.warning(
            "Backup encryption: INACTIVE — set GHOSTBACKUP_ENCRYPTION_KEY to enable"
        )

    logger.info(f"GhostBackup API ready on http://127.0.0.1:{API_PORT}")

    # ── Startup spot-check (non-blocking) ────────────────────────────────────
    if not service_owns_background:
        asyncio.create_task(_startup_spot_check(_syncer, _manifest, _reporter))

    async def _cleanup_vss_task() -> None:
        try:
            removed = await asyncio.to_thread(cleanup_stale_snapshots)
            if removed:
                logger.info(f"Removed {removed} stale VSS snapshot(s) from a previous run")
        except Exception as vss_err:
            logger.debug(f"VSS startup cleanup skipped: {vss_err}")

    asyncio.create_task(_cleanup_vss_task())

    # ── Background SSD health polling ─────────────────────────────────────────
    _ssd_poll_stop = asyncio.Event()

    async def _poll_ssd_health() -> None:
        last_status = None
        while not _ssd_poll_stop.is_set():
            try:
                status = _ssd_status_payload(_config)
                current = status.get("status")
                if last_status is not None and current != last_status:
                    level: AlertLevel = "warn" if current == "ok" else "error"
                    await _reporter.alert_and_notify(
                        level=level,
                        title="SSD status changed",
                        body=f"Primary SSD status: {last_status} → {current}",
                        send_email=(current != "ok"),
                    )
                last_status = current
            except Exception as poll_err:
                logger.debug(f"SSD poll error: {poll_err}")
            await asyncio.sleep(300)  # 5 minutes

    ssd_poll_task = asyncio.create_task(_poll_ssd_health())

    # ── Background central console heartbeat ─────────────────────────────────
    _console_stop = asyncio.Event()

    async def _console_heartbeat_loop() -> None:
        while not _console_stop.is_set():
            interval = 60
            try:
                active_cfg = _config
                if active_cfg is not None:
                    enabled = getattr(active_cfg, "console_enabled", False)
                    token = getattr(active_cfg, "console_agent_token", "")
                    interval = int(getattr(active_cfg, "console_interval_seconds", 60) or 60)
                    interval = max(15, min(3600, interval))
                    if enabled is True and isinstance(token, str) and token and _manifest:
                        await asyncio.to_thread(
                            console_agent.send_heartbeat, active_cfg, _manifest, _syncer
                        )
            except Exception as console_err:
                logger.debug(f"Console heartbeat failed: {console_err}")
            try:
                await asyncio.wait_for(_console_stop.wait(), timeout=interval)
            except (asyncio.TimeoutError, TimeoutError):
                pass

    console_heartbeat_task = asyncio.create_task(_console_heartbeat_loop())

    yield

    _ssd_poll_stop.set()
    ssd_poll_task.cancel()
    try:
        await ssd_poll_task
    except asyncio.CancelledError:
        pass
    _console_stop.set()
    console_heartbeat_task.cancel()
    try:
        await console_heartbeat_task
    except (asyncio.CancelledError, Exception):
        pass

    logger.info("GhostBackup API shutting down…")
    if _watcher and _watcher.is_running:
        _watcher.stop()
    if _scheduler and _scheduler.is_running():
        _scheduler.stop()
    if _manifest:
        _manifest.close()


# ── App ───────────────────────────────────────────────────────────────────────
_DOCS_ENABLED = os.getenv("GHOSTBACKUP_ENABLE_DOCS") == "1"
app = FastAPI(
    title="GhostBackup API",
    version="4.2.1",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)

app.state.limiter = _limiter
app.add_exception_handler(RateLimitExceeded, lambda req, exc: Response(
    content='{"detail":"Rate limit exceeded — slow down"}',
    status_code=429, media_type="application/json",
))
app.add_middleware(SlowAPIMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000", "file://"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Auth middleware ───────────────────────────────────────────────────────────
@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """
    Validates X-API-Key against GHOSTBACKUP_API_TOKEN.
    /health is public so Electron can poll before the UI is shown. /docs and
    /openapi.json exist only when GHOSTBACKUP_ENABLE_DOCS=1.
    Falls through in development when no token is configured.
    """
    if request.url.path == "/health" or (
        _DOCS_ENABLED and request.url.path in ("/docs", "/openapi.json")
    ):
        return await call_next(request)

    # CORS preflight — must pass through so CORSMiddleware can add the headers
    if request.method == "OPTIONS":
        return await call_next(request)

    expected_token = os.getenv("GHOSTBACKUP_API_TOKEN", "")
    if expected_token:
        provided = request.headers.get("X-API-Key", "")
        if not hmac.compare_digest(provided, expected_token):
            return Response(
                content='{"detail":"Unauthorized — invalid or missing X-API-Key"}',
                status_code=401,
                media_type="application/json",
            )
    return await call_next(request)


# ── Request / Response Models ─────────────────────────────────────────────────

class RunRequest(BaseModel):
    full:    bool      = False
    sources: list[str] = []


class RestoreRequest(BaseModel):
    run_id:      int
    library:     str
    subfolder:   Optional[str] = None
    # Optional list of original_path values. Empty means restore the whole library.
    paths:       Optional[list[str]] = None
    destination: Optional[str] = None
    dry_run:     bool = True
    # Off by default: an existing file at the destination is left alone unless
    # the caller asks for it to be replaced.
    overwrite:   bool = False
    # Write each file back to the original_path recorded at backup time.
    use_original_path: bool = False
    # "snapshot" restores the latest version of every file as of run_id.
    # "changed" restores only files copied during run_id.
    mode:        Literal["snapshot", "changed"] = "snapshot"


class ConsoleEnrollRequest(BaseModel):
    url: str
    agent_name: str
    code: str
    allow_http: bool = False


class ConsoleSettingsRequest(BaseModel):
    console_enabled: Optional[bool] = None
    console_url: Optional[str] = None
    console_agent_name: Optional[str] = None
    console_allow_http: Optional[bool] = None
    console_interval_seconds: Optional[int] = None


class ConfigUpdateRequest(BaseModel):
    ssd_path:                  Optional[str]       = None
    secondary_ssd_path:        Optional[str]       = None
    smb_primary_username:      Optional[str]       = None
    smb_secondary_username:    Optional[str]       = None
    smb_primary_password:      Optional[str]       = None
    smb_secondary_password:    Optional[str]       = None
    schedule_time:             Optional[str]       = None
    timezone:                  Optional[str]       = None
    concurrency:               Optional[int]       = None
    max_file_size_gb:          Optional[int]       = None
    verify_checksums:          Optional[bool]      = None
    vss_enabled:               Optional[bool]      = None
    dedup_enabled:             Optional[bool]      = None
    compression_level:         Optional[int]       = None
    exclude_patterns:          Optional[list[str]] = None
    watcher_enabled:           Optional[bool]      = None
    drill_enabled:             Optional[bool]      = None
    drill_interval_days:       Optional[int]       = None
    drill_files_count:         Optional[int]       = None
    drill_email_report:        Optional[bool]      = None
    circuit_breaker_threshold: Optional[float]     = None


class SsdTestRequest(BaseModel):
    target: Literal["primary", "secondary"] = "primary"


class CloudSettingsRequest(BaseModel):
    enabled:            Optional[bool] = None
    endpoint:           Optional[str]  = None
    region:             Optional[str]  = None
    bucket:             Optional[str]  = None
    prefix:             Optional[str]  = None
    access_key_id:      Optional[str]  = None
    secret_access_key:  Optional[str]  = None
    path_style:         Optional[bool] = None
    allow_http:         Optional[bool] = None
    sync_after_backup:  Optional[bool] = None
    lock_days:          Optional[int]  = None


class SecuritySettingsRequest(BaseModel):
    ransomware_guard:      Optional[bool] = None
    mass_change_guard:     Optional[bool] = None
    ransom_extensions:     Optional[bool] = None
    canary_files:          Optional[bool] = None
    mass_change_percent:   Optional[int]  = None
    mass_change_min_files: Optional[int]  = None
    offline_enabled:       Optional[bool] = None
    offline_path:          Optional[str]  = None
    offline_auto_eject:    Optional[bool] = None


class ImageCreateRequest(BaseModel):
    source_disk: Optional[int] = None


class ImageRestoreRequest(BaseModel):
    mode: str = "disk"
    disk: Optional[int] = None
    confirm_disk: Optional[int] = None
    path: Optional[str] = None


class RecoveryMediaRequest(BaseModel):
    mode: str = "both"
    drive_letter: Optional[str] = None
    confirm_letter: Optional[str] = None
    iso_path: Optional[str] = None


class CloudRestoreRequest(BaseModel):
    run_id:            int
    library:           Optional[str] = None
    subfolder:         Optional[str] = None
    paths:             Optional[list[str]] = None
    destination:       Optional[str] = None
    dry_run:           bool = True
    overwrite:         bool = False
    use_original_path: bool = False
    mode:              Literal["snapshot", "changed"] = "snapshot"


class DrillRunRequest(BaseModel):
    files_count: Optional[int] = None


class SiteRequest(BaseModel):
    label:   Optional[str] = None
    name:    Optional[str] = None
    path:    str
    enabled: bool = True


class SiteUpdateRequest(BaseModel):
    enabled: bool


class SmtpUpdateRequest(BaseModel):
    host:       str
    port:       int
    user:       str
    password:   Optional[str] = None
    recipients: list[str]


class RetentionUpdateRequest(BaseModel):
    daily_days:  int
    weekly_days: int
    all_versions_days: Optional[int] = None
    guard_days:  int = 7
    auto_prune:  Optional[bool] = None


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ssd_status_payload(
    cfg: ConfigManager, target: Literal["primary", "secondary"] = "primary"
) -> dict:
    if target == "secondary":
        path = getattr(cfg, "secondary_ssd_path", "")
        if not isinstance(path, str) or not path:
            return {
                "status": "not_configured",
                "path": "",
                "error": "No secondary target set in config",
            }
        return get_ssd_status(
            path,
            username=getattr(cfg, "smb_secondary_username", ""),
            password=getattr(cfg, "smb_secondary_password", ""),
        )
    return get_ssd_status(
        cfg.ssd_path,
        username=getattr(cfg, "smb_primary_username", ""),
        password=getattr(cfg, "smb_primary_password", ""),
    )


def _cloud_status_payload(
    cfg: Optional[ConfigManager] = None,
    syncer: Optional[LocalSyncer] = None,
) -> dict:
    active_cfg = cfg or _config
    if active_cfg is None:
        raise HTTPException(500, "Config not initialised")
    payload = cloud_status(active_cfg, syncer if syncer is not None else _syncer)
    with _cloud_state_lock:
        payload["syncing"] = bool(_cloud_state["syncing"])
        payload["started_at"] = _cloud_state["started_at"]
        payload["last_sync"] = _cloud_state["last_sync"]
        payload["last_result"] = _cloud_state["last_result"]
        payload["last_error"] = _cloud_state["last_error"]
    return payload


def _claim_cloud_sync() -> bool:
    with _cloud_state_lock:
        if _cloud_state["syncing"]:
            return False
        _cloud_state["syncing"] = True
        _cloud_state["started_at"] = datetime.now(timezone.utc).isoformat()
        _cloud_state["last_error"] = None
        return True


def _run_cloud_sync_job(
    cfg: ConfigManager,
    manifest: ManifestDB,
    syncer: Optional[LocalSyncer],
) -> None:
    try:
        result = CloudSyncer(cfg, manifest, syncer).sync()
        with _cloud_state_lock:
            _cloud_state["last_result"] = result
            _cloud_state["last_sync"] = result.get("synced_at") or datetime.now(timezone.utc).isoformat()
            _cloud_state["last_error"] = None
        logger.info(f"Cloud sync complete — {result}")
    except Exception as exc:
        with _cloud_state_lock:
            _cloud_state["last_error"] = str(exc)
        logger.error(f"Cloud sync failed: {exc}")
    finally:
        with _cloud_state_lock:
            _cloud_state["syncing"] = False


def _offline_status_payload(
    cfg: Optional[ConfigManager] = None,
) -> dict:
    active_cfg = cfg or _config
    if active_cfg is None:
        raise HTTPException(500, "Config not initialised")
    payload = offline_status(active_cfg)
    with _offline_state_lock:
        payload["copying"] = bool(_offline_state["copying"])
        payload["started_at"] = _offline_state["started_at"]
        payload["last_copy"] = _offline_state["last_copy"]
        payload["last_result"] = _offline_state["last_result"]
        payload["last_error"] = _offline_state["last_error"]
    return payload


def _security_status_payload(
    cfg: Optional[ConfigManager] = None,
    manifest: Optional[ManifestDB] = None,
) -> dict:
    active_cfg = cfg or _config
    if active_cfg is None:
        raise HTTPException(500, "Config not initialised")
    active_manifest = manifest if manifest is not None else _manifest
    payload = security_status(active_cfg, active_manifest)
    payload["offline"] = _offline_status_payload(active_cfg)
    return payload


def _claim_offline_copy() -> bool:
    with _offline_state_lock:
        if _offline_state["copying"]:
            return False
        _offline_state["copying"] = True
        _offline_state["started_at"] = datetime.now(timezone.utc).isoformat()
        _offline_state["last_error"] = None
        return True


def _run_offline_copy_job(
    cfg: ConfigManager,
    manifest: ManifestDB,
    reporter: Optional[Reporter] = None,
) -> None:
    try:
        result = copy_to_offline(cfg, manifest)
        with _offline_state_lock:
            _offline_state["last_result"] = result
            _offline_state["last_copy"] = (
                result.get("copied_at") or datetime.now(timezone.utc).isoformat()
            )
            _offline_state["last_error"] = None
        logger.info(f"Offline copy complete — {result}")
    except Exception as exc:
        with _offline_state_lock:
            _offline_state["last_error"] = str(exc)
        logger.error(f"Offline copy failed: {exc}")
        if reporter is not None:
            try:
                reporter.alerts.add("error", "Offline copy failed", str(exc))
            except Exception:
                pass
    finally:
        with _offline_state_lock:
            _offline_state["copying"] = False


def _image_status_payload(cfg: Optional[ConfigManager] = None) -> dict:
    active_cfg = cfg or _config
    manifest = _manifest
    images: list[dict] = []
    if manifest is not None:
        lister = getattr(manifest, "list_images", None)
        if callable(lister):
            try:
                rows = lister(limit=50)
                if isinstance(rows, list):
                    images = rows
            except Exception:
                images = []
    disks: list[dict] = []
    disk_error = ""
    try:
        disks = images_mod.list_disks()
    except Exception as exc:
        disk_error = str(exc)
    helper_available = False
    try:
        helper_available = images_mod.helper_path().is_file()
    except Exception:
        helper_available = False
    with _image_state_lock:
        state = dict(_image_state)
    return {
        "images": images,
        "disks": disks,
        "disk_error": disk_error,
        "helper_available": helper_available,
        "engine_available": images_mod.storage_available(),
        "paused": is_backups_paused(manifest) if manifest is not None else False,
        "state": state,
    }


def _claim_image_job() -> bool:
    with _image_state_lock:
        if _image_state["running"]:
            return False
        _image_state.update(
            {
                "running": True,
                "image_id": None,
                "phase": "starting",
                "bytes_done": 0,
                "bytes_total": 0,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "last_result": None,
                "last_error": None,
            }
        )
        return True


def _run_image_job(
    cfg: ConfigManager,
    manifest: ManifestDB,
    syncer: Optional[LocalSyncer],
    source_disk: Optional[int],
) -> None:
    def on_progress(done: int, total: int) -> None:
        with _image_state_lock:
            _image_state["phase"] = "imaging"
            _image_state["bytes_done"] = int(done)
            _image_state["bytes_total"] = int(total)

    try:
        if syncer is None:
            raise images_mod.ImageError("Backup syncer is not ready")
        image = images_mod.create_image(
            cfg,
            manifest,
            syncer,
            source_disk=source_disk,
            progress=on_progress,
        )
        with _image_state_lock:
            _image_state["image_id"] = image.get("id")
            _image_state["last_result"] = image
            _image_state["phase"] = "done"
            _image_state["bytes_done"] = int(image.get("disk_size") or 0)
            _image_state["bytes_total"] = int(image.get("disk_size") or 0)
            _image_state["last_error"] = None
        logger.info(f"Full image created — image #{image.get('id')}")
    except Exception as exc:
        with _image_state_lock:
            _image_state["phase"] = "failed"
            _image_state["last_error"] = str(exc)
        logger.error(f"Full image failed: {exc}")
    finally:
        with _image_state_lock:
            _image_state["running"] = False


@app.get("/images/status")
async def get_images_status(cfg: ConfigManager = Depends(provide_config)):
    return await asyncio.to_thread(_image_status_payload, cfg)


@app.post("/images/start")
@_limiter.limit("5/minute")
async def start_image_job(
    request: Request,
    req: ImageCreateRequest,
    background_tasks: BackgroundTasks,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    if is_backups_paused(manifest):
        raise HTTPException(
            409,
            "Backups are paused after a possible ransomware attack. Check your files, "
            "then click Resume backups in Settings.",
        )
    if _run_is_active():
        raise HTTPException(409, "A backup run is active. Try the image again after it ends.")
    if not _claim_image_job():
        raise HTTPException(409, "An image job is already running")
    background_tasks.add_task(_run_image_job, cfg, manifest, syncer, req.source_disk)
    return {"message": "Full image started", "running": True}


@app.post("/images/{image_id}/verify")
async def verify_image_endpoint(
    image_id: int,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    if syncer is None:
        raise HTTPException(400, "Backup syncer is not ready")
    try:
        return await asyncio.to_thread(
            images_mod.verify_image, cfg, manifest, syncer, image_id
        )
    except images_mod.ImageError as exc:
        raise HTTPException(400, str(exc))


@app.post("/images/{image_id}/restore")
@_limiter.limit("5/minute")
async def restore_image_endpoint(
    request: Request,
    image_id: int,
    req: ImageRestoreRequest,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    if syncer is None:
        raise HTTPException(400, "Backup syncer is not ready")
    with _image_state_lock:
        image_busy = bool(_image_state["running"])
    if image_busy:
        raise HTTPException(409, "An image job is running. Try the restore again after it ends.")
    if req.mode == "disk":
        if req.disk is None or req.confirm_disk is None:
            raise HTTPException(400, "Choose a target disk and type its number to confirm")
        try:
            return await asyncio.to_thread(
                images_mod.restore_to_disk,
                cfg,
                manifest,
                syncer,
                image_id,
                req.disk,
                req.confirm_disk,
            )
        except images_mod.ImageError as exc:
            raise HTTPException(400, str(exc))
    if req.mode == "vhdx":
        if not req.path or not req.path.strip():
            raise HTTPException(400, "Target VHDX file path is required")
        try:
            return await asyncio.to_thread(
                images_mod.restore_to_file,
                cfg,
                manifest,
                syncer,
                image_id,
                req.path.strip(),
                kind="vhdx",
            )
        except images_mod.ImageError as exc:
            raise HTTPException(400, str(exc))
    raise HTTPException(400, "Restore mode must be disk or vhdx")


def _media_status_payload() -> dict:
    adk = recovery_media_mod.adk_status()
    drives: list[dict] = []
    drive_error = ""
    try:
        drives = recovery_media_mod.list_removable_drives()
    except Exception as exc:
        drive_error = str(exc)
    tool_available = False
    tool_error = ""
    try:
        tool_available = recovery_media_mod.recovery_tool_path().is_file()
    except Exception as exc:
        tool_error = str(exc)
    with _media_state_lock:
        state = dict(_media_state)
    log_path = state.get("log_path")
    log_tail = (
        recovery_media_mod.read_log_tail(Path(str(log_path)), 25)
        if log_path
        else []
    )
    return {
        "adk": adk,
        "tool_available": tool_available,
        "tool_error": tool_error,
        "drives": drives,
        "drive_error": drive_error,
        "state": state,
        "log_tail": log_tail,
    }


def _claim_media_job(plan: dict) -> bool:
    with _media_state_lock:
        if _media_state["running"]:
            return False
        _media_state.update(
            {
                "running": True,
                "mode": plan.get("mode"),
                "drive_letter": plan.get("drive_letter"),
                "iso_path": plan.get("iso_path"),
                "phase": "starting",
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": None,
                "last_result": None,
                "last_error": None,
                "log_path": None,
            }
        )
        return True


def _run_media_job(plan: dict) -> None:
    def on_log_path(log_path: Path) -> None:
        with _media_state_lock:
            _media_state["log_path"] = str(log_path)
            _media_state["phase"] = "building"

    try:
        result = recovery_media_mod.build_media(plan, on_log_path=on_log_path)
        with _media_state_lock:
            _media_state.update(
                {
                    "running": False,
                    "phase": "done",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "last_result": result,
                    "last_error": None,
                    "log_path": result.get("log_path") or _media_state.get("log_path"),
                }
            )
        logger.info("Recovery media build complete")
    except Exception as exc:
        with _media_state_lock:
            _media_state.update(
                {
                    "running": False,
                    "phase": "failed",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "last_error": str(exc),
                }
            )
        logger.error(f"Recovery media build failed: {exc}")


@app.get("/recovery-media/status")
async def get_recovery_media_status():
    return await asyncio.to_thread(_media_status_payload)


@app.post("/recovery-media/start")
@_limiter.limit("5/minute")
async def start_recovery_media_job(
    request: Request,
    req: RecoveryMediaRequest,
    background_tasks: BackgroundTasks,
):
    try:
        plan = await asyncio.to_thread(
            recovery_media_mod.validate_build_request,
            req.mode,
            req.drive_letter,
            req.confirm_letter,
            req.iso_path,
        )
    except recovery_media_mod.RecoveryMediaError as exc:
        raise HTTPException(400, str(exc))
    if not _claim_media_job(plan):
        raise HTTPException(409, "A recovery media build is already running")
    background_tasks.add_task(_run_media_job, plan)
    return {"message": "Recovery media build started", "running": True}


async def _handle_ransomware_hit(
    manifest: ManifestDB,
    reporter: Reporter,
    run_id: int,
    source_label: str,
    reasons: list[str],
    details: Optional[dict] = None,
) -> dict:
    state = activate_pause(
        manifest,
        reasons,
        source_label=source_label,
        details=details or {},
        run_id=run_id,
    )
    logger.critical(
        f"Possible ransomware detected in {source_label}: {state['reason']}"
    )
    await reporter.alert_and_notify(
        level="critical",
        title="Possible ransomware detected — backups paused",
        body=pause_alert_body(state),
        run_id=run_id,
        send_email=True,
    )
    return state


def _require_cloud_restore(cfg: ConfigManager, syncer: Optional[LocalSyncer]) -> dict:
    status = cloud_status(cfg, syncer)
    if not status["engine_available"] or not status["configured"] or not status["encryption_ok"]:
        raise HTTPException(400, status["reason"] or "Cloud restore is not configured")
    return status


def _start_restore_progress(
    files: list[dict], destination: str, source: str, run_id: int
) -> None:
    with _restore_state_lock:
        _restore_state.update({
            "active": True,
            "status": "running",
            "phase": "restoring",
            "current_file": "",
            "files_total": len(files),
            "bytes_total": sum(int(f.get("size") or 0) for f in files),
            "bytes_done": 0,
            "overall_pct": 0,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
            "source": source,
            "run_id": run_id,
            "destination": destination,
            "restored": 0,
            "failed": 0,
            "skipped": 0,
            "error": "",
        })


def _restore_progress_callback() -> Any:
    def _cb(rel_path: str, chunk_bytes: int) -> None:
        with _restore_state_lock:
            if not _restore_state.get("active"):
                return
            if rel_path:
                _restore_state["current_file"] = rel_path
            if chunk_bytes:
                done = int(_restore_state.get("bytes_done", 0) or 0) + int(chunk_bytes)
                _restore_state["bytes_done"] = done
                total = int(_restore_state.get("bytes_total", 0) or 0)
                if total > 0:
                    _restore_state["overall_pct"] = max(
                        0, min(99, round(done / total * 100))
                    )
    return _cb


def _finish_restore_progress(
    result: Optional[dict] = None, error: Optional[str] = None
) -> None:
    with _restore_state_lock:
        _restore_state.update({
            "active": False,
            "phase": "done",
            "current_file": "",
            "finished_at": datetime.now(timezone.utc).isoformat(),
        })
        if error is not None:
            _restore_state["status"] = "failed"
            _restore_state["error"] = error
            return
        data = result or {}
        restored = int(data.get("restored", 0) or 0)
        failed = int(data.get("failed", 0) or 0)
        skipped = int(data.get("skipped", 0) or 0)
        if failed and not restored and not skipped:
            status = "failed"
        elif failed:
            status = "partial"
        else:
            status = "success"
        _restore_state.update({
            "status": status,
            "restored": restored,
            "failed": failed,
            "skipped": skipped,
            "overall_pct": 100,
            "bytes_done": int(_restore_state.get("bytes_total", 0) or 0),
            "error": "",
        })


def _new_run_state(run_id: int, full: bool) -> dict:
    return {
        "run_id":            run_id,
        "status":            "running",
        "started_at":        datetime.now(timezone.utc).isoformat(),
        "overall_pct":       0,
        "phase":             "preparing",
        "current_file":      "",
        "libraries":         {},
        "files_transferred": 0,
        "files_skipped":     0,
        "files_failed":      0,
        "files_total":       0,
        "bytes_transferred": 0,
        "bytes_total":       0,
        "bytes_done":        0,
        "errors":            [],
        "feed":              [],
        "speed_bps":         0,
    }


# ── Core backup job ───────────────────────────────────────────────────────────

async def run_backup_job(
    full: bool = False,
    sources: Optional[list[str]] = None,
    cfg: Optional[ConfigManager] = None,
    manifest: Optional[ManifestDB] = None,
    reporter: Optional[Reporter] = None,
    syncer: Optional[LocalSyncer] = None,
    scheduler: Optional[BackupScheduler] = None,
    wait_for_active: bool = False,
) -> None:
    global _active_run, _run_in_progress
    # Fall back to module-level globals when called from the scheduler
    # or watcher (which cannot inject dependencies)
    cfg      = cfg      or _config
    manifest = manifest or _manifest
    reporter = reporter or _reporter
    syncer   = syncer   or _syncer
    scheduler = scheduler or _scheduler
    if not all([cfg, manifest, reporter, syncer]):
        raise RuntimeError("Backup job dependencies not initialised")
    # Narrow types for mypy — guaranteed non-None after the guard above
    cfg = cast(ConfigManager, cfg)
    manifest = cast(ManifestDB, manifest)
    reporter = cast(Reporter, reporter)
    syncer = cast(LocalSyncer, syncer)

    if is_backups_paused(manifest):
        logger.warning(
            "Backup skipped — backups are paused after a possible ransomware attack"
        )
        return

    while True:
        with _run_mutex:
            if not _run_is_active_locked():
                ssd_status = syncer.check_ssd()
                if ssd_status["status"] != "ok":
                    err = ssd_status.get("error", "SSD unavailable")
                    logger.error(f"Backup aborted — {err}")
                    await reporter.alert_and_notify(
                        level="error", title="Backup aborted — SSD unavailable",
                        body=err, send_email=True,
                    )
                    return

                run_id      = manifest.create_run(full_backup=full)
                if run_id is None:
                    raise RuntimeError("Failed to create backup run in manifest DB")
                _active_run = _new_run_state(run_id, full)
                _run_in_progress = True
                break
        if not wait_for_active:
            logger.warning("Backup already running — skipping duplicate trigger")
            return
        logger.info("Backup already running — queued watcher change will run after it ends")
        await asyncio.sleep(1.0)

    if scheduler:
        scheduler.set_current_run_id(run_id)

    shadow_session: Optional[ShadowSession] = None
    try:
        target_sources = [
            s for s in cfg.get_enabled_sources()
            if not sources or (s.get("label") or s.get("name", "")) in sources
        ]

        if not target_sources:
            raise RuntimeError("No enabled source folders configured")

        if getattr(cfg, "vss_enabled", False) is True:
            shadow_session = ShadowSession([s["path"] for s in target_sources])
            shadow_map = await asyncio.to_thread(shadow_session.start)
            if shadow_map:
                syncer.set_shadow_map(shadow_map)
                for volume, device in sorted(shadow_map.items()):
                    manifest.log(run_id, "INFO", f"VSS snapshot ready for {volume}")
                    logger.info(f"VSS snapshot ready for {volume}: {device}")
            else:
                manifest.log(
                    run_id, "WARN",
                    f"VSS snapshot unavailable: {shadow_session.reason}",
                )
                logger.warning(f"VSS snapshot unavailable: {shadow_session.reason}")

        total_sources = len(target_sources)
        executor      = ThreadPoolExecutor(max_workers=cfg.concurrency)
        ransomware_hit = False

        try:
            for idx, source in enumerate(target_sources):
                label = source.get("label") or source.get("name", "?")

                if not Path(source["path"]).exists():
                    _active_run["errors"].append({
                        "library": label,
                        "error":   f"Source folder not found: {source['path']}",
                    })
                    _active_run["libraries"][label] = {
                        "status": "failed", "pct": 0,
                        "files_transferred": 0, "files_failed": 1, "bytes": 0,
                    }
                    continue

                lib_state: dict[str, Any] = {
                    "status":            "running",
                    "phase":             "scanning",
                    "pct":               0,
                    "files_transferred": 0,
                    "files_failed":      0,
                    "files_total":       0,
                    "bytes":             0,
                    "bytes_total":       0,
                    "bytes_done":        0,
                }
                with _run_mutex:
                    _active_run["libraries"][label] = lib_state
                    _active_run["phase"] = "scanning"
                    _active_run["current_file"] = f"Scanning {label}…"
                manifest.log(run_id, "INFO", f"Scanning {label}: {source['path']}")
                present_paths: list[str] = []
                scan_errors: list[dict] = []
                scan_warnings: list[dict] = []

                try:
                    loop = asyncio.get_running_loop()
                    canary_hit = await asyncio.to_thread(
                        check_source_canaries, cfg, manifest, source
                    )
                    if canary_hit:
                        ransomware_hit = True
                        reasons = canary_hit.get("reasons") or [
                            "Canary file changed or missing"
                        ]
                        lib_state["status"] = "failed"
                        _active_run["errors"].append({
                            "library": label, "error": "; ".join(reasons),
                        })
                        manifest.log(run_id, "ERROR", f"{label}: " + "; ".join(reasons))
                        await _handle_ransomware_hit(
                            manifest, reporter, run_id, label, reasons, canary_hit
                        )
                        break
                    changed_files, skipped = await loop.run_in_executor(
                        executor,
                        lambda s=source, f=full, pp=present_paths, se=scan_errors, sw=scan_warnings: syncer.scan_source(  # type: ignore[misc]
                            s, force_full=f, present_paths=pp,
                            scan_errors=se, scan_warnings=sw,
                        ),
                    )
                    with _run_mutex:
                        _active_run["files_skipped"] += skipped
                    for warning in scan_warnings:
                        manifest.log(
                            run_id, "WARN",
                            f"{label}: {warning.get('file', 'file')} skipped: "
                            f"{warning.get('error', 'unreadable')}",
                        )
                    oversized = [w for w in scan_warnings if w.get("kind") == "oversized"]
                    if oversized:
                        names = ", ".join(
                            f"{w.get('file', 'file')} ({int(w.get('size') or 0) / (1024**3):.1f} GB)"
                            for w in oversized[:3]
                        )
                        if len(oversized) > 3:
                            names += f" and {len(oversized) - 3} more"
                        await reporter.alert_and_notify(
                            level="warn",
                            title="Large file skipped",
                            body=(
                                f"{len(oversized)} file(s) in {label} are larger than the "
                                f"max file size limit and were skipped: {names}."
                            ),
                            run_id=run_id,
                            send_email=False,
                        )
                    guard_hit = await asyncio.to_thread(
                        evaluate_source_guard, cfg, manifest, source, changed_files
                    )
                    if guard_hit:
                        ransomware_hit = True
                        reasons = guard_hit.get("reasons") or [
                            "Suspicious file changes detected"
                        ]
                        lib_state["status"] = "failed"
                        _active_run["errors"].append({
                            "library": label, "error": "; ".join(reasons),
                        })
                        manifest.log(run_id, "ERROR", f"{label}: " + "; ".join(reasons))
                        await _handle_ransomware_hit(
                            manifest, reporter, run_id, label, reasons, guard_hit
                        )
                        break
                    for scan_err in scan_errors:
                        err_entry = dict(scan_err)
                        err_entry.setdefault("library", label)
                        err_entry.setdefault(
                            "file", Path(str(err_entry.get("original_path", ""))).name or "file"
                        )
                        with _run_mutex:
                            lib_state["files_failed"] += 1
                            _active_run["files_failed"] += 1
                            _active_run["errors"].append(err_entry)
                        manifest.log(
                            run_id, "ERROR",
                            f"{err_entry.get('file')}: {err_entry.get('error')}",
                        )
                    total_files = len(changed_files)
                    total_bytes = sum(
                        int(f.get("size") or 0) for f in changed_files
                    )
                    with _run_mutex:
                        lib_state["files_total"] = total_files
                        lib_state["bytes_total"] = total_bytes
                        _active_run["files_total"] = (
                            int(_active_run.get("files_total", 0)) + total_files
                        )
                        _active_run["bytes_total"] = (
                            int(_active_run.get("bytes_total", 0)) + total_bytes
                        )

                    if total_files == 0 and not scan_errors:
                        lib_state["status"] = "success"
                        lib_state["phase"]  = "done"
                        lib_state["pct"]    = 100
                        with _run_mutex:
                            _active_run["current_file"] = ""
                            _active_run["overall_pct"] = max(
                                int(_active_run.get("overall_pct", 0)),
                                round(((idx + 1) / total_sources) * 100),
                            )
                        if (
                            _active_run.get("status") != "cancelling"
                            and not ransomware_hit
                        ):
                            manifest.set_source_baseline(label, present_paths)
                            clear_guard_skip(manifest, label)
                        manifest.log(run_id, "INFO",
                                     f"{label}: all files up-to-date, nothing to copy")
                        continue

                    manifest.log(run_id, "INFO",
                                 f"{label}: {total_files} files to copy, {skipped} skipped")
                    with _run_mutex:
                        lib_state["phase"] = "copying"

                    speed_window = {"bytes": 0, "ts": time.monotonic()}
                    lib_bytes_completed = 0
                    lib_bytes_inflight = {"bytes": 0}
                    lib_files_completed = 0

                    def _library_pct() -> int:
                        if total_bytes > 0:
                            done = lib_bytes_completed + lib_bytes_inflight["bytes"]
                            return max(0, min(100, round(done / total_bytes * 100)))
                        return max(
                            0,
                            min(100, round(lib_files_completed / max(total_files, 1) * 100)),
                        )

                    def _progress_cb(chunk_bytes: int) -> None:
                        with _run_mutex:
                            speed_window["bytes"] += chunk_bytes
                            elapsed = time.monotonic() - speed_window["ts"]
                            if elapsed >= 1.0:
                                _active_run["speed_bps"] = int(
                                    speed_window["bytes"] / elapsed
                                )
                                speed_window["bytes"] = 0
                                speed_window["ts"]    = time.monotonic()
                            lib_bytes_inflight["bytes"] += chunk_bytes
                            if total_bytes > 0:
                                lib_state["bytes_done"] = min(
                                    lib_bytes_completed + lib_bytes_inflight["bytes"],
                                    total_bytes,
                                )
                            lib_pct = _library_pct()
                            lib_state["pct"] = lib_pct
                            _active_run["overall_pct"] = min(
                                100,
                                round(((idx + lib_pct / 100) / total_sources) * 100),
                            )
                            _active_run["bytes_done"] = sum(
                                int(state.get("bytes_done", 0))
                                for state in _active_run["libraries"].values()
                                if isinstance(state, dict)
                            )

                    for f_idx, file_meta in enumerate(changed_files):
                        if _active_run.get("status") == "cancelling":
                            break

                        with _run_mutex:
                            lib_bytes_inflight["bytes"] = 0
                            _active_run["phase"] = "copying"
                            _active_run["current_file"] = file_meta["name"]

                        try:
                            backup_path = await loop.run_in_executor(
                                executor,
                                lambda fm=file_meta: syncer.copy_file(  # type: ignore[misc]
                                    fm, run_id, on_progress=_progress_cb
                                ),
                            )
                            manifest.record_file(
                                run_id, file_meta, backup_path,
                                key_fingerprint=syncer.key_fingerprint,
                            )
                            with _run_mutex:
                                lib_files_completed += 1
                                lib_bytes_completed += int(file_meta["size"])
                                lib_bytes_inflight["bytes"] = 0
                                lib_state["files_transferred"] += 1
                                lib_state["bytes"] += file_meta["size"]
                                lib_state["bytes_done"] = lib_bytes_completed
                                _active_run["files_transferred"] += 1
                                _active_run["bytes_transferred"] += file_meta["size"]
                                lib_pct = _library_pct()
                                lib_state["pct"] = lib_pct
                                _active_run["overall_pct"] = min(
                                    100,
                                    round(((idx + lib_pct / 100) / total_sources) * 100),
                                )
                                _active_run["bytes_done"] = sum(
                                    int(state.get("bytes_done", 0))
                                    for state in _active_run["libraries"].values()
                                    if isinstance(state, dict)
                                )
                                _active_run["current_file"] = ""

                                feed_event = {
                                    "time":         datetime.now(timezone.utc).strftime("%H:%M:%S"),
                                    "file":         file_meta["name"],
                                    "size_mb":      round(file_meta["size"] / (1024 * 1024), 2),
                                    "library":      label,
                                    "checksum_ok":  True,
                                }
                                _active_run["feed"] = [feed_event] + _active_run["feed"][:49]

                        except Exception as file_err:
                            err_msg = str(file_err)
                            logger.error(
                                f"[{label}] File failed: {file_meta['name']} — {err_msg}"
                            )
                            with _run_mutex:
                                lib_bytes_inflight["bytes"] = 0
                                lib_state["bytes_done"] = lib_bytes_completed
                                _active_run["current_file"] = ""
                                lib_state["files_failed"]      += 1
                                _active_run["files_failed"]    += 1
                                _active_run["errors"].append({
                                    "file":          file_meta["name"],
                                    "library":       label,
                                    "error":         err_msg,
                                    "original_path": file_meta.get("original_path"),
                                    "file_meta":     dict(file_meta),
                                })
                            manifest.log(run_id, "ERROR",
                                         f"{file_meta['name']}: {err_msg}")

                            fail_rate = lib_state["files_failed"] / max(total_files, 1)
                            threshold = cfg.circuit_breaker_threshold
                            if fail_rate > threshold and lib_state["files_failed"] >= 3:
                                logger.error(
                                    f"Circuit breaker tripped: {label} "
                                    f"({fail_rate:.0%} failure, threshold {threshold:.0%})"
                                )
                                lib_state["status"] = "circuit_broken"
                                await reporter.send_circuit_breaker_alert(
                                    library=label,
                                    fail_rate_pct=fail_rate * 100,
                                    run_id=run_id,
                                )
                                break

                    with _run_mutex:
                        _active_run["current_file"] = ""
                    if (
                        lib_state["status"] not in ("circuit_broken", "failed", "cancelled")
                        and _active_run.get("status") != "cancelling"
                    ):
                        with _run_mutex:
                            lib_state["pct"] = 100
                            lib_state["phase"] = "done"
                            _active_run["overall_pct"] = min(
                                100,
                                round(((idx + 1) / total_sources) * 100),
                            )

                    # Flush batched manifest commits after each library
                    manifest.flush()

                    if lib_state["status"] not in ("circuit_broken", "failed", "cancelled"):
                        lib_state["status"] = (
                            "partial" if lib_state["files_failed"] > 0 else "success"
                        )
                    if (
                        lib_state["status"] in ("success", "partial")
                        and _active_run.get("status") != "cancelling"
                        and not ransomware_hit
                    ):
                        manifest.set_source_baseline(label, present_paths)
                        clear_guard_skip(manifest, label)

                except FileNotFoundError as src_err:
                    logger.error(f"[{label}] Source missing: {src_err}")
                    lib_state["status"] = "failed"
                    _active_run["errors"].append({"library": label, "error": str(src_err)})
                    manifest.log(run_id, "ERROR", f"{label}: {src_err}")

                except Exception as lib_err:
                    logger.error(f"[{label}] Library failed: {lib_err}")
                    lib_state["status"] = "failed"
                    _active_run["errors"].append({"library": label, "error": str(lib_err)})
                    manifest.log(run_id, "ERROR", f"{label}: {lib_err}")

        finally:
            executor.shutdown(wait=True, cancel_futures=True)

        with _run_mutex:
            _active_run["phase"] = "finalizing"
            _active_run["current_file"] = ""

        if not ransomware_hit and _active_run.get("status") != "cancelling":
            await _retry_locked_files(run_id, cfg=cfg, syncer=syncer, manifest=manifest)

        lib_statuses = [v["status"] for v in _active_run["libraries"].values()]
        if not lib_statuses or all(s == "success" for s in lib_statuses):
            final_status = "success"
        elif all(s in ("failed", "circuit_broken") for s in lib_statuses):
            final_status = "failed"
        else:
            final_status = "partial"
        if ransomware_hit:
            final_status = "failed"

        with _run_mutex:
            # A cancelled run stays "cancelling" in the live state until cleanup ends.
            if _active_run.get("status") == "cancelling":
                final_status = "cancelled"
            if ransomware_hit:
                final_status = "failed"
            finish_iso = datetime.now(timezone.utc).isoformat()
            if final_status != "cancelled":
                _active_run["overall_pct"] = 100
                _active_run["bytes_done"] = _active_run.get("bytes_transferred", 0)
                libraries = _active_run.get("libraries")
                if isinstance(libraries, dict):
                    for state in libraries.values():
                        if (
                            isinstance(state, dict)
                            and state.get("status") in ("success", "partial")
                        ):
                            state["pct"] = 100
                            state["phase"] = "done"
            _active_run["phase"] = "done"
            _active_run["current_file"] = ""
            if final_status == "cancelled":
                _active_run["status"] = "cancelling"
            else:
                _active_run["status"] = final_status
                _active_run["finished_at"] = finish_iso

        run_state = {**_active_run, "status": final_status, "finished_at": finish_iso}
        manifest.finalize_run(run_id, run_state)

        await _backup_manifest_to_ssd(cfg=cfg, manifest=manifest)
        if not ransomware_hit:
            report_state = {**_active_run, "status": final_status, "finished_at": finish_iso}
            await reporter.send_run_report(report_state)
        try:
            console_enabled = getattr(cfg, "console_enabled", False)
            console_token = getattr(cfg, "console_agent_token", "")
            if console_enabled is True and isinstance(console_token, str) and console_token:
                await asyncio.to_thread(console_agent.send_heartbeat, cfg, manifest, syncer)
        except Exception as console_err:
            logger.debug(f"Console heartbeat after run failed: {console_err}")

        if final_status == "success" and getattr(cfg, "retention_auto_prune", True) is True:
            try:
                await _do_prune(cfg, syncer, reporter)
            except Exception as prune_err:
                logger.warning(f"Auto prune failed: {prune_err}")

        if (
            final_status == "success"
            and getattr(cfg, "cloud_enabled", False) is True
            and getattr(cfg, "cloud_sync_after_backup", True) is True
        ):
            cloud_info = cloud_status(cfg, syncer)
            if not cloud_info["available"]:
                logger.warning(f"Auto cloud sync skipped: {cloud_info['reason']}")
                with _cloud_state_lock:
                    _cloud_state["last_error"] = cloud_info["reason"]
            elif _claim_cloud_sync():
                await asyncio.to_thread(_run_cloud_sync_job, cfg, manifest, syncer)
            else:
                logger.info("Auto cloud sync skipped: a cloud sync is already running")

        if (
            final_status == "success"
            and getattr(cfg, "offline_enabled", False) is True
            and not is_backups_paused(manifest)
        ):
            try:
                if _claim_offline_copy():
                    await asyncio.to_thread(_run_offline_copy_job, cfg, manifest)
                else:
                    logger.info("Offline copy skipped: a copy is already running")
            except Exception as offline_err:
                logger.warning(f"Auto offline copy failed: {offline_err}")

        with _run_mutex:
            if final_status == "cancelled":
                _active_run["status"] = "cancelled"
                _active_run["finished_at"] = finish_iso

        logger.info(f"Run #{run_id} complete — {final_status}")

        if final_status == "success" and scheduler:
            scheduler.reset_missed_alert()

    except Exception as fatal_err:
        logger.error(f"Fatal backup error: {fatal_err}", exc_info=True)
        with _run_mutex:
            _active_run["status"]      = "failed"
            _active_run["phase"]       = "done"
            _active_run["current_file"] = ""
            _active_run["finished_at"] = datetime.now(timezone.utc).isoformat()
            fatal_state = dict(_active_run)
        manifest.finalize_run(run_id, fatal_state)
        await reporter.alert_and_notify(
            level="critical", title="GhostBackup fatal error",
            body=str(fatal_err), run_id=run_id, send_email=True,
        )
    finally:
        if shadow_session is not None:
            try:
                await asyncio.to_thread(shadow_session.stop)
            except Exception as stop_err:
                logger.warning(f"VSS snapshot cleanup failed: {stop_err}")
        try:
            syncer.clear_shadow_map()
        except Exception:
            pass
        with _run_mutex:
            _run_in_progress = False


async def _retry_locked_files(
    run_id: int,
    cfg: Optional["ConfigManager"] = None,
    syncer: Optional["LocalSyncer"] = None,
    manifest: Optional["ManifestDB"] = None,
) -> None:
    """Attempt a second pass on files that failed due to locking."""
    cfg      = cfg      or _config
    syncer   = syncer   or _syncer
    manifest = manifest or _manifest
    if not all([cfg, syncer, manifest]):
        raise RuntimeError("Retry dependencies not initialised")
    # Narrow types for mypy — guaranteed non-None after the guard above
    cfg = cast(ConfigManager, cfg)
    syncer = cast(LocalSyncer, syncer)
    manifest = cast(ManifestDB, manifest)
    if _active_run is None:
        raise RuntimeError("No active run — cannot retry locked files")

    locked = [
        e for e in _active_run.get("errors", [])
        if "locked" in e.get("error", "").lower()
        or "permission" in e.get("error", "").lower()
    ]
    if not locked:
        return

    logger.info(f"Retrying {len(locked)} locked file(s)…")
    loop = asyncio.get_running_loop()

    for err_entry in locked:
        file_meta = dict(err_entry.get("file_meta") or {})
        src_path = err_entry.get("original_path") or file_meta.get("original_path") or err_entry.get("file", "")
        if not src_path:
            continue

        if not file_meta:
            label = err_entry.get("library", "")
            src = Path(src_path)
            if not src.exists():
                continue
            try:
                stat = src.stat()
                source_root = next(
                    (s["path"] for s in cfg.get_enabled_sources()
                     if s.get("label") == label),
                    str(src.parent),
                )
                rel_path = err_entry.get("rel_path")
                if not rel_path:
                    try:
                        rel_path = str(src.relative_to(Path(source_root)))
                    except ValueError:
                        rel_path = src.name
                file_meta = {
                    "source_label":  label,
                    "name":          src.name,
                    "original_path": str(src),
                    "rel_path":      str(rel_path),
                    "size":          stat.st_size,
                    "mtime":         stat.st_mtime,
                    "xxhash":        syncer.hash_file(src),
                }
            except Exception as probe_err:
                err_entry["retried"] = True
                err_entry["retry_error"] = str(probe_err)
                manifest.log(
                    run_id, "ERROR",
                    f"Locked file retry failed: {err_entry.get('file', src_path)} — {probe_err}",
                )
                logger.warning(
                    f"Locked file retry failed: {err_entry.get('file', src_path)} — {probe_err}"
                )
                continue

        try:
            backup_path = await loop.run_in_executor(
                None, lambda fm=file_meta: syncer.copy_file(fm, run_id)  # type: ignore[misc]
            )
            manifest.record_file(run_id, file_meta, backup_path)
            size = int(file_meta.get("size", 0) or 0)
            label = str(file_meta.get("source_label") or err_entry.get("library") or "")
            with _run_mutex:
                _active_run["files_transferred"] += 1
                _active_run["files_failed"] = max(_active_run["files_failed"] - 1, 0)
                _active_run["bytes_transferred"] = _active_run.get("bytes_transferred", 0) + size
                lib_state = (_active_run.get("libraries") or {}).get(label)
                if isinstance(lib_state, dict):
                    lib_state["files_transferred"] = lib_state.get("files_transferred", 0) + 1
                    lib_state["files_failed"] = max(lib_state.get("files_failed", 0) - 1, 0)
                    lib_state["bytes"] = lib_state.get("bytes", 0) + size
                err_entry["retried"] = True
                err_entry["retry_succeeded"] = True
            name = file_meta.get("name", src_path)
            manifest.log(run_id, "INFO", f"Locked file retry succeeded: {name}")
            logger.info(f"Locked file retry succeeded: {name}")
        except Exception as retry_err:
            err_entry["retried"] = True
            err_entry["retry_error"] = str(retry_err)
            name = file_meta.get("name", src_path)
            manifest.log(run_id, "ERROR", f"Locked file retry failed: {name} — {retry_err}")
            logger.warning(f"Locked file retry failed: {name} — {retry_err}")

    with _run_mutex:
        libraries = _active_run.get("libraries")
        if isinstance(libraries, dict):
            for state in libraries.values():
                if (
                    isinstance(state, dict)
                    and state.get("status") in ("partial", "circuit_broken")
                    and state.get("files_failed", 0) == 0
                ):
                    state["status"] = "success"


async def _backup_manifest_to_ssd(
    cfg: Optional["ConfigManager"] = None,
    manifest: Optional["ManifestDB"] = None,
) -> None:
    """Copy the manifest database to the SSD after every successful run.

    Keeps the 3 most recent copies with timestamps to protect against
    corruption overwriting the only backup.
    """
    cfg      = cfg      or _config
    manifest = manifest or _manifest
    if cfg is None or manifest is None:
        return
    if not cfg.ssd_path:
        return
    try:
        try:
            ssd_root = local_target_path(cfg.ssd_path)
        except NetworkTargetError:
            return
        dest_dir = Path(ssd_root) / ".ghostbackup"
        dest_dir.mkdir(parents=True, exist_ok=True)
        # Timestamped consistent snapshot for rotation
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        db_dest = dest_dir / f"ghostbackup_{ts}.db"
        encrypted = await asyncio.to_thread(snapshots.write_manifest_snapshot, manifest, cfg, db_dest)
        # Also keep a latest snapshot for easy access
        latest = dest_dir / "ghostbackup.db"
        await asyncio.to_thread(snapshots.write_manifest_snapshot, manifest, cfg, latest)
        # Prune old copies — keep only the 3 most recent
        backups = sorted(dest_dir.glob("ghostbackup_*.db"), reverse=True)
        for old in backups[3:]:
            old.unlink(missing_ok=True)
        mode = "encrypted" if encrypted else "plain"
        logger.info(f"Manifest DB backed up to SSD: {db_dest} ({mode}, {len(backups)} copies, kept 3)")
    except Exception as db_err:
        logger.warning(f"Manifest DB backup to SSD failed: {db_err}")


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health")
async def health(cfg: ConfigManager = Depends(provide_config),
                 scheduler: BackupScheduler = Depends(get_scheduler),
                 syncer: LocalSyncer = Depends(get_syncer)):
    return {
        "status":            "ok",
        "version":           app.version,
        "scheduler_running": scheduler.is_running() if scheduler else False,
        "next_run":          scheduler.next_run_time() if scheduler else None,
        "schedule": {
            "time": cfg.schedule_time,
            "timezone": cfg.timezone,
            "label": f"Daily at {cfg.schedule_time} {cfg.timezone}",
        },
        "encryption_active": syncer.encryption_active if syncer else False,
        "hkdf_salt_active":  bool(cfg.hkdf_salt != b"ghostbackup-stream-v1"),
        "key_storage":       cfg.key_storage_method,
        "service_running":   _service_is_running(cfg),
    }


@app.get("/health/deep")
@_limiter.limit("10/minute")
async def health_deep(request: Request,
                      cfg: ConfigManager = Depends(provide_config),
                      manifest: ManifestDB = Depends(get_manifest),
                      syncer: LocalSyncer = Depends(get_syncer),
                      scheduler: BackupScheduler = Depends(get_scheduler),
                      reporter: Reporter = Depends(get_reporter)):
    """
    Comprehensive health check for external monitoring.
    Returns SSD status, last backup age, encryption, integrity spot-check,
    scheduler state, drill status, and overall assessment.
    """
    from syncer import get_ssd_status

    # SSD
    ssd = _ssd_status_payload(cfg)
    ssd_connected = ssd.get("status") == "ok"
    ssd_free_gb = ssd.get("available_gb", 0)

    secondary_ssd = _ssd_status_payload(cfg, "secondary") if cfg.secondary_ssd_path else None
    secondary_connected = secondary_ssd.get("status") == "ok" if secondary_ssd else None

    # Last backup
    last_run = manifest.get_latest_successful_run()
    last_age_hours = None
    last_status = None
    if last_run:
        last_dt = datetime.fromisoformat(last_run["started_at"])
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        last_age_hours = round(
            (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600, 1
        )
        last_status = last_run["status"]

    # Spot-check (up to 5 random files)
    spot = {"checked": 0, "passed": 0, "failed": 0}
    try:
        if last_run:
            all_files = manifest.get_files(last_run["id"])
            if all_files:
                sample = random.sample(all_files, min(5, len(all_files)))
                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(
                    None, lambda: syncer.verify_files(sample, count_files=True)
                )
                files_verified = result.get("files_verified", result["verified"])
                files_failed = result.get("files_failed", result["failed"])
                files_missing = result.get("files_missing", result["missing"])
                spot = {
                    "checked": files_verified + files_failed + files_missing,
                    "passed": files_verified,
                    "failed": files_failed + files_missing,
                }
    except Exception as e:
        logger.warning(f"Deep health spot-check error: {e}")

    # Manifest
    manifest_ok = True
    manifest_size_mb: float = 0.0
    try:
        manifest_size_mb = round(manifest.db_path.stat().st_size / (1024 * 1024), 1)
    except Exception:
        manifest_ok = False

    # Restore drill
    drill_last = manifest.get_last_drill_completion()
    drill_overdue = False
    drill_days_remaining = None
    if drill_last:
        drill_dt = datetime.fromisoformat(drill_last)
        if drill_dt.tzinfo is None:
            drill_dt = drill_dt.replace(tzinfo=timezone.utc)
        days_since = (datetime.now(timezone.utc) - drill_dt).days
        drill_overdue = days_since >= 30
        drill_days_remaining = max(0, 30 - days_since)

    # Overall assessment
    overall = "healthy"
    if not ssd_connected or not syncer.encryption_active or spot["failed"] > 0:
        overall = "unhealthy"
    elif (last_age_hours and last_age_hours > 36) or drill_overdue or \
         (secondary_connected is False):
        overall = "degraded"

    return {
        "ssd_connected":               ssd_connected,
        "ssd_free_gb":                 ssd_free_gb,
        "secondary_ssd_connected":     secondary_connected,
        "last_backup_age_hours":       last_age_hours,
        "last_backup_status":          last_status,
        "encryption_active":           syncer.encryption_active if syncer else False,
        "key_storage":                 cfg.key_storage_method,
        "manifest_ok":                 manifest_ok,
        "manifest_size_mb":            manifest_size_mb,
        "spot_check":                  spot,
        "scheduler_running":           scheduler.is_running() if scheduler else False,
        "next_backup":                 scheduler.next_run_time() if scheduler else None,
        "restore_drill_overdue":       drill_overdue,
        "restore_drill_days_remaining": drill_days_remaining,
        "version":                     app.version,
        "overall":                     overall,
    }


@app.get("/ssd/status")
async def ssd_status(
    target: Literal["primary", "secondary"] = "primary",
    cfg: ConfigManager = Depends(provide_config),
):
    return _ssd_status_payload(cfg, target)


@app.post("/ssd/test")
@_limiter.limit("10/minute")
async def test_ssd_target(
    request: Request,
    req: SsdTestRequest,
    cfg: ConfigManager = Depends(provide_config),
):
    if req.target == "secondary":
        path = cfg.secondary_ssd_path
        username = getattr(cfg, "smb_secondary_username", "")
        password = getattr(cfg, "smb_secondary_password", "")
    else:
        path = cfg.ssd_path
        username = getattr(cfg, "smb_primary_username", "")
        password = getattr(cfg, "smb_primary_password", "")
    if not path:
        raise HTTPException(400, f"No {req.target} target is configured")
    if is_unc_path(path) and not cfg.encryption_enabled:
        raise HTTPException(
            400, "Encryption must be enabled for an SMB network share target"
        )

    def _check() -> dict:
        status = get_ssd_status(path, username=username, password=password)
        if status.get("status") != "ok":
            raise RuntimeError(str(status.get("error") or "Target is not reachable"))
        probe_target_writable(path)
        return status

    try:
        status = await asyncio.to_thread(_check)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "message": "Connection OK", "status": status}


@app.get("/vss/status")
async def get_vss_status(cfg: ConfigManager = Depends(provide_config)):
    enabled = bool(getattr(cfg, "vss_enabled", True))
    return await asyncio.to_thread(vss_status, enabled, True)


# ── Cloud / offsite storage ───────────────────────────────────────────────────

@app.get("/cloud/status")
async def get_cloud_status(
    cfg: ConfigManager = Depends(provide_config),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    return _cloud_status_payload(cfg, syncer)


@app.patch("/settings/cloud")
async def update_cloud_settings(
    req: CloudSettingsRequest,
    cfg: ConfigManager = Depends(provide_config),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    field_map = {
        "enabled": "cloud_enabled",
        "endpoint": "cloud_endpoint",
        "region": "cloud_region",
        "bucket": "cloud_bucket",
        "prefix": "cloud_prefix",
        "access_key_id": "cloud_access_key_id",
        "path_style": "cloud_path_style",
        "allow_http": "cloud_allow_http",
        "sync_after_backup": "cloud_sync_after_backup",
        "lock_days": "cloud_lock_days",
    }
    updates: dict[str, Any] = {}
    for req_field, cfg_key in field_map.items():
        value = getattr(req, req_field)
        if value is not None:
            updates[cfg_key] = value
    ignored: list[str] = []
    if updates:
        try:
            cfg.validate_update(updates)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    if req.secret_access_key is not None and req.secret_access_key.strip():
        saved = cfg.save_secret(
            "cloud_secret_access_key", req.secret_access_key.strip()
        )
        if not saved:
            raise HTTPException(
                400,
                "Could not save the cloud secret in the system credential store. "
                "Set GHOSTBACKUP_CLOUD_SECRET_ACCESS_KEY instead.",
            )
    if updates:
        try:
            ignored = cfg.update(updates)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    response: dict[str, Any] = {
        "message": "Cloud settings updated",
        "cloud": _cloud_status_payload(cfg, syncer),
    }
    if ignored:
        response["ignored_keys"] = ignored
    return response


@app.post("/cloud/test")
@_limiter.limit("5/minute")
async def test_cloud_connection(
    request: Request,
    cfg: ConfigManager = Depends(provide_config),
):
    status = cloud_status(cfg)
    if not status["engine_available"] or not status["configured"]:
        raise HTTPException(400, status["reason"] or "Cloud settings are incomplete")
    try:
        def _check() -> None:
            CloudBackend(cfg).list(CLOUD_MANIFEST_PREFIX)
        await asyncio.to_thread(_check)
    except CloudError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "message": "Cloud connection OK"}


@app.post("/cloud/sync")
@_limiter.limit("10/minute")
async def start_cloud_sync(
    request: Request,
    background_tasks: BackgroundTasks,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    if is_backups_paused(manifest):
        raise HTTPException(
            409,
            "Backups are paused after a possible ransomware attack. Check your files, "
            "then click Resume backups in Settings.",
        )
    status = cloud_status(cfg, syncer)
    if not status["enabled"]:
        raise HTTPException(400, "Cloud sync is turned off")
    if not status["available"]:
        raise HTTPException(400, status["reason"] or "Cloud sync is not ready")
    if not _claim_cloud_sync():
        raise HTTPException(409, "A cloud sync is already running")
    background_tasks.add_task(_run_cloud_sync_job, cfg, manifest, syncer)
    return {"message": "Cloud sync started", "syncing": True}


@app.get("/cloud/runs")
async def get_cloud_runs(
    limit: int = Query(default=30, ge=1, le=200),
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    _require_cloud_restore(cfg, syncer)
    cloud = CloudSyncer(cfg, manifest, syncer)
    try:
        return await asyncio.to_thread(lambda: cloud.list_runs(limit=limit, force=True))
    except CloudError as exc:
        raise HTTPException(400, str(exc))


@app.get("/cloud/runs/{run_id}")
async def get_cloud_run(
    run_id: int,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    _require_cloud_restore(cfg, syncer)
    cloud = CloudSyncer(cfg, manifest, syncer)
    try:
        run = await asyncio.to_thread(cloud.get_run, run_id, True)
    except CloudError as exc:
        raise HTTPException(400, str(exc))
    if not run:
        raise HTTPException(404, f"Cloud run #{run_id} not found")
    return run


@app.get("/cloud/runs/{run_id}/files")
async def get_cloud_run_files(
    run_id: int,
    library: Optional[str] = None,
    mode: Literal["snapshot", "changed"] = Query(default="snapshot"),
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    _require_cloud_restore(cfg, syncer)
    cloud = CloudSyncer(cfg, manifest, syncer)
    loader = cloud.get_files if mode == "changed" else cloud.get_snapshot_files
    try:
        return await asyncio.to_thread(loader, run_id, library)
    except CloudError as exc:
        raise HTTPException(400, str(exc))


@app.post("/cloud/restore")
@_limiter.limit("5/minute")
async def restore_from_cloud(
    request: Request,
    req: CloudRestoreRequest,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
):
    _require_cloud_restore(cfg, syncer)
    cloud = CloudSyncer(cfg, manifest, syncer)
    try:
        run = await asyncio.to_thread(cloud.get_run, req.run_id, True)
        if not run:
            raise HTTPException(404, f"Cloud run #{req.run_id} not found")
        if run.get("status") not in ("success", "partial"):
            raise_gb("GB-E040")
        loader = cloud.get_files if req.mode == "changed" else cloud.get_snapshot_files
        files = await asyncio.to_thread(loader, req.run_id, req.library)
        if req.subfolder:
            files = [f for f in files if path_has_subfolder(f.get("original_path", ""), req.subfolder)]
        if req.paths is not None:
            wanted = set(req.paths)
            files = [f for f in files if f.get("original_path") in wanted]
    except CloudError as exc:
        raise HTTPException(400, str(exc))
    if not files:
        raise_gb("GB-E041", 404)

    use_original = req.use_original_path
    dest_root = None
    if use_original:
        dest_label = "Original locations"
    else:
        raw_dest = req.destination or ""
        if not raw_dest.strip():
            raise_gb("GB-E042")
        if "\x00" in raw_dest:
            raise_gb("GB-E042")
        if ".." in Path(raw_dest).parts:
            raise_gb("GB-E042")
        dest_resolved = Path(raw_dest).resolve()
        if os.name == "nt":
            drive = dest_resolved.drive
            if not drive or not drive[0].isalpha():
                raise_gb("GB-E042")
        dest_root = Path(dest_resolved)
        dest_label = raw_dest

    if req.dry_run:
        sources = cfg.get_enabled_sources()
        if use_original:
            preview = []
            for f in files:
                original = (f.get("original_path") or "").strip()
                preview.append({
                    "name": f["name"],
                    "size": f.get("size", 0),
                    "path": f.get("backup_path", ""),
                    "exists": bool(original) and Path(original).exists(),
                })
        else:
            if dest_root is None:
                raise_gb("GB-E042")
            preview = [
                {
                    "name": f["name"],
                    "size": f.get("size", 0),
                    "path": f.get("backup_path", ""),
                    "exists": (dest_root / restore_rel_path(f, sources)).resolve().exists(),
                }
                for f in files
            ]
        return {
            "dry_run": True,
            "files_to_restore": len(files),
            "destination": dest_label,
            "existing_files": sum(1 for p in preview if p["exists"]),
            "files": preview,
        }

    global _restore_active
    if _restore_active:
        raise HTTPException(409, "A restore operation is already in progress")
    _restore_active = True
    _start_restore_progress(files, dest_label, "cloud", req.run_id)
    loop = asyncio.get_running_loop()
    try:
        result = await loop.run_in_executor(
            None,
            lambda: cloud.restore_files(
                files,
                req.destination or "",
                overwrite=req.overwrite,
                use_original_path=req.use_original_path,
                on_progress=_restore_progress_callback(),
            ),
        )
        manifest.record_drill(
            restore_run_id=req.run_id,
            notes=f"Cloud restore of run #{req.run_id} to {dest_label}",
        )
        _finish_restore_progress(result)
        skipped = result.get("skipped", 0)
        message = (
            f"Cloud restore complete — {result.get('restored', 0)} files "
            f"written to {dest_label}"
        )
        if skipped:
            message += (
                f", {skipped} left alone because a file of that name was already "
                f"there (turn on overwrite to replace them)"
            )
        return {
            "dry_run": False,
            "message": message,
            "files_count": result.get("restored", 0),
            "files_skipped": skipped,
            "files_failed": result.get("failed", 0),
            "destination": dest_label,
            "errors": result.get("errors", []),
        }
    except Exception as exc:
        _finish_restore_progress(error=str(exc))
        raise HTTPException(500, f"Cloud restore failed: {exc}")
    finally:
        _restore_active = False


# ── Ransomware guard and offline drive copy ──────────────────────────────────

@app.get("/security/status")
async def get_security_status(
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
):
    return _security_status_payload(cfg, manifest)


@app.patch("/settings/security")
async def update_security_settings(
    req: SecuritySettingsRequest,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
):
    updates = req.model_dump(exclude_none=True)
    ignored: list[str] = []
    if updates:
        try:
            ignored = cfg.update(updates)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    response: dict[str, Any] = {
        "message": "Security settings updated",
        "security": _security_status_payload(cfg, manifest),
    }
    if ignored:
        response["ignored_keys"] = ignored
    return response


@app.post("/security/resume")
async def resume_after_ransomware(
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    reporter: Reporter = Depends(get_reporter),
):
    if not is_backups_paused(manifest):
        raise HTTPException(400, "Backups are not paused")
    await asyncio.to_thread(resume_backups, cfg, manifest)
    if reporter:
        reporter.alerts.add(
            "info",
            "Backups resumed",
            "Backups and cloud sync are running again after the ransomware pause.",
        )
    logger.info("Backups resumed after ransomware pause")
    return {
        "message": "Backups resumed",
        "security": _security_status_payload(cfg, manifest),
    }


@app.post("/security/offline/copy")
@_limiter.limit("5/minute")
async def start_offline_copy(
    request: Request,
    background_tasks: BackgroundTasks,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    reporter: Reporter = Depends(get_reporter),
):
    status = offline_status(cfg)
    if not status["enabled"]:
        raise HTTPException(400, "Offline copy is turned off")
    if not status["path"]:
        raise HTTPException(400, "Offline copy folder is not set")
    if not status["engine_available"]:
        raise HTTPException(400, status["reason"] or "Storage engine is not available")
    if not status["connected"]:
        raise HTTPException(400, status["reason"] or "Offline drive is not connected")
    if not _claim_offline_copy():
        raise HTTPException(409, "An offline copy is already running")
    background_tasks.add_task(_run_offline_copy_job, cfg, manifest, reporter)
    return {"message": "Offline copy started", "copying": True}


@app.get("/dashboard")
async def dashboard(cfg: ConfigManager = Depends(provide_config),
                    manifest: ManifestDB = Depends(get_manifest),
                    scheduler: BackupScheduler = Depends(get_scheduler)):
    runs = manifest.get_runs(limit=30)
    last = runs[0] if runs else None
    if isinstance(last, dict) and last.get("id") is not None:
        full_last = manifest.get_run(int(last["id"]))
        if isinstance(full_last, dict):
            last = full_last
    ssd  = _ssd_status_payload(cfg)
    last_verify = manifest.get_last_verify()
    if not isinstance(last_verify, dict):
        last_verify = None
    last_drill = manifest.get_last_drill_completion()
    if not isinstance(last_drill, str):
        last_drill = None
    return {
        "runs":        runs,
        "last_run":    last,
        "ssd_storage": ssd,
        "next_run":    scheduler.next_run_time() if scheduler else None,
        "schedule": {
            "time": cfg.schedule_time,
            "timezone": cfg.timezone,
            "label": f"Daily at {cfg.schedule_time} {cfg.timezone}",
        },
        "active_run":  _get_active_run_snapshot(),
        "protection": {
            "encryption_enabled": bool(cfg.encryption_enabled),
            "secondary_ssd":      bool(cfg.secondary_ssd_path),
            "vss":               vss_status(bool(getattr(cfg, "vss_enabled", True))),
            "cloud":             _cloud_status_payload(cfg, _syncer),
            "ransomware":        _security_status_payload(cfg, manifest),
            "last_verify":        last_verify,
            "last_drill":         last_drill,
            "retention": {
                "daily_days":  cfg.retention_daily_days,
                "all_versions_days": getattr(cfg, "retention_all_versions_days", 30),
                "weekly_days": cfg.retention_weekly_days,
                "guard_days":  cfg.retention_guard_days,
                "auto_prune":  bool(getattr(cfg, "retention_auto_prune", True)),
            },
        },
    }


@app.post("/run/start")
@_limiter.limit("10/minute")
async def start_run(request: Request, req: RunRequest, background_tasks: BackgroundTasks,
                    cfg: ConfigManager = Depends(provide_config),
                    manifest: ManifestDB = Depends(get_manifest),
                    reporter: Reporter = Depends(get_reporter),
                    syncer: LocalSyncer = Depends(get_syncer),
                    scheduler: BackupScheduler = Depends(get_scheduler)):
    if _service_is_running(cfg):
        raise HTTPException(
            409,
            "The background service is running and owns backups. Stop the service "
            "before starting a backup from the app.",
        )
    if is_backups_paused(manifest):
        raise HTTPException(
            409,
            "Backups are paused after a possible ransomware attack. Check your files, "
            "then click Resume backups in Settings.",
        )
    with _run_mutex:
        if _active_run and _active_run.get("status") == "cancelling":
            raise HTTPException(
                409,
                "The cancelled backup is still stopping. Try again when it finishes.",
            )
        if _run_is_active_locked():
            raise_gb("GB-E020", 409)
    background_tasks.add_task(
        run_backup_job, req.full, req.sources,
        cfg, manifest, reporter, syncer, scheduler,
    )
    return {"message": "Backup job started", "full": req.full}


@app.post("/run/stop")
async def stop_run():
    with _run_mutex:
        if not _active_run or _active_run.get("status") != "running":
            raise HTTPException(400, "No active run to stop")
        _active_run["status"] = "cancelling"
    return {"message": "Run cancellation requested"}


@app.get("/run/status")
async def run_status():
    with _run_mutex:
        if not _active_run:
            return {"status": "idle"}
        return dict(_active_run)


@app.get("/versions")
async def get_versioned_files(
    search: Optional[str] = Query(default=None, max_length=500),
    library: Optional[str] = Query(default=None, max_length=200),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    manifest: ManifestDB = Depends(get_manifest),
):
    return manifest.get_versioned_files(
        search=search, library=library, limit=limit, offset=offset,
    )


@app.get("/versions/history")
async def get_file_versions(
    source_label: str = Query(min_length=1, max_length=200),
    original_path: str = Query(min_length=1, max_length=4096),
    manifest: ManifestDB = Depends(get_manifest),
):
    return manifest.get_file_versions(source_label, original_path)


@app.get("/runs")
async def get_runs(limit: int = Query(default=30, ge=1, le=1000), offset: int = Query(default=0, ge=0),
                   manifest: ManifestDB = Depends(get_manifest)):
    return manifest.get_runs(limit=limit, offset=offset)


@app.get("/runs/export")
async def export_runs_csv(limit: int = Query(default=1000, ge=1, le=10000),
                          manifest: ManifestDB = Depends(get_manifest)):
    runs = manifest.get_runs(limit=limit, offset=0)
    buf = io.StringIO()
    fields = ["run_id", "started_at", "finished_at", "status", "files_transferred",
              "files_failed", "files_skipped", "bytes_transferred", "duration_seconds"]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()

    def csv_safe(value):
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
            return "'" + value
        return value

    for r in runs:
        row = {k: r.get(k, "") for k in fields}
        row["run_id"] = r.get("run_id", r.get("id", ""))
        writer.writerow({k: csv_safe(v) for k, v in row.items()})
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=ghostbackup_runs.csv"},
    )


@app.get("/runs/{run_id}")
async def get_run(run_id: int, manifest: ManifestDB = Depends(get_manifest)):
    run = manifest.get_run(run_id)
    if not run:
        raise HTTPException(404, f"Run #{run_id} not found")
    run["snapshot_summary"] = manifest.get_snapshot_library_summary(run_id)
    return run


@app.get("/reports/health")
async def health_report(cfg: ConfigManager = Depends(provide_config),
                        manifest: ManifestDB = Depends(get_manifest)):
    """Health report as a print-ready HTML page, saved to PDF by the app."""
    runs = manifest.get_runs(limit=30)
    meta = {
        "version":            app.version,
        "generated":          datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "schedule":           f"Daily at {cfg.schedule_time} ({cfg.timezone})",
        "ssd_path":           cfg.ssd_path or "Not set",
        "secondary_ssd_path": cfg.secondary_ssd_path or "Not set",
        "encryption":         "Enabled" if cfg.encryption_enabled else "Disabled",
        "retention": (
            f"All versions {getattr(cfg, 'retention_all_versions_days', 30)} days · "
            f"Daily {cfg.retention_daily_days} days · "
            f"Weekly {cfg.retention_weekly_days} days"
        ),
        "last_verify":        manifest.get_last_verify(),
        "last_drill":         manifest.get_last_drill_completion(),
    }
    return Response(content=build_health_report_html(runs, meta), media_type="text/html")


@app.get("/runs/{run_id}/logs")
async def get_run_logs(run_id: int, level: str = "ALL",
                       manifest: ManifestDB = Depends(get_manifest)):
    return manifest.get_logs(run_id, level=level if level != "ALL" else None)


@app.get("/runs/{run_id}/files")
async def get_run_files(run_id: int, library: Optional[str] = None,
                        mode: Literal["snapshot", "changed"] = Query(default="snapshot"),
                        manifest: ManifestDB = Depends(get_manifest)):
    if mode == "changed":
        return manifest.get_files(run_id, library=library)
    return manifest.get_snapshot_files(run_id, library=library)


@app.get("/config")
async def get_config(cfg: ConfigManager = Depends(provide_config)):
    return cfg.to_dict_safe()


@app.patch("/config")
async def update_config(req: ConfigUpdateRequest,
                        cfg: ConfigManager = Depends(provide_config),
                        scheduler: BackupScheduler = Depends(get_scheduler),
                        watcher: FileWatcher = Depends(get_watcher)):
    updates         = req.model_dump(exclude_none=True)
    supplied_passwords = {
        "smb_primary_password": updates.pop("smb_primary_password", None),
        "smb_secondary_password": updates.pop("smb_secondary_password", None),
    }
    watcher_enabled = updates.get("watcher_enabled")
    for username_key, password_key, env_var in (
        ("smb_primary_username", "smb_primary_password", "GHOSTBACKUP_SMB_PRIMARY_PASSWORD"),
        ("smb_secondary_username", "smb_secondary_password", "GHOSTBACKUP_SMB_SECONDARY_PASSWORD"),
    ):
        if username_key in updates and updates[username_key] is not None:
            supplied_name = str(updates[username_key]).strip()
        else:
            supplied_name = str(getattr(cfg, username_key, "") or "")
        supplied_password = supplied_passwords[password_key]
        if isinstance(supplied_password, str) and supplied_password.strip():
            if not supplied_name:
                raise HTTPException(
                    400, f"A username is required when saving {password_key}"
                )
            continue
        if supplied_password is not None and not isinstance(supplied_password, str):
            raise HTTPException(400, f"{password_key} must be a string")
        if not supplied_name:
            continue
        existing_name = str(getattr(cfg, username_key, "") or "")
        existing_password = str(getattr(cfg, password_key, "") or "")
        if supplied_name != existing_name or not existing_password:
            raise HTTPException(
                400,
                f"SMB password is required for {username_key}. Save it once so it can be "
                f"stored in the system credential store, or set {env_var}.",
            )
    try:
        cfg.validate_update(updates)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    for password_key, env_var in (
        ("smb_primary_password", "GHOSTBACKUP_SMB_PRIMARY_PASSWORD"),
        ("smb_secondary_password", "GHOSTBACKUP_SMB_SECONDARY_PASSWORD"),
    ):
        value = supplied_passwords[password_key]
        if isinstance(value, str) and value.strip():
            if not cfg.save_secret(password_key, value):
                raise HTTPException(
                    400,
                    f"Could not save the SMB password in the system credential store. "
                    f"Set {env_var} instead.",
                )
    try:
        ignored = cfg.update(updates)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    service_owns_background = _service_is_running(cfg)
    if (
        ("schedule_time" in updates or "timezone" in updates)
        and scheduler
        and scheduler.is_running()
    ):
        scheduler.reschedule(cfg.schedule_time, cfg.timezone)
    global _syncer
    if _manifest is not None:
        _syncer = LocalSyncer(cfg, _manifest)
        if scheduler:
            scheduler.set_syncer(_syncer)
    if not service_owns_background:
        if watcher_enabled is True and watcher and not watcher.is_running:
            if cfg.get_enabled_sources():
                watcher.reload_sources()
        elif watcher_enabled is False and watcher and watcher.is_running:
            watcher.stop()
    response = {"message": "Config updated", "config": cfg.to_dict_safe()}
    if ignored:
        response["ignored_keys"] = ignored
    return response


def _sync_watcher_after_source_change(cfg: ConfigManager, watcher: Optional[FileWatcher]) -> None:
    if not watcher or _service_is_running(cfg):
        return
    if cfg.watcher_enabled:
        watcher.reload_sources()
    elif watcher.is_running:
        watcher.stop()


@app.post("/config/sites")
async def add_site(req: SiteRequest,
                   cfg: ConfigManager = Depends(provide_config),
                   watcher: FileWatcher = Depends(get_watcher)):
    try:
        source = cfg.add_site(req.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _sync_watcher_after_source_change(cfg, watcher)
    return {"message": "Source added", "source": source, "config": cfg.to_dict_safe()}


@app.post("/config/reset")
async def reset_config(cfg: ConfigManager = Depends(provide_config),
                       scheduler: BackupScheduler = Depends(get_scheduler),
                       watcher: FileWatcher = Depends(get_watcher)):
    """Reset all configuration to factory defaults."""
    if not cfg:
        raise HTTPException(500, "Config not initialised")
    cfg.reset_to_defaults()
    if scheduler and scheduler.is_running():
        scheduler.reschedule(cfg.schedule_time, cfg.timezone)
    if watcher and watcher.is_running:
        watcher.stop()
    return {"message": "Configuration reset to defaults", "config": cfg.to_dict_safe()}


@app.patch("/config/sites/{site_name}")
async def update_site(site_name: str, req: SiteUpdateRequest,
                      cfg: ConfigManager = Depends(provide_config),
                      watcher: FileWatcher = Depends(get_watcher)):
    try:
        source = cfg.update_site(site_name, req.model_dump(exclude_none=True))
    except ValueError as exc:
        if "not found" in str(exc):
            raise HTTPException(404, f"Source '{site_name}' not found") from exc
        raise HTTPException(400, str(exc)) from exc
    _sync_watcher_after_source_change(cfg, watcher)
    return {"message": "Source updated", "source": source}


@app.delete("/config/sites/{site_name}")
async def remove_site(site_name: str,
                      cfg: ConfigManager = Depends(provide_config),
                      watcher: FileWatcher = Depends(get_watcher)):
    removed = cfg.remove_site(site_name)
    if not removed:
        raise HTTPException(404, f"Source '{site_name}' not found")
    _sync_watcher_after_source_change(cfg, watcher)
    return {"message": "Source removed", "config": cfg.to_dict_safe()}


@app.get("/config/audit")
async def get_config_audit(limit: int = Query(default=100, ge=1, le=1000),
                           manifest: ManifestDB = Depends(get_manifest)):
    return manifest.get_config_audit(limit=limit)


@app.get("/restore/status")
async def get_restore_status():
    with _restore_state_lock:
        return dict(_restore_state)


@app.post("/restore")
@_limiter.limit("5/minute")
async def restore(request: Request, req: RestoreRequest, background_tasks: BackgroundTasks,
                  manifest: ManifestDB = Depends(get_manifest), syncer: LocalSyncer = Depends(get_syncer)):
    run = manifest.get_run(req.run_id)
    if not run:
        raise HTTPException(404, f"Run #{req.run_id} not found")
    if run.get("status") not in ("success", "partial"):
        raise_gb("GB-E040")

    if req.mode == "changed":
        files = manifest.get_files(req.run_id, library=req.library,
                                   subfolder=req.subfolder)
    else:
        files = manifest.get_snapshot_files(req.run_id, library=req.library,
                                            subfolder=req.subfolder)
    if req.paths is not None:
        wanted = set(req.paths)
        files = [f for f in files if f.get("original_path") in wanted]
    if not files:
        raise_gb("GB-E041", 404)

    # Validate destination path to prevent path traversal
    use_original = req.use_original_path
    dest_root = None
    if use_original:
        dest_label = "Original locations"
    else:
        raw_dest = req.destination or ""
        if not raw_dest.strip():
            raise_gb("GB-E042")
        if "\x00" in raw_dest:
            raise_gb("GB-E042")
        if ".." in Path(raw_dest).parts:
            raise_gb("GB-E042")
        dest_resolved = Path(raw_dest).resolve()
        # Block non-absolute or suspicious paths on Windows
        if os.name == "nt":
            drive = dest_resolved.drive
            if not drive or not drive[0].isalpha():
                raise_gb("GB-E042")
        dest_root = Path(dest_resolved)
        dest_label = raw_dest

    if req.dry_run:
        sources = syncer._config.get_enabled_sources()
        if use_original:
            preview = []
            for f in files:
                original = (f.get("original_path") or "").strip()
                preview.append({
                    "name": f["name"], "size": f.get("size", 0),
                    "path": f["backup_path"],
                    "exists": bool(original) and Path(original).exists(),
                })
        else:
            if dest_root is None:
                raise_gb("GB-E042")
            preview = [
                {"name": f["name"], "size": f.get("size", 0),
                 "path": f["backup_path"],
                 "exists": (dest_root / restore_rel_path(f, sources)).resolve().exists()}
                for f in files
            ]
        return {
            "dry_run":          True,
            "files_to_restore": len(files),
            "destination":      dest_label,
            "existing_files":   sum(1 for p in preview if p["exists"]),
            "files":            preview,
        }

    global _restore_active
    if _restore_active:
        raise HTTPException(409, "A restore operation is already in progress")
    _restore_active = True
    _start_restore_progress(files, dest_label, "local", req.run_id)

    loop = asyncio.get_running_loop()
    try:
        result = await loop.run_in_executor(
            None, lambda: syncer.restore_files(
                files, req.destination or "", overwrite=req.overwrite,
                use_original_path=req.use_original_path,
                on_progress=_restore_progress_callback(),
            )
        )
        manifest.record_drill(
            restore_run_id=req.run_id,
            notes=f"Restore of run #{req.run_id} to {dest_label}",
        )
        _finish_restore_progress(result)
        skipped = result.get("skipped", 0)
        message = (
            f"Restore complete — {result.get('restored', 0)} files "
            f"written to {dest_label}"
        )
        if skipped:
            message += (
                f", {skipped} left alone because a file of that name was already "
                f"there (turn on overwrite to replace them)"
            )
        return {
            "dry_run":       False,
            "message":       message,
            "files_count":   result.get("restored", 0),
            "files_skipped": skipped,
            "files_failed":  result.get("failed", 0),
            "destination":   dest_label,
            "errors":        result.get("errors", []),
        }
    except Exception as e:
        _finish_restore_progress(error=str(e))
        raise HTTPException(500, f"Restore failed: {e}")
    finally:
        _restore_active = False


@app.post("/verify")
@_limiter.limit("5/minute")
async def verify_backups(request: Request,
                         source_label: Optional[str] = None,
                         manifest: ManifestDB = Depends(get_manifest),
                         syncer: Optional[LocalSyncer] = Depends(get_syncer)):
    """
    Re-reads backed-up files and verifies hashes against the manifest.
    Run manually or schedule weekly to catch SSD corruption early.
    Returns results synchronously so the UI can display them.
    """
    if _run_is_active():
        raise_gb("GB-E060", 409)

    active_syncer = syncer or _syncer
    if active_syncer is None:
        raise HTTPException(400, "Backup syncer is not ready")
    if _reporter is None:
        raise HTTPException(400, "Reporter is not ready")
    result = await run_verification(active_syncer, manifest, _reporter, source_label)
    logger.info(f"Verification done — {result}")
    return {
        "verified": result["verified"],
        "failed":   result["failed"],
        "missing":  result["missing"],
        "source":   source_label or "all",
    }


@app.patch("/settings/smtp")
async def update_smtp(req: SmtpUpdateRequest,
                      cfg: ConfigManager = Depends(provide_config)):
    try:
        cfg.update_smtp(req.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"message": "SMTP settings updated"}


@app.post("/settings/smtp/test")
@_limiter.limit("3/minute")
async def test_smtp(request: Request, reporter: Reporter = Depends(get_reporter)):
    try:
        await reporter.send_test_email()
        return {"message": "Test email sent successfully"}
    except Exception as e:
        raise_gb("GB-E050", 500, f"SMTP test failed: {e}")


@app.patch("/settings/retention")
async def update_retention(req: RetentionUpdateRequest,
                           cfg: ConfigManager = Depends(provide_config)):
    try:
        cfg.update_retention(req.model_dump(exclude_none=True))
        return {"message": "Retention policy updated"}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/settings/prune")
async def run_prune(background_tasks: BackgroundTasks,
                    cfg: ConfigManager = Depends(provide_config),
                    manifest: ManifestDB = Depends(get_manifest),
                    syncer: LocalSyncer = Depends(get_syncer),
                    reporter: Reporter = Depends(get_reporter)):
    if is_backups_paused(manifest):
        raise HTTPException(
            409,
            "Prune is blocked while backups are paused after a possible ransomware attack.",
        )
    if _run_is_active():
        raise_gb("GB-E061", 409)
    background_tasks.add_task(_do_prune, cfg, syncer, reporter)
    return {"message": "Prune job started"}


async def _do_prune(cfg: ConfigManager, syncer: LocalSyncer, reporter: Reporter):
    if is_backups_paused(getattr(syncer, "_manifest", None)):
        logger.warning("Prune skipped — backups are paused after a possible ransomware attack")
        return
    loop   = asyncio.get_running_loop()
    result = await loop.run_in_executor(
        None,
        lambda: syncer.prune_old_backups(
            cfg.retention_daily_days,
            cfg.retention_weekly_days,
            cfg.retention_guard_days,
            cfg.retention_all_versions_days,
        ),
    )
    removed = result["removed"]
    skipped = result["immutable_skipped"]
    logger.info(f"Prune complete — {removed} files removed, {skipped} immutable skipped")
    reporter.alerts.add(
        "info", "Prune complete",
        f"{removed} old backup files removed from SSD."
        + (f" {skipped} recent backups protected by immutability window." if skipped else ""),
    )


@app.post("/settings/encryption/generate-key")
@_limiter.limit("5/minute")
async def generate_encryption_key(request: Request, cfg: ConfigManager = Depends(provide_config)):
    """
    Generate a new Fernet encryption key and return it to the UI.
    The key is NOT stored anywhere by the backend — the user must
    copy it into .env.local manually before restarting GhostBackup.
    """
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise HTTPException(500, "cryptography package not installed")
    return {"key": Fernet.generate_key().decode()}


@app.get("/console/status")
async def console_status_endpoint(
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
):
    return console_agent.console_status(cfg, manifest)


@app.patch("/settings/console")
async def update_console_settings(
    req: ConsoleSettingsRequest,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
):
    updates = req.model_dump(exclude_none=True)
    if "console_url" in updates:
        updates["console_url"] = updates["console_url"].strip().rstrip("/")
    if "console_agent_name" in updates:
        updates["console_agent_name"] = updates["console_agent_name"].strip()
    try:
        cfg.update(updates)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"message": "Console settings updated", "console": console_agent.console_status(cfg, manifest)}


@app.post("/console/enroll")
@_limiter.limit("10/minute")
async def enroll_console(
    request: Request,
    req: ConsoleEnrollRequest,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: LocalSyncer = Depends(get_syncer),
):
    try:
        result = await asyncio.to_thread(
            console_agent.enroll_agent,
            cfg, manifest, req.url, req.agent_name, req.code, req.allow_http,
        )
    except console_agent.ConsoleAgentError as exc:
        raise HTTPException(400, str(exc)) from exc
    clean_url = req.url.strip().rstrip("/")
    try:
        cfg.update({
            "console_url": clean_url,
            "console_agent_name": req.agent_name.strip(),
            "console_allow_http": bool(req.allow_http),
            "console_enabled": True,
        })
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        await asyncio.to_thread(console_agent.send_heartbeat, cfg, manifest, syncer)
    except Exception as exc:
        logger.debug(f"First console heartbeat failed: {exc}")
    return {
        "message": "This PC is connected to the central console.",
        "agent": result,
        "console": console_agent.console_status(cfg, manifest),
    }


@app.post("/console/sync")
@_limiter.limit("10/minute")
async def sync_console(
    request: Request,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: LocalSyncer = Depends(get_syncer),
):
    status = console_agent.console_status(cfg, manifest)
    if not status["url"]:
        raise HTTPException(400, "Set the console URL and enroll this PC first")
    if not status["connected"]:
        raise HTTPException(400, "This PC is not enrolled with the console yet")
    try:
        result = await asyncio.to_thread(
            console_agent.send_heartbeat, cfg, manifest, syncer
        )
    except console_agent.ConsoleAgentError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {
        "message": "Summary sent to the central console",
        "result": result,
        "console": console_agent.console_status(cfg, manifest),
    }


@app.get("/watcher/status")
async def watcher_status(watcher: FileWatcher = Depends(get_watcher)):
    if not watcher:
        return {"running": False, "sources": [], "error": "Watcher not initialised"}
    return watcher.status()


@app.post("/watcher/start")
async def watcher_start(cfg: ConfigManager = Depends(provide_config),
                        watcher: FileWatcher = Depends(get_watcher)):
    if _service_is_running(cfg):
        raise HTTPException(
            409,
            "The background service is running and owns the watcher. Manage it through the service.",
        )
    if not watcher:
        raise HTTPException(503, "Watcher not initialised")
    if watcher.is_running:
        return {"message": "Watcher already running", **watcher.status()}
    if not cfg.get_enabled_sources():
        raise HTTPException(
            400, "No enabled source folders — add at least one source first"
        )
    watcher.reload_sources()
    cfg.update({"watcher_enabled": True})
    return {"message": "Watcher started", **watcher.status()}


@app.post("/watcher/stop")
async def watcher_stop(cfg: ConfigManager = Depends(provide_config),
                       watcher: FileWatcher = Depends(get_watcher)):
    if _service_is_running(cfg):
        raise HTTPException(
            409,
            "The background service is running and owns the watcher. Stop the service to change it.",
        )
    if not watcher:
        raise HTTPException(503, "Watcher not initialised")
    if not watcher.is_running:
        cfg.update({"watcher_enabled": False})
        return {"message": "Watcher is not running"}
    watcher.stop()
    cfg.update({"watcher_enabled": False})
    return {"message": "Watcher stopped", **watcher.status()}


@app.get("/alerts")
async def get_alerts(include_dismissed: bool = False,
                     reporter: Reporter = Depends(get_reporter)):
    return {
        "alerts":       reporter.alerts.get_all(include_dismissed=include_dismissed),
        "unread_count": reporter.alerts.unread_count(),
    }


@app.post("/alerts/{alert_id}/dismiss")
async def dismiss_alert(alert_id: int, reporter: Reporter = Depends(get_reporter)):
    ok = reporter.alerts.dismiss(alert_id)
    if not ok:
        raise HTTPException(404, f"Alert #{alert_id} not found")
    return {"dismissed": alert_id, "unread_count": reporter.alerts.unread_count()}


@app.post("/alerts/dismiss-all")
async def dismiss_all_alerts(reporter: Reporter = Depends(get_reporter)):
    count = reporter.alerts.dismiss_all()
    return {"dismissed": count, "unread_count": 0}


def _drill_status_payload(cfg: ConfigManager, manifest: ManifestDB) -> dict:
    raw_interval = getattr(cfg, "restore_drill_interval_days", 30)
    if isinstance(raw_interval, bool) or not isinstance(raw_interval, int):
        interval = 30
    else:
        interval = max(1, min(365, raw_interval))
    raw_count = getattr(cfg, "restore_drill_files_count", 3)
    if isinstance(raw_count, bool) or not isinstance(raw_count, int):
        files_count = 3
    else:
        files_count = max(1, min(50, raw_count))
    last = manifest.get_last_drill_completion()
    if not isinstance(last, str):
        last = None
    days_since = None
    next_due = None
    if last:
        last_dt = datetime.fromisoformat(last)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        days_since = max(0, (datetime.now(timezone.utc) - last_dt).days)
        next_due = (last_dt + timedelta(days=interval)).isoformat()
    history = manifest.get_drill_history(limit=12)
    if not isinstance(history, list):
        history = []
    last_result = manifest.get_last_drill_result()
    if not isinstance(last_result, dict):
        last_result = None
    state = drill_get_state()
    return {
        "enabled": bool(getattr(cfg, "restore_drill_enabled", True)),
        "interval_days": interval,
        "files_count": files_count,
        "email_report": bool(getattr(cfg, "restore_drill_email_report", True)),
        "running": bool(state.get("running")),
        "state": state,
        "last_completed": last,
        "last_result": last_result,
        "days_since_last": days_since,
        "next_due": next_due,
        "overdue": bool(days_since is not None and days_since >= interval),
        "history": history,
    }


@app.get("/drills/status")
@app.get("/settings/drill-status")
async def drill_status(cfg: ConfigManager = Depends(provide_config),
                       manifest: ManifestDB = Depends(get_manifest)):
    return _drill_status_payload(cfg, manifest)


async def _run_drill_background(
    cfg: ConfigManager,
    manifest: ManifestDB,
    syncer: LocalSyncer,
    reporter: Optional[Reporter],
    kind: str,
    files_count: Optional[int],
) -> None:
    try:
        await run_drill_job(
            cfg, manifest, syncer, reporter, kind=kind, files_count=files_count
        )
    except Exception:
        pass


@app.post("/drills/run")
@_limiter.limit("5/minute")
async def run_drill_now(
    request: Request,
    background_tasks: BackgroundTasks,
    req: Optional[DrillRunRequest] = None,
    cfg: ConfigManager = Depends(provide_config),
    manifest: ManifestDB = Depends(get_manifest),
    syncer: Optional[LocalSyncer] = Depends(get_syncer),
    reporter: Optional[Reporter] = Depends(get_reporter),
):
    if syncer is None:
        raise HTTPException(400, "Backup syncer is not ready")
    if _run_is_active():
        raise HTTPException(409, "A backup run is active. Try the drill again after it ends.")
    if _restore_active:
        raise HTTPException(409, "A restore operation is already in progress")
    if is_backups_paused(manifest):
        raise HTTPException(
            409,
            "Backups are paused after a possible ransomware attack. Check your files, "
            "then click Resume backups in Settings.",
        )
    files_count = req.files_count if req is not None else None
    if files_count is not None and not (1 <= files_count <= 50):
        raise HTTPException(400, "files_count must be between 1 and 50")
    if not claim_drill("manual"):
        raise HTTPException(409, "A restore drill is already running")
    background_tasks.add_task(
        _run_drill_background, cfg, manifest, syncer, reporter, "manual", files_count
    )
    return {"message": "Restore drill started", "running": True}


@app.get("/drills/report")
async def drill_report(cfg: ConfigManager = Depends(provide_config),
                       manifest: ManifestDB = Depends(get_manifest)):
    """Restore drill report as a print-ready HTML page, saved to PDF by the app."""
    history = manifest.get_drill_history(limit=30)
    if not isinstance(history, list):
        history = []
    last = manifest.get_last_drill_completion()
    meta = {
        "version": app.version,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "schedule": f"Daily at {cfg.schedule_time} ({cfg.timezone})",
        "ssd_path": cfg.ssd_path or "Not set",
        "interval_days": getattr(cfg, "restore_drill_interval_days", 30),
        "files_count": getattr(cfg, "restore_drill_files_count", 3),
        "last_completed": last if isinstance(last, str) else None,
    }
    return Response(
        content=build_drill_report_html(history, meta), media_type="text/html"
    )


if __name__ == "__main__":
    uvicorn.run(
        "api:app",
        host="127.0.0.1",
        port=int(os.getenv("GHOSTBACKUP_API_PORT", "8765")),
        log_level="info",
        reload=False,
    )
