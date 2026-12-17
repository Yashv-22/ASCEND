param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$Python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    Write-Error "ASCEND's virtual environment is missing. Follow the README first-run steps, then run this script again."
    exit 1
}

# This app is intended for the owner's local machine. Do not expose the
# single-user workspace on a LAN or the public Internet.
$env:ASCEND_DEBUG = "false"

& $Python manage.py check
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python manage.py findstatic css/app.css js/app.js --verbosity 0
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python manage.py runserver "127.0.0.1:$Port"
exit $LASTEXITCODE
