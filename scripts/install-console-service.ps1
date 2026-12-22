<#
.SYNOPSIS
Installs or removes the GhostBackup Central Console as a Windows service.

.DESCRIPTION
Run from an elevated PowerShell window. The console uses backend/config/console.yaml.
The service account must be able to read that file and the configured TLS files.
The service registers for automatic restart on failure.

.PARAMETER PythonPath
Path to python.exe. Defaults to the project virtual environment.

.PARAMETER Uninstall
Stop and remove the service.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\install-console-service.ps1
#>
param(
    [string]$PythonPath = "",
    [switch]$Uninstall,
    [switch]$StartService = $true,
    [string]$ServiceName = "GhostBackupConsole"
)

$ErrorActionPreference = "Stop"

function Assert-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Run this script from an elevated PowerShell window."
    }
}

$installDir = Split-Path -Parent $PSScriptRoot
if (-not $PythonPath) {
    $venvPython = Join-Path $installDir ".venv\Scripts\python.exe"
    if (Test-Path $venvPython) {
        $PythonPath = $venvPython
    } else {
        $PythonPath = "python"
    }
}
$backendDir = Join-Path $installDir "backend"
$serviceScript = Join-Path $backendDir "console_service.py"
$configPath = Join-Path $backendDir "config\console.yaml"
$examplePath = Join-Path $backendDir "config\console.yaml.example"

Assert-Administrator

if (-not (Test-Path $serviceScript)) {
    throw "Console service script not found at $serviceScript"
}

if ($Uninstall) {
    sc.exe stop $ServiceName | Out-Null
    Start-Sleep -Seconds 2
    Push-Location $backendDir
    try {
        & $PythonPath $serviceScript remove
    } finally {
        Pop-Location
    }
    Write-Host "GhostBackup Central Console service removed."
    exit 0
}

if (-not (Test-Path $configPath)) {
    Copy-Item $examplePath $configPath
    throw "Created $configPath. Set database_url, secret_key, and setup_token, then run this script again."
}

$configText = Get-Content -Raw -Path $configPath
if ($configText -match 'database_url:\s*""(?:\s|$)') {
    throw "Set database_url in $configPath (PostgreSQL is required in production)."
}
if ($configText -match 'secret_key:\s*""(?:\s|$)') {
    throw "Set secret_key in $configPath so the Windows service can read it."
}
if ($configText -match 'host:\s*"?0\.0\.0\.0"?(?:\s|$)') {
    Write-Warning "host is 0.0.0.0. Confirm the firewall and TLS settings before exposing this port."
}
if ($configText -match 'setup_token:\s*""(?:\s|$)') {
    Write-Warning "setup_token is blank. The console will generate one in the startup log and backend\config\console.setup.token."
}

& $PythonPath -m pip show pywin32 *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing pywin32..."
    & $PythonPath -m pip install "pywin32>=306"
    if ($LASTEXITCODE -ne 0) {
        throw "Could not install pywin32."
    }
}

Push-Location $backendDir
try {
    & $PythonPath $serviceScript --startup auto install
    if ($LASTEXITCODE -ne 0) {
        throw "Service registration failed."
    }
} finally {
    Pop-Location
}

# Restart on failure: 1 minute, then 2 minutes, then 5 minutes.
sc.exe failure $ServiceName reset= 86400 actions= restart/60000/restart/120000/restart/300000 | Out-Null

if ($StartService) {
    Start-Service -Name $ServiceName
    $svc = Get-Service -Name $ServiceName
    Write-Host "GhostBackup Central Console service is $($svc.Status)."
    Write-Host "Logs: $backendDir\logs\console.log"
}
