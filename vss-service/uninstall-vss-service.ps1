# Removes the GhostBackupVSS Windows service.
$ErrorActionPreference = 'Stop'
$ServiceName = 'GhostBackupVSS'
$InstallDir = Join-Path $env:ProgramFiles 'GhostBackupVSS'

$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing) {
    if ($existing.Status -ne 'Stopped') {
        Stop-Service -Name $ServiceName -Force
    }
    & sc.exe delete $ServiceName | Out-Null
    Start-Sleep -Milliseconds 500
}

if (Test-Path $InstallDir) {
    Remove-Item -Path $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
}

$DataDir = Join-Path $env:ProgramData 'GhostBackup'
foreach ($file in @('vss.token', 'vss_state.json')) {
    $path = Join-Path $DataDir $file
    if (Test-Path $path) { Remove-Item -Path $path -Force -ErrorAction SilentlyContinue }
}
$snapshots = Join-Path $DataDir 'snapshots'
if (Test-Path $snapshots) {
    Remove-Item -Path $snapshots -Recurse -Force -ErrorAction SilentlyContinue
}

$GroupName = 'GhostBackup Users'
if (Get-LocalGroup -Name $GroupName -ErrorAction SilentlyContinue) {
    Remove-LocalGroup -Name $GroupName -ErrorAction SilentlyContinue
}

Write-Host "GhostBackupVSS service removed."
