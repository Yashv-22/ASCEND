$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "qa_common.ps1")
$Paths = Get-QAPaths
Assert-QARoot -Paths $Paths
if (-not (Test-Path -LiteralPath $Paths.Database -PathType Leaf) -or -not (Test-Path -LiteralPath (Join-Path $Paths.DataDirectory "secret_key") -PathType Leaf)) {
    throw "The persistent isolated QA database or secret is missing. Run start_qa_instance.ps1 first."
}

$Names = @("ASCEND_DB_PATH", "ASCEND_DATA_DIR", "ASCEND_DEBUG", "ASCEND_SECRET_KEY", "ASCEND_QA_ROOT", "ASCEND_QA_ACTIVE_DB", "ASCEND_QA_ACTIVE_DATA_DIR")
$Previous = @{}
foreach ($Name in $Names) { $Previous[$Name] = [Environment]::GetEnvironmentVariable($Name, "Process") }
try {
    $env:ASCEND_DB_PATH = $Paths.Database
    $env:ASCEND_DATA_DIR = $Paths.DataDirectory
    $env:ASCEND_DEBUG = "false"
    $env:ASCEND_SECRET_KEY = (Get-Content -LiteralPath (Join-Path $Paths.DataDirectory "secret_key") -Raw).Trim()
    $env:ASCEND_QA_ROOT = $Paths.QaRoot
    $env:ASCEND_QA_ACTIVE_DB = $Paths.OwnerDatabase
    $env:ASCEND_QA_ACTIVE_DATA_DIR = $Paths.OwnerData
    $Python = Join-Path $Paths.Repository ".venv\Scripts\python.exe"
    $Helper = Join-Path $Paths.Repository "scripts\qa_support.py"
    & $Python $Helper inspect 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Read-only QA inspection failed with exit code $LASTEXITCODE." }
} finally {
    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name, $Previous[$Name], "Process") }
}
