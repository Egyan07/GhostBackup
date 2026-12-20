; GhostBackup NSIS hooks — install and remove the VSS snapshot service.

!macro customInstall
  DetailPrint "Installing GhostBackup VSS snapshot service..."
  nsExec::ExecToLog 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\resources\vss\install-vss-service.ps1" -ExePath "$INSTDIR\resources\vss\ghostbackup-vss.exe"'
!macroend

!macro customUnInstall
  DetailPrint "Removing GhostBackup VSS snapshot service..."
  nsExec::ExecToLog 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\resources\vss\uninstall-vss-service.ps1"'
!macroend
