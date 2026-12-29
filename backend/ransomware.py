"""ransomware.py — Ransomware guard, pause state, and offline drive copy.

The rules live in the Rust storage engine for speed and consistency. This module
feeds it the previous clean file list and the changed files from the current
scan, keeps canary records and pause state in the manifest, and copies the
encrypted backup store to a removable drive.
"""

import logging
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from chunk_store import storage_available
from config import CANARY_FILENAME, ConfigManager
from network_target import NetworkTargetError, local_target_path
from snapshots import read_manifest_snapshot, write_manifest_snapshot
from utils import fmt_bytes

logger = logging.getLogger("ransomware")

try:
    import ghostbackup_storage as _engine  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - extension is built by install scripts
    _engine = None

PAUSE_KEY = "ransomware_pause"
GUARD_SKIP_KEY = "guard_skip_sources"
OFFLINE_MARKER = ".ghostbackup-offline"


def _cfg_bool(cfg: Any, name: str, default: bool) -> bool:
    value = getattr(cfg, name, default)
    return value if isinstance(value, bool) else default


def _cfg_int(cfg: Any, name: str, default: int) -> int:
    value = getattr(cfg, name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _cfg_str(cfg: Any, name: str) -> str:
    value = getattr(cfg, name, "")
    return value.strip() if isinstance(value, str) else ""


def _guard_enabled(cfg: Any) -> bool:
    return _cfg_bool(cfg, "ransomware_guard_enabled", True)


# ── Pause state ───────────────────────────────────────────────────────────────

def get_pause_state(manifest: Any) -> Optional[dict]:
    getter = getattr(manifest, "get_security_state", None)
    if not callable(getter):
        return None
    try:
        state = getter(PAUSE_KEY)
    except Exception:
        return None
    if isinstance(state, dict) and state.get("paused") is True:
        return state
    return None


def is_backups_paused(manifest: Any) -> bool:
    return get_pause_state(manifest) is not None


def activate_pause(
    manifest: Any,
    reasons: list[str],
    *,
    source_label: str = "",
    details: Optional[dict] = None,
    run_id: Optional[int] = None,
) -> dict:
    clean = [str(reason).strip() for reason in reasons if str(reason).strip()]
    if not clean:
        clean = ["Suspicious file changes detected"]
    state = {
        "paused": True,
        "reason": "; ".join(clean),
        "reasons": clean,
        "source_label": source_label,
        "run_id": run_id,
        "detected_at": datetime.now(timezone.utc).isoformat(),
        "details": details or {},
    }
    setter = getattr(manifest, "set_security_state", None)
    if callable(setter):
        setter(PAUSE_KEY, state)
    return state


def _guard_skip_sources(manifest: Any) -> list[str]:
    getter = getattr(manifest, "get_security_state", None)
    if not callable(getter):
        return []
    try:
        state = getter(GUARD_SKIP_KEY)
    except Exception:
        return []
    if not isinstance(state, dict):
        return []
    sources = state.get("sources")
    if not isinstance(sources, list):
        return []
    return [str(label) for label in sources if str(label).strip()]


def guard_is_skipped(manifest: Any, source_label: str) -> bool:
    return source_label in _guard_skip_sources(manifest)


def clear_guard_skip(manifest: Any, source_label: str) -> None:
    """Remove one source from the skip list after it completes a backup."""
    sources = _guard_skip_sources(manifest)
    if source_label not in sources:
        return
    remaining = [label for label in sources if label != source_label]
    setter = getattr(manifest, "set_security_state", None)
    deleter = getattr(manifest, "delete_security_state", None)
    if remaining and callable(setter):
        setter(GUARD_SKIP_KEY, {"sources": remaining})
    elif callable(deleter):
        deleter(GUARD_SKIP_KEY)


def resume_backups(cfg: Any, manifest: Any) -> None:
    """Clear the pause, skip the next guard pass, and recreate canaries."""
    deleter = getattr(manifest, "delete_security_state", None)
    if callable(deleter):
        deleter(PAUSE_KEY)
    skip_labels: list[str] = []
    try:
        for source in cfg.get_enabled_sources():
            if not isinstance(source, dict):
                continue
            label = source.get("label") or source.get("name")
            if label:
                skip_labels.append(str(label))
    except Exception:
        skip_labels = []
    setter = getattr(manifest, "set_security_state", None)
    if skip_labels and callable(setter):
        setter(GUARD_SKIP_KEY, {"sources": sorted(set(skip_labels))})
    elif callable(deleter):
        deleter(GUARD_SKIP_KEY)
    refresh_canaries(cfg, manifest)


def _pause_alert_body(state: dict) -> str:
    reasons = state.get("reasons") or [state.get("reason") or "Suspicious file changes found"]
    lines = [f"- {reason}" for reason in reasons]
    return (
        "GhostBackup stopped the backup and paused all backups and cloud sync.\n\n"
        + "\n".join(lines)
        + "\n\nCheck the files in the affected folder for encryption or deletion. "
        "If the change is safe, open Settings and click Resume backups."
    )


# ── Canary files ──────────────────────────────────────────────────────────────

def _canary_content(label: str) -> str:
    return f"GhostBackup canary file. Do not edit or delete. Source: {label}\n"


def refresh_canaries(cfg: Any, manifest: Any) -> None:
    if _engine is None:
        return
    try:
        sources = cfg.get_enabled_sources()
    except Exception:
        return
    for source in sources:
        if not isinstance(source, dict):
            continue
        label = source.get("label") or source.get("name", "")
        src_value = source.get("path", "")
        if not label or not src_value:
            continue
        src = Path(str(src_value))
        if not src.is_dir():
            continue
        try:
            canary = src / CANARY_FILENAME
            digest = _engine.canary_create(str(canary), _canary_content(label))
            manifest.save_canary(label, str(canary), str(digest))
        except Exception as exc:
            logger.warning(f"Could not refresh canary for {label}: {exc}")


def check_source_canaries(cfg: Any, manifest: Any, source: dict) -> Optional[dict]:
    if not _cfg_bool(cfg, "canary_files_enabled", True):
        return None
    if _engine is None:
        return None
    label = source.get("label") or source.get("name", "")
    src_value = source.get("path", "")
    if not label or not src_value:
        return None
    src = Path(str(src_value))
    if not src.is_dir():
        return None
    canary_path = src / CANARY_FILENAME
    content = _canary_content(label)
    try:
        record = manifest.get_canary(label)
    except Exception:
        record = None
    if not isinstance(record, dict):
        record = None
    if record is not None and Path(str(record.get("path", ""))) != canary_path:
        # The source folder moved; make a fresh canary at the new path.
        record = None
    if record is None:
        try:
            digest = _engine.canary_create(str(canary_path), content)
            manifest.save_canary(label, str(canary_path), str(digest))
        except Exception as exc:
            logger.warning(f"Could not create canary file for {label}: {exc}")
        return None
    try:
        status = str(
            _engine.canary_check(str(canary_path), str(record.get("expected_hash", "")))
        )
    except Exception as exc:
        logger.warning(f"Could not check canary file for {label}: {exc}")
        return None
    if status == "ok":
        return None
    return {
        "source_label": label,
        "canary_status": status,
        "reasons": [f"Canary file is {status} in source '{label}' ({canary_path})"],
    }


# ── Change-pattern guard ──────────────────────────────────────────────────────

def evaluate_source_guard(
    cfg: Any,
    manifest: Any,
    source: dict,
    changed_files: list[dict],
) -> Optional[dict]:
    if not _guard_enabled(cfg) or _engine is None:
        return None
    label = source.get("label") or source.get("name", "")
    if label and guard_is_skipped(manifest, label):
        return None
    check_mass = _cfg_bool(cfg, "mass_change_guard_enabled", True)
    check_ext = _cfg_bool(cfg, "ransom_extensions_enabled", True)
    if not check_mass and not check_ext:
        return None
    try:
        previous = manifest.get_guard_baseline_paths(label)
    except Exception:
        previous = []
    if not isinstance(previous, list):
        previous = []
    changed_paths: list[str] = []
    for item in changed_files or []:
        if not isinstance(item, dict):
            continue
        path = item.get("original_path") or item.get("path") or ""
        if path:
            changed_paths.append(str(path))
    percent = _cfg_int(cfg, "mass_change_percent", 30)
    min_files = _cfg_int(cfg, "mass_change_min_files", 25)
    try:
        result = _engine.evaluate_guard(
            [str(p) for p in previous if p],
            changed_paths,
            float(percent),
            int(min_files),
            check_mass,
            check_ext,
        )
    except Exception as exc:
        logger.warning(f"Ransomware guard check failed for {label}: {exc}")
        return None
    if not isinstance(result, dict) or not result.get("suspicious"):
        return None
    result = dict(result)
    result["source_label"] = label
    return result


# ── Offline removable drive copy ──────────────────────────────────────────────

def offline_status(cfg: Any) -> dict:
    path = _cfg_str(cfg, "offline_path")
    connected = False
    if path:
        try:
            target = Path(path)
            anchor = target.anchor
            connected = Path(anchor).exists() if anchor else target.exists()
        except OSError:
            connected = False
    engine_ok = storage_available()
    reason = ""
    if not engine_ok:
        reason = "Storage engine is not available"
    elif not path:
        reason = "Offline copy folder is not set"
    elif not connected:
        reason = "Offline drive is not connected"
    return {
        "enabled": _cfg_bool(cfg, "offline_enabled", False),
        "path": path,
        "auto_eject": _cfg_bool(cfg, "offline_auto_eject", True),
        "connected": connected,
        "engine_available": engine_ok,
        "reason": reason,
        "marker": OFFLINE_MARKER,
    }


def _reject_overlap(cfg: Any, ssd_root: Path, target: Path) -> None:
    def _resolved(path: Path) -> Path:
        try:
            return path.resolve()
        except OSError:
            return Path(os.path.abspath(str(path)))

    target_abs = _resolved(target)
    bases: list[Path] = [_resolved(ssd_root)]
    try:
        for source in cfg.get_enabled_sources():
            if isinstance(source, dict) and source.get("path"):
                bases.append(_resolved(Path(str(source["path"]))))
    except Exception:
        pass
    for base in bases:
        if (
            target_abs == base
            or base in target_abs.parents
            or target_abs in base.parents
        ):
            raise RuntimeError(
                "Offline copy folder must not be the backup store or a source folder"
            )


def copy_to_offline(cfg: Any, manifest: Any, eject: Optional[bool] = None) -> dict:
    if _engine is None or not storage_available():
        raise RuntimeError("Storage engine is not available")
    ssd_value = _cfg_str(cfg, "ssd_path")
    if not ssd_value:
        raise RuntimeError("Backup SSD path is not configured")
    try:
        ssd_root = Path(local_target_path(ssd_value))
    except NetworkTargetError as exc:
        raise RuntimeError(str(exc)) from exc
    if not ssd_root.is_dir():
        raise RuntimeError(f"Backup store folder not found: {ssd_value}")

    target_value = _cfg_str(cfg, "offline_path")
    if not target_value:
        raise RuntimeError("Offline copy path is not set")
    target = Path(target_value)
    anchor = target.anchor
    if anchor and not Path(anchor).exists():
        raise RuntimeError(f"Offline drive is not connected: {target_value}")
    _reject_overlap(cfg, ssd_root, target)

    try:
        sync = _engine.sync_tree(str(ssd_root), str(target))
    except OSError as exc:
        raise RuntimeError(str(exc)) from exc
    if not isinstance(sync, dict):
        sync = dict(sync or {})

    manifest_path = target / ".ghostbackup" / "ghostbackup.db"
    manifest_encrypted = write_manifest_snapshot(manifest, cfg, manifest_path)
    _verify_offline_manifest(cfg, manifest_path, manifest_encrypted)

    should_eject = (
        _cfg_bool(cfg, "offline_auto_eject", True) if eject is None else bool(eject)
    )
    ejected = False
    eject_error: Optional[str] = None
    if should_eject:
        try:
            _engine.eject_drive(str(target))
            ejected = True
        except Exception as exc:
            eject_error = str(exc)
            logger.warning(f"Offline copy done but drive eject failed: {exc}")

    bytes_copied = int(sync.get("bytes_copied", 0) or 0)
    verified = int(sync.get("verified", 0) or 0)
    return {
        "copied": int(sync.get("copied", 0) or 0),
        "deleted": int(sync.get("deleted", 0) or 0),
        "skipped": int(sync.get("skipped", 0) or 0),
        "verified": verified,
        "bytes_copied": bytes_copied,
        "bytes_human": fmt_bytes(bytes_copied),
        "files": int(sync.get("files", 0) or 0),
        "target": str(target),
        "manifest_saved": True,
        "manifest_encrypted": bool(manifest_encrypted),
        "ejected": ejected,
        "eject_error": eject_error,
        "copied_at": datetime.now(timezone.utc).isoformat(),
    }


def _verify_offline_manifest(cfg: Any, manifest_path: Path, encrypted: bool) -> None:
    """Read the copied manifest back and check its SQLite structure."""
    with tempfile.TemporaryDirectory(prefix="ghostbackup_offline_verify_") as tmpdir:
        check_path = Path(tmpdir) / "ghostbackup.db"
        try:
            read_manifest_snapshot(manifest_path, cfg, check_path)
        except Exception as exc:
            raise RuntimeError(
                f"Offline manifest verification failed: {exc}"
            ) from exc
        if encrypted and not manifest_path.exists():
            raise RuntimeError("Offline manifest verification failed: file is missing")
        try:
            conn = sqlite3.connect(str(check_path))
            try:
                result = conn.execute("PRAGMA quick_check").fetchone()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise RuntimeError(
                f"Offline manifest verification failed: {exc}"
            ) from exc
        if not result or result[0] != "ok":
            raise RuntimeError("Offline manifest verification failed: database is damaged")


def _baseline_summary(manifest: Any) -> dict:
    getter = getattr(manifest, "get_source_baseline_stats", None)
    sources: list[dict] = []
    if callable(getter):
        try:
            raw = getter()
        except Exception:
            raw = []
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    sources.append({
                        "source_label": str(item.get("source_label", "")),
                        "files": int(item.get("files", 0) or 0),
                        "updated_at": item.get("updated_at"),
                    })
    updated = [item["updated_at"] for item in sources if item.get("updated_at")]
    return {
        "sources": sources,
        "total_files": sum(item["files"] for item in sources),
        "updated_at": max(updated) if updated else None,
    }


def security_status(cfg: Any, manifest: Any) -> dict:
    pause = get_pause_state(manifest)
    return {
        "paused": pause is not None,
        "pause": pause,
        "engine_available": storage_available(),
        "canary_filename": CANARY_FILENAME,
        "baseline": _baseline_summary(manifest),
        "guard": {
            "enabled": _guard_enabled(cfg),
            "mass_change_guard": _cfg_bool(cfg, "mass_change_guard_enabled", True),
            "ransom_extensions": _cfg_bool(cfg, "ransom_extensions_enabled", True),
            "canary_files": _cfg_bool(cfg, "canary_files_enabled", True),
            "mass_change_percent": _cfg_int(cfg, "mass_change_percent", 30),
            "mass_change_min_files": _cfg_int(cfg, "mass_change_min_files", 25),
        },
        "offline": offline_status(cfg),
    }


def pause_alert_body(state: dict) -> str:
    return _pause_alert_body(state)
