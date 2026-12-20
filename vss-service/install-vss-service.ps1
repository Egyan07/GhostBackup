# Installs or updates the GhostBackupVSS Windows service.
# Must run as administrator. Called by the NSIS installer and install.bat.
param(
    [string]$ExePath = (Join-Path $PSScriptRoot 'ghostbackup-vss.exe')
)

$ErrorActionPreference = 'Stop'
$ServiceName = 'GhostBackupVSS'
$InstallDir = Join-Path $env:ProgramFiles 'GhostBackupVSS'
$DataDir = Join-Path $env:ProgramData 'GhostBackup'
$TokenFile = Join-Path $DataDir 'vss.token'
$StateFile = Join-Path $DataDir 'vss_state.json'

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Admin)) {
    if (-not (Test-Path $ExePath)) {
        throw "Service executable not found: $ExePath"
    }
    $fullExe = (Resolve-Path $ExePath).Path
    $arguments = @(
        '-NoProfile',
        '-ExecutionPolicy', 'Bypass',
        '-File', ('"' + $PSCommandPath + '"'),
        '-ExePath', ('"' + $fullExe + '"')
    )
    $process = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments -Wait -PassThru
    exit $process.ExitCode
}

if (-not (Test-Path $ExePath)) {
    throw "Service executable not found: $ExePath"
}

New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

if (-not (Test-Path $TokenFile)) {
    $bytes = New-Object byte[] 48
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes)
    $rng.Dispose()
    $token = [Convert]::ToBase64String($bytes)
    [IO.File]::WriteAllText($TokenFile, $token, (New-Object Text.UTF8Encoding($false)))
}
if (-not (Test-Path $StateFile)) {
    [IO.File]::WriteAllText($StateFile, '[]', (New-Object Text.UTF8Encoding($false)))
}

# SYSTEM and Administrators get full control. Local users only get read access
# so the desktop app can authenticate without an administrator prompt.
$acl = @(
    '*S-1-5-18:(F)',
    '*S-1-5-32-544:(F)',
    '*S-1-5-32-545:(R)'
)
& icacls.exe $TokenFile /inheritance:r /grant:r @acl | Out-Null
& icacls.exe $StateFile /inheritance:r /grant:r '*S-1-5-18:(F)', '*S-1-5-32-544:(F)', '*S-1-5-32-545:(R)' | Out-Null

$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing) {
    if ($existing.Status -ne 'Stopped') {
        Stop-Service -Name $ServiceName -Force
    }
    & sc.exe delete $ServiceName | Out-Null
    Start-Sleep -Milliseconds 500
}

$targetExe = Join-Path $InstallDir 'ghostbackup-vss.exe'
Copy-Item -Path $ExePath -Destination $targetExe -Force

$binPath = '"' + $targetExe + '" service'
New-Service -Name $ServiceName `
    -BinaryPathName $binPath `
    -DisplayName 'GhostBackup VSS Snapshot Service' `
    -Description 'Creates read-only volume snapshots of open files for GhostBackup.' `
    -StartupType Automatic `
    -ErrorAction Stop | Out-Null

& sc.exe failure $ServiceName reset= 86400 actions= restart/5000/restart/10000/restart/30000 | Out-Null
Start-Service -Name $ServiceName -ErrorAction Stop
(Get-Service -Name $ServiceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(15))

Write-Host "GhostBackupVSS service installed and started."
