# Exit codes decide failure; see setup.ps1 for the Windows PowerShell 5.1 stderr behaviour.
$ErrorActionPreference='Continue'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
 & ./.venv/Scripts/python.exe scripts/bootstrap.py stop
 if($LASTEXITCODE){throw 'lab DB stop failed'}
} finally {Pop-Location}
