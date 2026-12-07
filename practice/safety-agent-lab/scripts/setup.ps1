param([ValidateSet('Local','Docker')][string]$Backend='Local',[string]$PgBin='C:/Program Files/PostgreSQL/18/bin',[ValidateRange(1024,65535)][int]$DbPort=55432)
# Native tools write progress to stderr. Windows PowerShell 5.1 turns redirected stderr into
# terminating errors under 'Stop', so failures are detected from exit codes instead.
$ErrorActionPreference='Continue'
$env:PYTHONUTF8='1'
# The port is recorded in .lab/db.json on first setup; a second checkout can use e.g. -DbPort 55433.
$env:LAB_DB_PORT="$DbPort"
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
 if(!(Test-Path .venv/Scripts/python.exe)){py -3.12 -m venv .venv; if($LASTEXITCODE){throw 'venv creation failed'}}
 $python='.venv/Scripts/python.exe'
 & $python -m pip install --disable-pip-version-check -r requirements-lock.txt
 if($LASTEXITCODE){throw 'dependency installation failed'}
 & $python scripts/bootstrap.py $Backend $PgBin
 if($LASTEXITCODE){throw 'database setup failed'}
 & $python scripts/generate_fixture.py
 if($LASTEXITCODE){throw 'fixture creation failed'}
} finally {Pop-Location}
