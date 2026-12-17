param(
    [switch]$ConfirmResetQA
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "qa_common.ps1")

if (-not $ConfirmResetQA) {
    throw "Reset is destructive to the synthetic QA workspace only. Re-run with -ConfirmResetQA after verifying the printed QA path."
}

$Paths = Get-QAPaths
Assert-QARoot -Paths $Paths
if ((Get-VerifiedQAProcess -Paths $Paths)) {
    throw "The verified QA server is still running. Run scripts\stop_qa_instance.ps1 first; reset will not stop or modify a running server."
}
Assert-QAPortFree -Port 18081

$expectedTargets = @(
    [System.IO.Path]::GetFullPath((Join-Path $Paths.QaRoot "database")),
    [System.IO.Path]::GetFullPath((Join-Path $Paths.QaRoot "appdata")),
    $Paths.Credentials,
    $Paths.Manifest,
    [System.IO.Path]::GetFullPath((Join-Path $Paths.QaRoot "fixture-state.json"))
)
foreach ($target in $expectedTargets) {
    $qaPrefix = $Paths.QaRoot.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    if (-not $target.StartsWith($qaPrefix, [System.StringComparison]::OrdinalIgnoreCase) -or $target.Equals($Paths.QaRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Reset target escaped the fixed QA root; refusing deletion: $target"
    }
    Assert-QANoReparsePoint -Path $target
    if (Test-Path -LiteralPath $target) {
        $item = Get-Item -LiteralPath $target -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { throw "Reset target is a reparse point; refusing deletion: $target" }
        if ($item.PSIsContainer) {
            $nestedReparse = Get-ChildItem -LiteralPath $target -Force -Recurse -ErrorAction Stop | Where-Object { ($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0 } | Select-Object -First 1
            if ($nestedReparse) { throw "Reset directory contains a reparse point; refusing recursive deletion: $($nestedReparse.FullName)" }
        }
    }
}

Write-Host "Resetting only the isolated QA database/account/data: $($Paths.QaRoot)"
Write-Host "Preserving QA artifacts and server logs under $($Paths.ArtifactDirectory) and $($Paths.LogDirectory)."
foreach ($target in $expectedTargets) {
    if (Test-Path -LiteralPath $target) {
        Remove-Item -LiteralPath $target -Recurse -Force
        Write-Host "Removed isolated QA target: $target"
    }
}
Write-Host "QA reset complete. The owner database, port 8000 runtime and repository files were not targeted. Start a fresh instance with scripts\start_qa_instance.ps1."
