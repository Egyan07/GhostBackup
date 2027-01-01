"""restore_drill.py — automatic restore drills.

Restores a random sample of backed-up files to a temporary folder, checks the
hashes through LocalSyncer.restore_files, removes the temporary folder, and
records the result in the manifest.
"""

import asyncio
import logging
import random
import shutil
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("restore_drill")

MAX_FILES = 50
DEFAULT_FILES = 3

_state_lock = threading.Lock()
_state: dict[str, Any] = {
    "running": False,
    "kind": None,
    "phase": "idle",
    "started_at": None,
    "last_error": None,
    "last_result": None,
}


def get_state() -> dict:
    with _state_lock:
        return dict(_state)


def claim_drill(kind: str) -> bool:
    """Reserve the drill slot. Returns False when a drill already runs."""
    with _state_lock:
        if _state["running"]:
            return False
        _state.update({
            "running": True,
            "kind": kind,
            "phase": "starting",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "last_error": None,
        })
        return True


def release_drill(result: Optional[dict] = None, error: Optional[str] = None) -> None:
    with _state_lock:
        _state.update({
            "running": False,
            "phase": "done" if result is not None else "idle",
            "last_error": error,
        })
        if result is not None:
            _state["last_result"] = result


def _files_count(cfg: Any, files_count: Optional[int]) -> int:
    value = files_count
    if value is None:
        value = getattr(cfg, "restore_drill_files_count", DEFAULT_FILES)
    if isinstance(value, bool) or not isinstance(value, int):
        value = DEFAULT_FILES
    return max(1, min(MAX_FILES, value))


def run_restore_drill(
    cfg: Any,
    manifest: Any,
    syncer: Any,
    *,
    kind: str = "manual",
    files_count: Optional[int] = None,
) -> dict:
    """Restore a sample of backed-up files, verify hashes, and record the result."""
    started = time.monotonic()
    now = datetime.now(timezone.utc).isoformat()
    count = _files_count(cfg, files_count)

    with _state_lock:
        _state["phase"] = "selecting"
    run = manifest.get_latest_successful_run()
    run_id = None
    if isinstance(run, dict) and run.get("id") is not None:
        try:
            run_id = int(run["id"])
        except (TypeError, ValueError):
            run_id = None
    rows = manifest.get_snapshot_files(run_id) if run_id is not None else []
    candidates = [
        f for f in (rows or [])
        if isinstance(f, dict) and f.get("backup_path")
    ]
    if not candidates:
        raise RuntimeError("No backed-up files are available for a restore drill")
    if len(candidates) <= count:
        chosen = candidates
    else:
        chosen = random.sample(candidates, count)

    with _state_lock:
        _state["phase"] = "restoring"
    temp_dir = Path(tempfile.mkdtemp(prefix="ghostbackup-drill-"))
    errors: list[dict] = []
    restored = failed = skipped = 0
    sample = [
        {
            "library": str(f.get("source_label") or ""),
            "name": str(f.get("name") or ""),
            "size": int(f.get("size") or 0),
        }
        for f in chosen
    ]
    try:
        result = syncer.restore_files(chosen, str(temp_dir), overwrite=True)
        if not isinstance(result, dict):
            raise RuntimeError("Restore returned no result")
        restored = int(result.get("restored", 0) or 0)
        failed = int(result.get("failed", 0) or 0)
        skipped = int(result.get("skipped", 0) or 0)
        errors = list(result.get("errors") or [])
    except Exception as exc:
        failed = len(chosen)
        errors.append({"file": "", "error": str(exc)})
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    duration = max(0, int(time.monotonic() - started))
    status = (
        "success"
        if failed == 0 and skipped == 0 and restored == len(chosen)
        else "failed"
    )
    details = {
        "run_id": run_id,
        "files_restored": restored,
        "errors": errors[:20],
        "sample": sample,
        "temp_dir_removed": not temp_dir.exists(),
    }
    trigger = "Automatic" if kind == "auto" else "Manual"
    notes = (
        f"{trigger} restore drill: {restored} of {len(chosen)} files verified, "
        f"{failed} failed, {skipped} skipped."
    )
    drill_id = manifest.record_drill_result(
        kind=kind,
        status=status,
        files_checked=len(chosen),
        files_failed=failed,
        files_skipped=skipped,
        duration_seconds=duration,
        details=details,
        restore_run_id=run_id,
        notes=notes,
    )
    output = {
        "id": drill_id,
        "kind": kind,
        "status": status,
        "checked_at": now,
        "run_id": run_id,
        "files_planned": len(chosen),
        "files_checked": len(chosen),
        "files_restored": restored,
        "files_failed": failed,
        "files_skipped": skipped,
        "duration_seconds": duration,
        "errors": errors[:20],
        "sample": sample,
        "notes": notes,
    }
    logger.info(notes)
    return output


async def run_drill_job(
    cfg: Any,
    manifest: Any,
    syncer: Any,
    reporter: Any = None,
    *,
    kind: str = "manual",
    files_count: Optional[int] = None,
) -> dict:
    """Run one drill in a worker thread, then add alert and email evidence."""
    loop = asyncio.get_running_loop()
    try:
        result = await loop.run_in_executor(
            None,
            lambda: run_restore_drill(
                cfg, manifest, syncer, kind=kind, files_count=files_count
            ),
        )
    except Exception as exc:
        release_drill(error=str(exc))
        if reporter is not None:
            try:
                await reporter.alert_and_notify(
                    level="error",
                    title="Restore drill failed to start",
                    body=str(exc),
                    send_email=True,
                )
            except Exception as notify_err:
                logger.error(f"Restore drill failure alert failed: {notify_err}")
        raise
    release_drill(result=result)
    if reporter is not None:
        try:
            await reporter.send_drill_report(result, cfg)
        except Exception as exc:
            logger.error(f"Restore drill report failed: {exc}")
    return result
