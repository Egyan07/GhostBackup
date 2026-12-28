"""Windows service wrapper for the GhostBackup background service.

Install with administrator rights after installing pywin32. The service uses
machine-wide paths under %PROGRAMDATA%\\GhostBackup.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

try:
    import servicemanager
    import win32service
    import win32serviceutil

    HAVE_PYWIN32 = True
except ImportError:
    HAVE_PYWIN32 = False

from service_runner import ServiceRunner, machine_data_dir


if HAVE_PYWIN32:

    class GhostBackupWindowsService(win32serviceutil.ServiceFramework):
        _svc_name_ = "GhostBackupService"
        _svc_display_name_ = "GhostBackup Background Service"
        _svc_description_ = "Runs GhostBackup scheduled and real-time backups in the background."

        def __init__(self, args: Any) -> None:
            super().__init__(args)
            self._runner: ServiceRunner | None = None

        def SvcStop(self) -> None:
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            if self._runner is not None:
                self._runner.request_stop()

        def SvcDoRun(self) -> None:
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                win32service.SERVICE_RUNNING,
                (self._svc_name_, "Starting GhostBackup background service"),
            )
            log_file = machine_data_dir() / "logs" / "service.log"
            self._runner = ServiceRunner(
                mode="windows-service",
                machine=True,
                log_file=log_file,
            )
            try:
                self._runner.run()
            except Exception:
                logging.exception("GhostBackup background service stopped with an error")
                raise

else:
    GhostBackupWindowsService = None  # type: ignore[assignment,misc]


def main() -> int:
    if not HAVE_PYWIN32:
        print("pywin32 is required to install or run the Windows service.")
        print("Run: python -m pip install pywin32")
        return 1
    if len(sys.argv) == 1:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(GhostBackupWindowsService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        win32serviceutil.HandleCommandLine(GhostBackupWindowsService)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
