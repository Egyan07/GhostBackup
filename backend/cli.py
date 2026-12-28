"""Headless command line backup, verify, restore and status for GhostBackup."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Union

from chunk_store import storage_available
from config import ConfigManager
from manifest import ManifestDB
from syncer import LocalSyncer
from utils import fmt_bytes


def default_config_path() -> Path:
    env_path = os.getenv("GHOSTBACKUP_CONFIG")
    if env_path:
        return Path(env_path)
    cwd_path = Path("config/config.yaml")
    if cwd_path.is_file():
        return cwd_path
    return Path(__file__).resolve().parent / "config" / "config.yaml"


def default_db_path() -> Path:
    env_path = os.getenv("GHOSTBACKUP_DB_PATH")
    if env_path:
        return Path(env_path)
    return Path(__file__).resolve().parent / "ghostbackup.db"


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE lines into os.environ without overriding existing values."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_env_for_config(
    config_path: Path, env_file: Optional[Union[str, Path]] = None
) -> None:
    if env_file:
        load_env_file(Path(env_file))
        return
    resolved = config_path.expanduser().resolve()
    candidates = [
        resolved.parent / ".env.local",
        resolved.parent.parent / ".env.local",
        resolved.parent.parent.parent / ".env.local",
    ]
    for candidate in candidates:
        if candidate.is_file():
            load_env_file(candidate)
            return


def _open(args: argparse.Namespace) -> tuple[ConfigManager, ManifestDB, LocalSyncer]:
    config_path = Path(args.config) if args.config else default_config_path()
    db_path = Path(args.db) if args.db else default_db_path()
    load_env_for_config(config_path, args.env_file)
    cfg = ConfigManager(config_path=config_path)
    manifest = ManifestDB(db_path=db_path)
    cfg.set_manifest(manifest)
    syncer = LocalSyncer(cfg, manifest)
    return cfg, manifest, syncer


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _cmd_backup(args: argparse.Namespace) -> int:
    cfg, manifest, syncer = _open(args)
    try:
        ssd = syncer.check_ssd()
        if ssd.get("status") != "ok":
            _print_json({"status": "error", "error": ssd.get("error", "Target unavailable"), "target": ssd})
            return 1
        sources = cfg.get_enabled_sources()
        if args.source:
            wanted = set(args.source)
            sources = [
                s for s in sources
                if (s.get("label") or s.get("name")) in wanted
            ]
        if not sources:
            _print_json({"status": "error", "error": "No enabled source folders configured"})
            return 1

        started_at = datetime.now(timezone.utc).isoformat()
        run_id = manifest.create_run(full_backup=args.full)
        if run_id is None:
            _print_json({"status": "error", "error": "Could not create backup run"})
            return 1
        manifest.log(run_id, "INFO", "CLI backup started")

        files_transferred = 0
        files_skipped = 0
        files_failed = 0
        bytes_transferred = 0
        errors: list[dict[str, Any]] = []
        libraries: dict[str, dict[str, Any]] = {}

        for source in sources:
            label = source.get("label") or source.get("name", "?")
            source_path = Path(source["path"])
            present_paths: list[str] = []
            scan_errors: list[dict[str, Any]] = []
            if not source_path.exists():
                files_failed += 1
                errors.append({
                    "library": label,
                    "error": f"Source folder not found: {source_path}",
                })
                libraries[label] = {
                    "status": "failed",
                    "files_transferred": 0,
                    "files_skipped": 0,
                    "files_failed": 1,
                    "bytes": 0,
                }
                continue

            try:
                changed, skipped = syncer.scan_source(
                    source,
                    force_full=args.full,
                    present_paths=present_paths,
                    scan_errors=scan_errors,
                )
            except Exception as exc:
                files_failed += 1
                errors.append({"library": label, "error": str(exc)})
                libraries[label] = {
                    "status": "failed",
                    "files_transferred": 0,
                    "files_skipped": 0,
                    "files_failed": 1,
                    "bytes": 0,
                }
                continue

            copied = 0
            failed = 0
            copied_bytes = 0
            for file_meta in changed:
                try:
                    backup_path = syncer.copy_file(file_meta, run_id)
                    manifest.record_file(
                        run_id,
                        file_meta,
                        backup_path,
                        key_fingerprint=syncer.key_fingerprint,
                    )
                    copied += 1
                    copied_bytes += int(file_meta.get("size", 0))
                except Exception as exc:
                    failed += 1
                    errors.append({
                        "library": label,
                        "file": file_meta.get("name", ""),
                        "error": str(exc),
                    })
                    manifest.log(run_id, "ERROR", f"[{label}] {file_meta.get('name', '')}: {exc}")

            for entry in scan_errors:
                failed += 1
                errors.append({
                    "library": label,
                    "file": entry.get("file", ""),
                    "error": entry.get("error", "Scan failed"),
                })

            manifest.flush()
            files_transferred += copied
            files_skipped += skipped
            files_failed += failed
            bytes_transferred += copied_bytes
            lib_status = "failed" if failed and not copied else "partial" if failed else "success"
            libraries[label] = {
                "status": lib_status,
                "files_transferred": copied,
                "files_skipped": skipped,
                "files_failed": failed,
                "bytes": copied_bytes,
            }
            if lib_status in ("success", "partial"):
                manifest.set_source_baseline(label, present_paths)

        if not errors:
            status = "success"
        elif files_transferred:
            status = "partial"
        else:
            status = "failed"
        finished_at = datetime.now(timezone.utc).isoformat()
        manifest.finalize_run(run_id, {
            "started_at": started_at,
            "finished_at": finished_at,
            "status": status,
            "files_transferred": files_transferred,
            "files_skipped": files_skipped,
            "files_failed": files_failed,
            "bytes_transferred": bytes_transferred,
            "libraries": libraries,
            "errors": errors,
        })
        manifest.log(run_id, "INFO", f"CLI backup finished — {status}")
        _print_json({
            "run_id": run_id,
            "status": status,
            "files_transferred": files_transferred,
            "files_skipped": files_skipped,
            "files_failed": files_failed,
            "bytes_transferred": bytes_transferred,
            "bytes_transferred_human": fmt_bytes(bytes_transferred),
            "errors": errors,
        })
        return 0 if status == "success" else 1
    finally:
        manifest.close()


def _cmd_verify(args: argparse.Namespace) -> int:
    _cfg, manifest, syncer = _open(args)
    try:
        result = syncer.verify_backups(args.source)
        manifest.record_verify(
            int(result.get("verified", 0)),
            int(result.get("failed", 0)),
            int(result.get("missing", 0)),
            args.source or "all",
        )
        _print_json({
            "status": "ok" if not result.get("failed") and not result.get("missing") else "failed",
            "verified": result.get("verified", 0),
            "failed": result.get("failed", 0),
            "missing": result.get("missing", 0),
            "errors": result.get("errors", []),
        })
        return 0 if not result.get("failed") and not result.get("missing") else 1
    finally:
        manifest.close()


def _cmd_restore(args: argparse.Namespace) -> int:
    _cfg, manifest, syncer = _open(args)
    try:
        run = manifest.get_run(args.run_id)
        if not run:
            _print_json({"status": "error", "error": f"Run #{args.run_id} not found"})
            return 1
        if run.get("status") not in ("success", "partial"):
            _print_json({"status": "error", "error": f"Run #{args.run_id} cannot be restored"})
            return 1
        if args.mode == "changed":
            files = manifest.get_files(args.run_id, library=args.library)
        else:
            files = manifest.get_snapshot_files(args.run_id, library=args.library)
        if not files:
            _print_json({"status": "error", "error": "No files found for this run"})
            return 1
        if args.dry_run:
            _print_json({
                "dry_run": True,
                "run_id": args.run_id,
                "library": args.library,
                "files_to_restore": len(files),
                "destination": args.destination,
            })
            return 0
        result = syncer.restore_files(
            files,
            args.destination,
            overwrite=args.overwrite,
        )
        restored = int(result.get("restored", 0))
        failed = int(result.get("failed", 0))
        skipped = int(result.get("skipped", 0))
        _print_json({
            "dry_run": False,
            "run_id": args.run_id,
            "library": args.library,
            "destination": args.destination,
            "files_restored": restored,
            "files_failed": failed,
            "files_skipped": skipped,
            "errors": result.get("errors", []),
        })
        return 0 if failed == 0 else 1
    finally:
        manifest.close()


def _cmd_status(args: argparse.Namespace) -> int:
    _cfg, manifest, syncer = _open(args)
    try:
        ssd = syncer.check_ssd()
        last_run = manifest.get_latest_successful_run()
        _print_json({
            "platform": sys.platform,
            "namespace": os.name,
            "status": "ok" if ssd.get("status") == "ok" else "error",
            "target": ssd,
            "encryption_active": syncer.encryption_active,
            "storage_engine": storage_available(),
            "last_successful_run": {
                "run_id": last_run.get("id"),
                "finished_at": last_run.get("finished_at"),
                "status": last_run.get("status"),
                "files_transferred": last_run.get("files_transferred"),
            } if last_run else None,
        })
        return 0 if ssd.get("status") == "ok" else 1
    finally:
        manifest.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostbackup-cli",
        description="Headless GhostBackup commands (backup, verify, restore, status).",
    )
    parser.add_argument("--config", help="Path to config.yaml")
    parser.add_argument("--db", help="Path to the manifest SQLite database")
    parser.add_argument("--env-file", help="Path to .env.local with encryption and cloud secrets")
    parser.add_argument("--verbose", action="store_true", help="Log more detail to stderr")
    sub = parser.add_subparsers(dest="command", required=True)

    backup = sub.add_parser("backup", help="Run one backup now")
    backup.add_argument("--full", action="store_true", help="Ignore cached file hashes")
    backup.add_argument("--source", action="append", help="Only back up this source label (repeatable)")
    backup.set_defaults(func=_cmd_backup)

    verify = sub.add_parser("verify", help="Verify the latest backed-up copies")
    verify.add_argument("--source", help="Only verify this source label")
    verify.set_defaults(func=_cmd_verify)

    restore = sub.add_parser("restore", help="Restore files from a run")
    restore.add_argument("--run-id", type=int, required=True)
    restore.add_argument("--library", required=True, help="Source label to restore")
    restore.add_argument("--destination", required=True, help="Restore destination folder")
    restore.add_argument("--overwrite", action="store_true", help="Replace existing files")
    restore.add_argument("--mode", choices=("snapshot", "changed"), default="snapshot")
    restore.add_argument("--dry-run", action="store_true", help="Show file count without writing")
    restore.set_defaults(func=_cmd_restore)

    status = sub.add_parser("status", help="Show target, encryption and last run status")
    status.set_defaults(func=_cmd_status)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    try:
        return int(args.func(args))
    except Exception as exc:
        _print_json({"status": "error", "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
