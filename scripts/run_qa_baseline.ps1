$ErrorActionPreference = "Continue"
. (Join-Path $PSScriptRoot "qa_common.ps1")
$ErrorActionPreference = "Stop"

$Paths = Get-QAPaths
Assert-QARoot -Paths $Paths -Create
Protect-QARoot -Paths $Paths
$RunId = [DateTime]::Now.ToString("yyyyMMdd-HHmmss") + "-" + [Guid]::NewGuid().ToString("N").Substring(0, 8)
$ArtifactDirectory = Join-Path $Paths.ArtifactDirectory ("baseline-" + $RunId)
$TestDataDirectory = Join-Path $Paths.QaRoot ("baseline-data\" + $RunId)
New-Item -ItemType Directory -Path $ArtifactDirectory, $TestDataDirectory, (Join-Path $TestDataDirectory "appdata") -Force | Out-Null
Assert-QANoReparsePoint -Path $ArtifactDirectory
Assert-QANoReparsePoint -Path $TestDataDirectory

$Python = Join-Path $Paths.Repository ".venv\Scripts\python.exe"
$Results = [System.Collections.Generic.List[object]]::new()
$PreviousLocation = Get-Location
$Names = @("ASCEND_DB_PATH", "ASCEND_DATA_DIR", "ASCEND_DEBUG", "ASCEND_SECRET_KEY")
$Previous = @{}
foreach ($Name in $Names) { $Previous[$Name] = [Environment]::GetEnvironmentVariable($Name, "Process") }

function Invoke-LoggedCommand([string]$Name, [string]$Executable, [string[]]$Arguments, [string]$WorkingDirectory, [string]$LogFile) {
    $display = ($Arguments | ForEach-Object { if ($_ -match "\s") { '"' + $_ + '"' } else { $_ } }) -join " "
    "COMMAND: `"$Executable`" $display" | Set-Content -LiteralPath $LogFile -Encoding UTF8
    "STARTED_UTC: $([DateTime]::UtcNow.ToString('o'))" | Add-Content -LiteralPath $LogFile -Encoding UTF8
    Push-Location -LiteralPath $WorkingDirectory
    $savedErrorActionPreference = $ErrorActionPreference
    try {
        # Django and pip write normal progress to stderr. PowerShell turns
        # that stream into ErrorRecords, so relax handling only while invoking
        # the child; keep the surrounding path/isolation guards fail-closed.
        $ErrorActionPreference = "Continue"
        & $Executable @Arguments 2>&1 | ForEach-Object {
            $line = ($_ | Out-String).TrimEnd("`r", "`n")
            Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
            Write-Host $line
        }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $savedErrorActionPreference
        Pop-Location
    }
    "EXIT_CODE: $code" | Add-Content -LiteralPath $LogFile -Encoding UTF8
    "FINISHED_UTC: $([DateTime]::UtcNow.ToString('o'))" | Add-Content -LiteralPath $LogFile -Encoding UTF8
    $Results.Add([pscustomobject]@{ name = $Name; command = "`"$Executable`" $display"; exit_code = $code; log = $LogFile })
    return $code
}

try {
    Set-Location -LiteralPath $Paths.Repository
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "Existing ASCEND virtual environment is missing: $Python" }
    $env:ASCEND_DB_PATH = Join-Path $TestDataDirectory "baseline.sqlite3"
    $env:ASCEND_DATA_DIR = Join-Path $TestDataDirectory "appdata"
    $env:ASCEND_DEBUG = "false"
    # Force an isolated secret instead of inheriting the owner's environment key.
    $env:ASCEND_SECRET_KEY = ""

    $check = Invoke-LoggedCommand "django_system_check" $Python @("manage.py", "check") $Paths.Repository (Join-Path $ArtifactDirectory "django-check.log")
    $drift = Invoke-LoggedCommand "migration_drift" $Python @("manage.py", "makemigrations", "--check", "--dry-run") $Paths.Repository (Join-Path $ArtifactDirectory "migration-drift.log")
    $pip = Invoke-LoggedCommand "pip_check" $Python @("-m", "pip", "check") $Paths.Repository (Join-Path $ArtifactDirectory "pip-check.log")
    $regression = Invoke-LoggedCommand "full_regression_suite" $Python @("manage.py", "test", "--verbosity", "2") $Paths.Repository (Join-Path $ArtifactDirectory "regression-suite.log")
    $browser = Invoke-LoggedCommand "playwright_browser_suite" $Python @("manage.py", "test", "workspace.test_browser_workflows", "--verbosity", "2") $Paths.Repository (Join-Path $ArtifactDirectory "browser-suite.log")

    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name, $Previous[$Name], "Process") }
    $runtimeExecutable = Get-Command powershell.exe -ErrorAction SilentlyContinue
    if (-not $runtimeExecutable) { $runtimeExecutable = Get-Command pwsh.exe -ErrorAction SilentlyContinue }
    $runtimeScript = Join-Path $Paths.Repository "scripts\validate_local_runtime.ps1"
    if ($runtimeExecutable -and (Test-Path -LiteralPath $runtimeScript -PathType Leaf)) {
        $runtimeArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $runtimeScript, "-Port", "18082")
        $runtime = Invoke-LoggedCommand "debug_false_runtime_validator" $runtimeExecutable.Source $runtimeArgs $Paths.Repository (Join-Path $ArtifactDirectory "runtime-validator.log")
    } else {
        $runtime = 127
        $Results.Add([pscustomobject]@{ name = "debug_false_runtime_validator"; command = "powershell.exe -File scripts\validate_local_runtime.ps1 -Port 18082"; exit_code = $runtime; log = $null; limitation = "PowerShell or validator script unavailable." })
    }

    $summary = [ordered]@{
        run_id = $RunId
        created_at_utc = [DateTime]::UtcNow.ToString("o")
        repository = $Paths.Repository
        isolated_test_data_directory = $TestDataDirectory
        artifacts = $ArtifactDirectory
        active_owner_database_modified = $false
        results = @($Results)
        all_passed = (@($Results | Where-Object { $_.exit_code -ne 0 }).Count -eq 0)
    }
    $summary | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $ArtifactDirectory "summary.json") -Encoding UTF8
    Write-Host "QA baseline artifacts: $ArtifactDirectory"
    Write-Host "Regression=$regression Browser=$browser Check=$check MigrationDrift=$drift PipCheck=$pip RuntimeValidator=$runtime"
    if (-not $summary.all_passed) { exit 1 }
} catch {
    $errorText = "$($_.Exception.GetType().Name): $($_.Exception.Message)"
    $failurePath = Join-Path $ArtifactDirectory "failure.txt"
    Set-Content -LiteralPath $failurePath -Value ("FAILED: $errorText`r`nARTIFACTS: $ArtifactDirectory") -Encoding UTF8
    Write-Error "$errorText`nQA artifacts: $ArtifactDirectory"
    exit 1
} finally {
    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name, $Previous[$Name], "Process") }
    Set-Location -LiteralPath $PreviousLocation.Path
}
