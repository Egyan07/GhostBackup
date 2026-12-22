# Installs or updates the GhostBackupVSS Windows service.
# Must run as administrator. Called by the NSIS installer and install.bat.
#
# The service token is readable only by SYSTEM, Administrators, and members of
# the local group "GhostBackup Users". The installing user is added by default.
param(
    [string]$ExePath = (Join-Path $PSScriptRoot 'ghostbackup-vss.exe'),
    [string[]]$AllowedUser = @()
)

$ErrorActionPreference = 'Stop'
$ServiceName = 'GhostBackupVSS'
$GroupName = 'GhostBackup Users'
$InstallDir = Join-Path $env:ProgramFiles 'GhostBackupVSS'
$DataDir = Join-Path $env:ProgramData 'GhostBackup'
$SnapshotsDir = Join-Path $DataDir 'snapshots'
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
    foreach ($user in $AllowedUser) {
        if ($user) {
            $arguments += @('-AllowedUser', ('"' + $user + '"'))
        }
    }
    $process = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments -Wait -PassThru
    exit $process.ExitCode
}

if (-not (Test-Path $ExePath)) {
    throw "Service executable not found: $ExePath"
}

New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
New-Item -ItemType Directory -Force -Path $SnapshotsDir | Out-Null
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

if (-not (Get-LocalGroup -Name $GroupName -ErrorAction SilentlyContinue)) {
    New-LocalGroup -Name $GroupName -Description 'Users allowed to request GhostBackup VSS snapshots.' | Out-Null
}

if (-not $AllowedUser -or $AllowedUser.Count -eq 0) {
    $AllowedUser = @([Security.Principal.WindowsIdentity]::GetCurrent().Name)
}
foreach ($user in $AllowedUser) {
    if (-not $user) { continue }
    try {
        Add-LocalGroupMember -Group $GroupName -Member $user -ErrorAction Stop
    } catch {
        if ($_.Exception.Message -notmatch 'already a member|already exists') {
            Write-Warning "Could not add $user to $GroupName`: $($_.Exception.Message)"
        }
    }
}

$groupSid = (New-Object System.Security.Principal.NTAccount($GroupName)).Translate(
    [System.Security.Principal.SecurityIdentifier]
).Value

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

# Lock the data folder to SYSTEM and Administrators. Give allowed desktop users
# read access only to the token and the snapshot folder. State stays private.
& icacls.exe $DataDir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)(F)' '*S-1-5-32-544:(OI)(CI)(F)' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not secure $DataDir" }
& icacls.exe $SnapshotsDir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)(F)' '*S-1-5-32-544:(OI)(CI)(F)' "*$groupSid`:(OI)(CI)(RX)" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not secure $SnapshotsDir" }
& icacls.exe $TokenFile /inheritance:r /grant:r '*S-1-5-18:(F)' '*S-1-5-32-544:(F)' "*$groupSid`:(R)" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not secure $TokenFile" }
& icacls.exe $StateFile /inheritance:r /grant:r '*S-1-5-18:(F)' '*S-1-5-32-544:(F)' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not secure $StateFile" }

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
Write-Host "Allowed VSS users: $($AllowedUser -join ', ')"
Write-Host "To allow another Windows user, run: Add-LocalGroupMember -Group '$GroupName' -Member 'DOMAIN\User'"
