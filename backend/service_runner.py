"""Headless background service runner for scheduled and watcher backups."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import psutil

from cli import default_config_path, default_db_path, load_env_for_config
from config import ConfigManager
from manifest import ManifestDB
from reporter import Reporter
from scheduler import BackupScheduler
from service_state import (
    clear_service_state,
    service_status,
    write_service_state,
)
from syncer import LocalSyncer
from watcher import FileWatcher

logger = logging.getLogger("service")


def machine_data_dir() -> Path:
    raw = os.getenv("PROGRAMDATA") or r"C:\ProgramData"
    return Path(raw) / "GhostBackup"


class ServiceRunner:
    """Run scheduler and watcher without the Electron window."""

    def __init__(
        self,
        *,
        config_path: Optional[Path] = None,
        db_path: Optional[Path] = None,
        env_file: Optional[Path] = None,
        state_path: Optional[Path] = None,
        log_file: Optional[Path] = None,
        mode: str = "daemon",
        machine: bool = False,
    ):
        self.machine = machine
        if config_path is not None:
            self.config_path = Path(config_path)
        elif machine:
            self.config_path = machine_data_dir() / "config" / "config.yaml"
        else:
            self.config_path = default_config_path()
        if db_path is not None:
            self.db_path = Path(db_path)
        elif machine:
            self.db_path = machine_data_dir() / "ghostbackup.db"
        else:
            self.db_path = default_db_path()
        self.env_file = Path(env_file) if env_file else None
        self.state_path = Path(state_path) if state_path else None
        self.log_file = Path(log_file) if log_file else (
            machine_data_dir() / "logs" / "service.log" if machine else None
        )
        self.mode = mode
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._stop_requested = False
        self._scheduler: Optional[BackupScheduler] = None
        self._watcher: Optional[FileWatcher] = None
        self._manifest: Optional[ManifestDB] = None

    def request_stop(self) -> None:
        self._stop_requested = True
        loop = self._loop
        event = self._stop_event
        if loop is not None and event is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def _configure_logging(self) -> None:
        handlers: list[logging.Handler] = []
        if self.log_file is not None:
            try:
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                handlers.append(logging.FileHandler(self.log_file, encoding="utf-8"))
            except OSError:
                handlers = []
        if not handlers:
            handlers.append(logging.StreamHandler(sys.stderr))
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            handlers=handlers,
        )

    def _install_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        loop = asyncio.get_running_loop()
        for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
            if sig is None:
                continue
            try:
                loop.add_signal_handler(sig, self.request_stop)
            except (NotImplementedError, RuntimeError):
                try:
                    signal.signal(sig, lambda *_args: self.request_stop())
                except (ValueError, OSError):
                    pass

    async def _run_async(self) -> int:
        self._configure_logging()
        env_file = self.env_file or (
            Path(os.environ["GHOSTBACKUP_ENV_FILE"])
            if os.getenv("GHOSTBACKUP_ENV_FILE")
            else None
        )
        load_env_for_config(self.config_path, env_file)

        loop = asyncio.get_running_loop()
        self._loop = loop
        self._stop_event = asyncio.Event()
        if self._stop_requested:
            self._stop_event.set()
        self._install_signal_handlers()

        cfg = ConfigManager(config_path=self.config_path)
        manifest = ManifestDB(db_path=self.db_path)
        cfg.set_manifest(manifest)
        reporter = Reporter(cfg, manifest=manifest)
        syncer = LocalSyncer(cfg, manifest)
        self._manifest = manifest

        import api as api_module

        api_module._config = cfg
        api_module._manifest = manifest
        api_module._reporter = reporter
        api_module._syncer = syncer
        api_module._active_run = None
        api_module._run_in_progress = False

        scheduler = BackupScheduler(cfg, api_module.run_backup_job, reporter=reporter)
        scheduler.set_manifest(manifest)
        scheduler.set_syncer(syncer)
        watcher = FileWatcher(cfg, api_module.run_backup_job, loop)
        self._scheduler = scheduler
        self._watcher = watcher
        api_module._scheduler = scheduler
        api_module._watcher = watcher

        state_file = write_service_state(
            self.config_path,
            self.state_path,
            mode=self.mode,
            log_file=self.log_file,
        )
        logger.info("Background service starting (mode=%s, state=%s)", self.mode, state_file)
        try:
            recovered = manifest.recover_interrupted_runs()
            if recovered:
                logger.warning("Marked %d interrupted run(s) as interrupted", len(recovered))
            scheduler.start()
            if cfg.get_enabled_sources() and cfg.watcher_enabled:
                try:
                    watcher.start()
                except Exception as exc:
                    logger.warning("FileWatcher failed to start: %s", exc)
            logger.info(
                "Background service ready — daily run at %s (%s), watcher=%s",
                cfg.schedule_time,
                cfg.timezone,
                watcher.is_running,
            )
            await self._stop_event.wait()
        finally:
            logger.info("Background service stopping")
            try:
                if watcher.is_running:
                    watcher.stop()
            except Exception as exc:
                logger.warning("Watcher stop failed: %s", exc)
            try:
                if scheduler.is_running():
                    scheduler.stop()
            except Exception as exc:
                logger.warning("Scheduler stop failed: %s", exc)
            clear_service_state(self.config_path, self.state_path, pid=os.getpid())
            try:
                manifest.close()
            except Exception:
                pass
            self._scheduler = None
            self._watcher = None
            self._manifest = None
            self._loop = None
            self._stop_event = None
            logger.info("Background service stopped")
        return 0

    def run(self) -> int:
        return asyncio.run(self._run_async())


def _resolve_config_for_cli(
    config_arg: Optional[str], machine: bool
) -> Path:
    if config_arg:
        return Path(config_arg)
    if machine:
        return machine_data_dir() / "config" / "config.yaml"
    return default_config_path()


def _status(args: argparse.Namespace) -> int:
    config_path = _resolve_config_for_cli(args.config, args.machine)
    result = service_status(config_path, args.state_file)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("running") else 1


def _stop(args: argparse.Namespace) -> int:
    config_path = _resolve_config_for_cli(args.config, args.machine)
    status = service_status(config_path, args.state_file)
    if not status.get("running"):
        print(json.dumps({**status, "stopped": False, "error": "Service is not running"}, indent=2))
        return 1
    pid = status.get("pid")
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        print(json.dumps({**status, "stopped": False, "error": "Invalid service PID"}, indent=2))
        return 1
    try:
        proc = psutil.Process(pid)
        if "service_runner" not in " ".join(proc.cmdline()):
            print(json.dumps({
                **status,
                "stopped": False,
                "error": "Recorded PID does not look like GhostBackup service",
            }, indent=2))
            return 1
        proc.terminate()
        psutil.wait_procs([proc], timeout=10)
    except (psutil.Error, OSError) as exc:
        print(json.dumps({**status, "stopped": False, "error": str(exc)}, indent=2))
        return 1
    deadline = time.time() + 10
    while time.time() < deadline:
        current = service_status(config_path, args.state_file)
        if not current.get("running"):
            print(json.dumps({**current, "stopped": True}, indent=2))
            return 0
        time.sleep(0.2)
    print(json.dumps({
        **service_status(config_path, args.state_file),
        "stopped": False,
        "error": "Service did not stop in time",
    }, indent=2))
    return 1


def _run(args: argparse.Namespace) -> int:
    runner = ServiceRunner(
        config_path=Path(args.config) if args.config else None,
        db_path=Path(args.db) if args.db else None,
        env_file=Path(args.env_file) if args.env_file else None,
        state_path=Path(args.state_file) if args.state_file else None,
        log_file=Path(args.log_file) if args.log_file else None,
        mode="machine" if args.machine else "daemon",
        machine=args.machine,
    )
    return runner.run()


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="Path to config.yaml")
    common.add_argument("--db", help="Path to the manifest SQLite database")
    common.add_argument("--env-file", help="Path to .env.local")
    common.add_argument("--state-file", help="Path to the service state JSON file")
    common.add_argument("--log-file", help="Write service logs to this file")
    common.add_argument(
        "--machine",
        action="store_true",
        help="Use machine-wide paths under %%PROGRAMDATA%%\\GhostBackup",
    )
    parser = argparse.ArgumentParser(
        prog="ghostbackup-service",
        description="Run GhostBackup scheduler and watcher without the desktop app.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", parents=[common], help="Run in the foreground")
    sub.add_parser("status", parents=[common], help="Show service state")
    sub.add_parser("stop", parents=[common], help="Ask the service to stop")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "run":
        return _run(args)
    if args.command == "status":
        return _status(args)
    if args.command == "stop":
        return _stop(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
