param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 18080
)

$ErrorActionPreference = "Stop"
$Repository = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$Python = Join-Path $Repository ".venv\Scripts\python.exe"
$Startup = Join-Path $Repository "start_ascend.ps1"
$Helper = Join-Path $PSScriptRoot "runtime_acceptance.py"
$ArtifactRoot = Join-Path $env:TEMP ("ascend-runtime-validation-" + [Guid]::NewGuid().ToString("N"))
$DataRoot = Join-Path $ArtifactRoot "data"
$Artifacts = Join-Path $ArtifactRoot "screenshots"
$FixtureFile = Join-Path $ArtifactRoot "fixtures.json"
$Stdout = Join-Path $ArtifactRoot "server.stdout.log"
$Stderr = Join-Path $ArtifactRoot "server.stderr.log"
$Database = Join-Path $DataRoot "isolated-runtime.sqlite3"
$BaseUrl = "http://127.0.0.1:$Port"
$Password = [Guid]::NewGuid().ToString("N") + [Guid]::NewGuid().ToString("N")
$Names = @("ASCEND_DB_PATH", "ASCEND_DATA_DIR", "ASCEND_DEBUG", "ASCEND_SECRET_KEY", "ASCEND_RUNTIME_PASSWORD", "ASCEND_RUNTIME_ACTIVE_DB_GUARD", "ASCEND_RUNTIME_ARTIFACT_ROOT", "PLAYWRIGHT_BROWSERS_PATH")
$Previous = @{}
foreach ($Name in $Names) { $Previous[$Name] = [Environment]::GetEnvironmentVariable($Name, "Process") }
$Server = $null
$ServerPid = $null
$ServerStartTicks = $null
$OriginalLocation = Get-Location
$Stage = "initializing"
$Failed = $false

Write-Host "Runtime validation artifact directory: $ArtifactRoot"

function Assert-PortAvailable([int]$CandidatePort) {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $CandidatePort)
    try {
        $listener.Start()
    } catch {
        throw "Requested loopback port $CandidatePort is already occupied or unavailable. No runtime process or fixture database was started."
    } finally {
        if ($listener.Server.IsBound) { $listener.Stop() }
    }
}

function Get-FullPath([string]$PathValue) {
    return [System.IO.Path]::GetFullPath($PathValue)
}

function Write-FailureReport([string]$Message) {
    New-Item -ItemType Directory -Path $ArtifactRoot -Force | Out-Null
    $report = [ordered]@{
        status = "failed"
        stage = $Stage
        message = $Message
        port = $Port
        repository = $Repository
        artifacts = $ArtifactRoot
        screenshots = $Artifacts
        server_stdout = $Stdout
        server_stderr = $Stderr
        isolated_database = $Database
        timestamp = [DateTime]::UtcNow.ToString("o")
    }
    $report | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $ArtifactRoot "failure.json") -Encoding UTF8
}

try {
    $Stage = "artifact initialization"
    New-Item -ItemType Directory -Path $ArtifactRoot, $DataRoot, $Artifacts -Force | Out-Null
    Set-Location -LiteralPath $Repository
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "ASCEND virtual environment not found: $Python" }
    if (-not (Test-Path -LiteralPath $Startup -PathType Leaf)) { throw "Documented startup script not found: $Startup" }
    if (-not (Test-Path -LiteralPath $Helper -PathType Leaf)) { throw "Runtime acceptance helper not found: $Helper" }

    $Stage = "port preflight"
    Assert-PortAvailable -CandidatePort $Port

    $activeDatabase = $Previous["ASCEND_DB_PATH"]
    if ([string]::IsNullOrWhiteSpace($activeDatabase)) {
        $activeDataRoot = $Previous["ASCEND_DATA_DIR"]
        if ([string]::IsNullOrWhiteSpace($activeDataRoot)) { $activeDataRoot = Join-Path $Repository "data" }
        $activeDatabase = Join-Path $activeDataRoot "ascend.sqlite3"
    }
    $activeDatabaseFull = Get-FullPath $activeDatabase
    $isolatedDatabaseFull = Get-FullPath $Database
    if ($activeDatabaseFull.Equals($isolatedDatabaseFull, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Isolation guard rejected the runtime database because it resolves to the active owner database."
    }
    if (Test-Path -LiteralPath $Database) { throw "Isolation guard rejected an existing synthetic database path: $Database" }

    $env:ASCEND_DB_PATH = $Database
    $env:ASCEND_DATA_DIR = $DataRoot
    $env:ASCEND_DEBUG = "false"
    $env:ASCEND_SECRET_KEY = [Guid]::NewGuid().ToString("N") + [Guid]::NewGuid().ToString("N")
    $env:ASCEND_RUNTIME_PASSWORD = $Password
    $env:ASCEND_RUNTIME_ACTIVE_DB_GUARD = $activeDatabaseFull
    $env:ASCEND_RUNTIME_ARTIFACT_ROOT = $ArtifactRoot
    if (-not $env:PLAYWRIGHT_BROWSERS_PATH) {
        $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $env:LOCALAPPDATA "ms-playwright"
    }

    $Stage = "isolated database migration"
    Write-Host "Preparing isolated SQLite database: $Database"
    & $Python manage.py migrate --noinput
    if ($LASTEXITCODE -ne 0) { throw "Isolated database migrations failed with exit code $LASTEXITCODE" }
    & $Python manage.py seed_services
    if ($LASTEXITCODE -ne 0) { throw "Service catalogue setup failed with exit code $LASTEXITCODE" }
    $Stage = "synthetic fixture creation"
    & $Python $Helper prepare $FixtureFile
    if ($LASTEXITCODE -ne 0) { throw "Synthetic runtime fixtures could not be created (exit code $LASTEXITCODE)" }

    $Stage = "server startup"
    $PowerShellCommand = Get-Command powershell.exe -ErrorAction SilentlyContinue
    if (-not $PowerShellCommand) { $PowerShellCommand = Get-Command pwsh.exe -ErrorAction SilentlyContinue }
    if (-not $PowerShellCommand) { throw "PowerShell executable could not be located to start the documented runtime script." }
    $Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$Startup`" -Port $Port"
    $Server = Start-Process -FilePath $PowerShellCommand.Source -ArgumentList $Arguments -WorkingDirectory $Repository -WindowStyle Hidden -PassThru -RedirectStandardOutput $Stdout -RedirectStandardError $Stderr
    $ServerPid = $Server.Id
    $ServerStartTicks = $Server.StartTime.ToUniversalTime().Ticks

    $Stage = "runtime readiness"
    $Ready = $false
    for ($Attempt = 0; $Attempt -lt 40; $Attempt++) {
        if ($Server.HasExited) { throw "start_ascend.ps1 exited early. Inspect $Stdout and $Stderr" }
        try {
            $Response = Invoke-WebRequest -Uri "$BaseUrl/accounts/login/" -UseBasicParsing -TimeoutSec 2
            if ($Response.StatusCode -eq 200) { $Ready = $true; break }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $Ready) { throw "Local runtime did not become reachable at $BaseUrl. Inspect $Stdout and $Stderr" }

    $Stage = "browser and HTTP acceptance"
    Write-Host "Running browser and static-asset acceptance against start_ascend.ps1 (DEBUG=False)."
    & $Python $Helper verify $BaseUrl $Artifacts $FixtureFile
    if ($LASTEXITCODE -ne 0) { throw "Runtime browser validation failed with exit code $LASTEXITCODE. See $(Join-Path $Artifacts 'report.json')" }
    Write-Host "Runtime validation passed. Screenshots and report: $ArtifactRoot"
} catch {
    $Failed = $true
    $message = $_.Exception.Message
    try { Write-FailureReport -Message $message } catch { Write-Warning "Could not write failure.json: $($_.Exception.Message)" }
    Write-Error "$message`nRuntime artifacts: $ArtifactRoot`nServer stdout: $Stdout`nServer stderr: $Stderr"
} finally {
    if ($ServerPid -and $ServerStartTicks) {
        $ownedRoot = Get-Process -Id $ServerPid -ErrorAction SilentlyContinue
        if ($ownedRoot -and $ownedRoot.StartTime.ToUniversalTime().Ticks -eq $ServerStartTicks) {
            # Kill only the process tree rooted at the exact PowerShell process
            # started above; the creation-time check prevents acting on a reused PID.
            & (Join-Path $env:SystemRoot "System32\taskkill.exe") /PID $ServerPid /T /F | Out-Null
        }
    }
    foreach ($Name in $Names) {
        [Environment]::SetEnvironmentVariable($Name, $Previous[$Name], "Process")
    }
    Set-Location -LiteralPath $OriginalLocation.Path
    if ($Failed) { Write-Host "Runtime validation failed. Artifacts and server logs: $ArtifactRoot" }
    else { Write-Host "Runtime validation completed. Artifacts: $ArtifactRoot" }
}

if ($Failed) { exit 1 }
