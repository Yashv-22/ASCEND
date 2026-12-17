$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "qa_common.ps1")

$Paths = Get-QAPaths
Assert-QARoot -Paths $Paths
Assert-QANoReparsePoint -Path $Paths.Manifest
if (-not (Test-Path -LiteralPath $Paths.Manifest -PathType Leaf)) {
    Write-Host "No QA runtime manifest exists. No process was stopped."
    exit 0
}

$verified = Get-VerifiedQAProcess -Paths $Paths
if (-not $verified) {
    Write-Host "The recorded QA server is not running. No process was stopped."
    $manifest = Get-Content -LiteralPath $Paths.Manifest -Raw | ConvertFrom-Json
    if ($manifest.status -eq "running") {
        $manifest.status = "stopped_unexpectedly"
        $manifest | Add-Member -NotePropertyName "stopped_at_utc" -NotePropertyValue ([DateTime]::UtcNow.ToString("o")) -Force
        $manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $Paths.Manifest -Encoding UTF8
    }
    exit 0
}

$processId = [int]$verified.ProcessId
Write-Host "Stopping the verified ASCEND QA process tree rooted at PID $processId (port 18081)."
& (Join-Path $env:SystemRoot "System32\taskkill.exe") /PID $processId /T /F
if ($LASTEXITCODE -ne 0) { throw "Windows could not stop the verified QA process tree (taskkill exit $LASTEXITCODE)." }

$manifest = Get-Content -LiteralPath $Paths.Manifest -Raw | ConvertFrom-Json
$manifest.status = "stopped"
$manifest | Add-Member -NotePropertyName "stopped_at_utc" -NotePropertyValue ([DateTime]::UtcNow.ToString("o")) -Force
$manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $Paths.Manifest -Encoding UTF8
Write-Host "QA server stopped. The isolated database, credentials, screenshots and logs were preserved at $($Paths.QaRoot)."
