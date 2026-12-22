"""console_service.py — Windows service wrapper for the central console."""

import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

import uvicorn

try:
    import servicemanager
    import win32service
    import win32serviceutil

    HAVE_PYWIN32 = True
except ImportError:
    HAVE_PYWIN32 = False


def _service_config() -> dict:
    return {
        "host": os.getenv("GHOSTBACKUP_CONSOLE_HOST", "").strip(),
        "port": int(os.getenv("GHOSTBACKUP_CONSOLE_PORT", "8780") or 8780),
    }


if HAVE_PYWIN32:

    class ConsoleWindowsService(win32serviceutil.ServiceFramework):
        _svc_name_ = "GhostBackupConsole"
        _svc_display_name_ = "GhostBackup Central Console"
        _svc_description_ = "Central status console and alert hub for GhostBackup agents."

        def __init__(self, args: Any) -> None:
            super().__init__(args)
            self._server: Optional[uvicorn.Server] = None
            self._stop_event = None

        def SvcStop(self) -> None:
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            if self._server is not None:
                self._server.should_exit = True

        def SvcDoRun(self) -> None:
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                win32service.SERVICE_RUNNING,
                (self._svc_name_, "Starting GhostBackup Central Console"),
            )
            os.chdir(Path(__file__).parent)
            log_dir = Path(__file__).parent / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                handlers=[logging.FileHandler(log_dir / "console.log", encoding="utf-8")],
            )
            from console_api import load_console_config

            cfg = load_console_config()
            config = uvicorn.Config(
                "console_api:app",
                host=cfg["host"],
                port=cfg["port"],
                log_level="info",
                log_config=None,
                ssl_certfile=cfg["tls_cert"] or None,
                ssl_keyfile=cfg["tls_key"] or None,
            )
            self._server = uvicorn.Server(config)
            try:
                self._server.run()
            except Exception:
                logging.exception("Console service stopped with an error")
                raise

else:
    ConsoleWindowsService = None  # type: ignore[assignment,misc]


def main() -> int:
    if not HAVE_PYWIN32:
        print("pywin32 is required to install or run the Windows service.")
        print("Run: python -m pip install pywin32")
        return 1
    if len(sys.argv) == 1:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(ConsoleWindowsService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        win32serviceutil.HandleCommandLine(ConsoleWindowsService)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
