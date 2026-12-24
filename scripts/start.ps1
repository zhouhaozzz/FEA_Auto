$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $root
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { $python = Join-Path $root '..\.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $python)) { throw 'Install the local Python environment first. See README.md.' }
$env:PYTHONUTF8 = '1'
& $python -m studio gui
exit $LASTEXITCODE
