param(
    [string]$PythonPath = ""
)

$ErrorActionPreference = "Stop"
$arguments = @{
    Uninstall = $true
}
if ($PythonPath) {
    $arguments.PythonPath = $PythonPath
}
& (Join-Path $PSScriptRoot "install-console-service.ps1") @arguments
