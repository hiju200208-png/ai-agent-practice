param([int]$DbPort=55432)
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot -Parent
$env:PYTHONUTF8='1'
py -3.12 --version
if($LASTEXITCODE){throw 'Python 3.12 is required'}
git --version
$docker=Get-Command docker -ErrorAction SilentlyContinue
if($docker){docker compose version}else{'Docker / Compose: unavailable'}
$pg=Get-Command pg_ctl -ErrorAction SilentlyContinue
if($pg){& $pg.Source --version}else{'pg_ctl: provide -PgBin to setup.ps1'}
foreach($port in $DbPort,8000,8501){
 $listeners=@(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
 "port ${port}: $($listeners.Count) listeners"
}
$python=Join-Path $root '.venv/Scripts/python.exe'
if(Test-Path $python){& $python -m pip check; if($LASTEXITCODE){throw 'Broken dependencies'}}else{'.venv: setup required'}
'Default mode: OFFLINE; actual PDF/model approvals: not supplied by this script'
