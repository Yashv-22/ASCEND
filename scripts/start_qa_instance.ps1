$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "qa_common.ps1")

$Paths = Get-QAPaths
$Python = Join-Path $Paths.Repository ".venv\Scripts\python.exe"
$Startup = Join-Path $Paths.Repository "start_ascend.ps1"
$Support = Join-Path $Paths.Repository "scripts\qa_support.py"
$Port = 18081
$BaseUrl = "http://127.0.0.1:$Port"
$SetupId = [DateTime]::Now.ToString("yyyyMMdd-HHmmss") + "-" + [Guid]::NewGuid().ToString("N").Substring(0, 6)
$Names = @("ASCEND_DB_PATH", "ASCEND_DATA_DIR", "ASCEND_DEBUG", "ASCEND_SECRET_KEY", "ASCEND_QA_ROOT", "ASCEND_QA_ACTIVE_DB", "ASCEND_QA_ACTIVE_DATA_DIR", "ASCEND_QA_OWNER_PASSWORD")
$Previous = @{}
foreach ($Name in $Names) { $Previous[$Name] = [Environment]::GetEnvironmentVariable($Name, "Process") }
$StartedProcess = $null

function Invoke-QACommand([string]$Label, [string[]]$Arguments) {
    $logPath = Join-Path $Paths.ArtifactDirectory ("setup-" + $SetupId + "-" + $Label + ".log")
    Write-Host "Running $Label; log: $logPath"
    & $Python @Arguments 2>&1 | Tee-Object -FilePath $logPath
    if ($LASTEXITCODE -ne 0) { throw "$Label failed with exit code $LASTEXITCODE. See $logPath" }
}

function New-QACredentialPassword {
    $bytes = New-Object byte[] 48
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")
}

function Read-QACredentials([bool]$DatabaseAlreadyExists) {
    if (Test-Path -LiteralPath $Paths.Credentials -PathType Leaf) {
        $values = @{}
        foreach ($line in Get-Content -LiteralPath $Paths.Credentials) {
            if ($line -match "^(username|password)=(.*)$") { $values[$Matches[1]] = $Matches[2] }
        }
        if ($values.username -ne "ascend-qa-owner" -or $values.password -notmatch "^[A-Za-z0-9_-]{64,}$") {
            throw "The local QA credential file is malformed. Do not repair it by reusing owner credentials; use the guarded QA reset procedure."
        }
        return $values.password
    }
    if ($DatabaseAlreadyExists) { throw "The QA database exists but its local QA credential file is missing. Use reset_qa_instance.ps1 -ConfirmResetQA to rotate the synthetic account safely." }
    $password = New-QACredentialPassword
    $text = "username=ascend-qa-owner`r`npassword=$password`r`n"
    [System.IO.File]::WriteAllText($Paths.Credentials, $text, [System.Text.Encoding]::ASCII)
    return $password
}

try {
    Set-Location -LiteralPath $Paths.Repository

    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "The existing ASCEND virtual environment was not found at $Python. No package installation was attempted." }
    if (-not (Test-Path -LiteralPath $Startup -PathType Leaf) -or -not (Test-Path -LiteralPath $Support -PathType Leaf)) { throw "The documented startup or QA helper script is missing." }

    # Preflight before creating directories, migrations, credentials or fixtures.
    Assert-QAPortFree -Port $Port
    Assert-QARoot -Paths $Paths -Create
    Protect-QARoot -Paths $Paths

    foreach ($Directory in @($Paths.DatabaseDirectory, $Paths.DataDirectory, $Paths.ArtifactDirectory, $Paths.LogDirectory)) {
        Assert-QANoReparsePoint -Path $Directory
        New-Item -ItemType Directory -Path $Directory -Force | Out-Null
    }
    foreach ($File in @($Paths.Database, (Join-Path $Paths.DataDirectory "secret_key"), $Paths.Credentials, $Paths.Manifest)) {
        Assert-QANoReparsePoint -Path $File
    }

    $DatabaseAlreadyExists = Test-Path -LiteralPath $Paths.Database -PathType Leaf
    if ((Test-Path -LiteralPath $Paths.DatabaseDirectory) -and (Get-ChildItem -LiteralPath $Paths.DatabaseDirectory -Force | Where-Object { $_.Name -notin @("ascend-qa.sqlite3", "ascend-qa.sqlite3-wal", "ascend-qa.sqlite3-shm") })) {
        throw "The QA database directory contains unexpected files; refusing to use or remove them."
    }

    $env:ASCEND_DB_PATH = $Paths.Database
    $env:ASCEND_DATA_DIR = $Paths.DataDirectory
    $env:ASCEND_DEBUG = "false"
    $env:ASCEND_QA_ROOT = $Paths.QaRoot
    $env:ASCEND_QA_ACTIVE_DB = $Paths.OwnerDatabase
    $env:ASCEND_QA_ACTIVE_DATA_DIR = $Paths.OwnerData
    # Never pass a possibly configured owner key into Django's QA process.
    $env:ASCEND_SECRET_KEY = ""

    $dependencyOutput = & $Python -c "import sys, django; from importlib.metadata import version; import whitenoise, reportlab, pypdf, playwright.sync_api; print('Python', sys.version.split()[0]); print('Django', django.get_version()); print('WhiteNoise', version('whitenoise')); print('ReportLab', reportlab.Version); print('pypdf', version('pypdf')); print('Playwright', version('playwright'))" 2>&1
    if ($LASTEXITCODE -ne 0) { throw "A required local QA dependency could not be imported: $dependencyOutput" }
    $dependencyOutput | ForEach-Object { Write-Host $_ }
    $chromiumPath = & $Python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()" 2>$null
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath (($chromiumPath | Select-Object -Last 1).ToString().Trim()) -PathType Leaf)) {
        throw "Playwright Chromium is not installed in the configured local browser cache. Follow requirements-browser.txt and the README browser-install command; this script will not download software or access the network."
    }

    $password = Read-QACredentials -DatabaseAlreadyExists $DatabaseAlreadyExists
    $env:ASCEND_QA_OWNER_PASSWORD = $password

    Invoke-QACommand -Label "django-check" -Arguments @("manage.py", "check")
    Invoke-QACommand -Label "migration-drift" -Arguments @("manage.py", "makemigrations", "--check", "--dry-run")
    Invoke-QACommand -Label "migrate" -Arguments @("manage.py", "migrate", "--noinput")
    Invoke-QACommand -Label "seed-catalogue-and-source-metadata" -Arguments @("manage.py", "seed_services")
    Invoke-QACommand -Label "verify-isolation-and-adapters" -Arguments @($Support, "verify")
    Invoke-QACommand -Label "ensure-synthetic-owner" -Arguments @($Support, "ensure-owner")

    $qaSecretPath = Join-Path $Paths.DataDirectory "secret_key"
    if (-not (Test-Path -LiteralPath $qaSecretPath -PathType Leaf)) { throw "Django did not create the isolated QA secret file." }
    $qaSecret = (Get-Content -LiteralPath $qaSecretPath -Raw).Trim()
    if ($qaSecret.Length -lt 32) { throw "The isolated QA secret does not meet the minimum length." }

    $env:ASCEND_SECRET_KEY = $qaSecret
    $env:ASCEND_QA_OWNER_PASSWORD = ""
    $stdout = Join-Path $Paths.LogDirectory ("server-" + $SetupId + ".stdout.log")
    $stderr = Join-Path $Paths.LogDirectory ("server-" + $SetupId + ".stderr.log")
    $serverArguments = "-NoProfile -ExecutionPolicy Bypass -File `"$Startup`" -Port $Port"
    $powershell = Get-Command powershell.exe -ErrorAction SilentlyContinue
    if (-not $powershell) { $powershell = Get-Command pwsh.exe -ErrorAction SilentlyContinue }
    if (-not $powershell) { throw "Could not locate PowerShell to run the documented ASCEND startup script." }

    Write-Host "QA data root: $($Paths.QaRoot)"
    Write-Host "QA artifacts: $($Paths.ArtifactDirectory)"
    Write-Host "Starting the DEBUG=False loopback runtime at $BaseUrl"
    $StartedProcess = Start-Process -FilePath $powershell.Source -ArgumentList $serverArguments -WorkingDirectory $Paths.Repository -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    $startTicks = $StartedProcess.StartTime.ToUniversalTime().Ticks
    $manifest = [ordered]@{
        status = "running"
        port = $Port
        server_pid = $StartedProcess.Id
        server_start_ticks = $startTicks
        repository = $Paths.Repository
        startup_script = $Startup
        database = $Paths.Database
        data_directory = $Paths.DataDirectory
        artifact_directory = $Paths.ArtifactDirectory
        server_stdout = $stdout
        server_stderr = $stderr
        credential_file = $Paths.Credentials
        debug = $false
        bind_address = "127.0.0.1"
        started_at_utc = [DateTime]::UtcNow.ToString("o")
    }
    $manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $Paths.Manifest -Encoding UTF8

    $ready = $false
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        $process = Get-Process -Id $StartedProcess.Id -ErrorAction SilentlyContinue
        if (-not $process) { throw "The isolated server process exited. Logs: $stdout and $stderr" }
        try {
            $response = Invoke-WebRequest -Uri "$BaseUrl/accounts/login/" -UseBasicParsing -TimeoutSec 2
            if ($response.StatusCode -eq 200) { $ready = $true; break }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $ready) { throw "The QA runtime did not become ready at $BaseUrl. Logs: $stdout and $stderr" }

    Write-Host "QA instance ready: $BaseUrl"
    Write-Host "Synthetic account: ascend-qa-owner"
    Write-Host "Login password is stored only in the restricted local file: $($Paths.Credentials)"
    Write-Host "Read that file on this machine and enter the password directly in the QA browser. Never paste it into audit reports or external chats."
    Write-Host "Persistent artifacts and server logs: $($Paths.ArtifactDirectory) and $($Paths.LogDirectory)"
    Write-Host "The QA server stays running until scripts\stop_qa_instance.ps1 is run. No discovery polling or external messaging is started."
} catch {
    if ($StartedProcess) {
        try {
            $actualProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $($StartedProcess.Id)" -ErrorAction SilentlyContinue
            $actualTicks = (Get-Process -Id $StartedProcess.Id -ErrorAction SilentlyContinue).StartTime.ToUniversalTime().Ticks
            $expectedStartup = [System.IO.Path]::GetFullPath((Join-Path $Paths.Repository "start_ascend.ps1"))
            if ($actualProcess -and $actualTicks -eq $StartedProcess.StartTime.ToUniversalTime().Ticks -and $actualProcess.CommandLine -like "*$expectedStartup*" -and $actualProcess.CommandLine -match "(?i)-Port\s+18081") {
                & (Join-Path $env:SystemRoot "System32\taskkill.exe") /PID $StartedProcess.Id /T /F | Out-Null
            }
        } catch { Write-Warning "Could not verify/stop the QA process after startup failure; inspect the process and logs manually. $($_.Exception.Message)" }
    }
    Write-Error $_
    exit 1
} finally {
    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name, $Previous[$Name], "Process") }
}
