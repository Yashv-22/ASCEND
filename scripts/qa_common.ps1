Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Get-QAPaths {
    $repository = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
    $localData = $env:LOCALAPPDATA
    if ([string]::IsNullOrWhiteSpace($localData)) {
        if ([string]::IsNullOrWhiteSpace($env:USERPROFILE)) { throw "LOCALAPPDATA and USERPROFILE are unavailable; refusing to choose a QA data path." }
        $localData = Join-Path $env:USERPROFILE "AppData\Local"
    }

    $qaRoot = [System.IO.Path]::GetFullPath((Join-Path $localData "ASCEND-QA"))
    $ownerDataRaw = $env:ASCEND_DATA_DIR
    if ([string]::IsNullOrWhiteSpace($ownerDataRaw)) { $ownerDataRaw = Join-Path $repository "data" }
    if (-not [System.IO.Path]::IsPathRooted($ownerDataRaw)) { $ownerDataRaw = Join-Path $repository $ownerDataRaw }
    $ownerData = [System.IO.Path]::GetFullPath($ownerDataRaw)

    $ownerDatabaseRaw = $env:ASCEND_DB_PATH
    if ([string]::IsNullOrWhiteSpace($ownerDatabaseRaw)) { $ownerDatabaseRaw = Join-Path $ownerData "ascend.sqlite3" }
    if (-not [System.IO.Path]::IsPathRooted($ownerDatabaseRaw)) { $ownerDatabaseRaw = Join-Path $repository $ownerDatabaseRaw }
    $ownerDatabase = [System.IO.Path]::GetFullPath($ownerDatabaseRaw)
    $ownerSecretFile = [System.IO.Path]::GetFullPath((Join-Path $ownerData "secret_key"))

    $paths = [ordered]@{
        Repository = $repository
        QaRoot = $qaRoot
        DatabaseDirectory = [System.IO.Path]::GetFullPath((Join-Path $qaRoot "database"))
        Database = [System.IO.Path]::GetFullPath((Join-Path $qaRoot "database\ascend-qa.sqlite3"))
        DataDirectory = [System.IO.Path]::GetFullPath((Join-Path $qaRoot "appdata"))
        ArtifactDirectory = [System.IO.Path]::GetFullPath((Join-Path $qaRoot "artifacts"))
        LogDirectory = [System.IO.Path]::GetFullPath((Join-Path $qaRoot "logs"))
        Credentials = [System.IO.Path]::GetFullPath((Join-Path $qaRoot "qa-login.txt"))
        Marker = [System.IO.Path]::GetFullPath((Join-Path $qaRoot ".ascend-qa-root"))
        Manifest = [System.IO.Path]::GetFullPath((Join-Path $qaRoot "qa-instance.json"))
        OwnerData = $ownerData
        OwnerDatabase = $ownerDatabase
        OwnerSecretFile = $ownerSecretFile
    }

    foreach ($ownerPath in @($ownerData, $ownerDatabase, $ownerSecretFile)) {
        if (Test-QAPathOverlap -First $qaRoot -Second $ownerPath) {
            throw "QA path overlaps a configured owner data path. No owner path will be used for QA: $ownerPath"
        }
    }
    if ($paths.Database.Equals($ownerDatabase, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "QA database resolves to the active owner database; refusing to continue."
    }
    return [pscustomobject]$paths
}

function Test-QAPathOverlap([string]$First, [string]$Second) {
    $a = [System.IO.Path]::GetFullPath($First).TrimEnd('\', '/')
    $b = [System.IO.Path]::GetFullPath($Second).TrimEnd('\', '/')
    $comparison = [System.StringComparison]::OrdinalIgnoreCase
    return $a.Equals($b, $comparison) -or $a.StartsWith($b + [System.IO.Path]::DirectorySeparatorChar, $comparison) -or $b.StartsWith($a + [System.IO.Path]::DirectorySeparatorChar, $comparison)
}

function Assert-QANoReparsePoint([string]$Path) {
    if (Test-Path -LiteralPath $Path) {
        $item = Get-Item -LiteralPath $Path -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "QA path is a symlink or reparse point; refusing to read or modify it: $Path"
        }
    }
}

function Assert-QARoot([object]$Paths, [switch]$Create) {
    Assert-QANoReparsePoint -Path $Paths.QaRoot
    if (-not (Test-Path -LiteralPath $Paths.QaRoot)) {
        if (-not $Create) { throw "Isolated QA directory does not exist. Run start_qa_instance.ps1 first." }
        New-Item -ItemType Directory -Path $Paths.QaRoot -Force | Out-Null
    }

    Assert-QANoReparsePoint -Path $Paths.Marker
    if (Test-Path -LiteralPath $Paths.Marker -PathType Leaf) { return }
    $contents = @(Get-ChildItem -LiteralPath $Paths.QaRoot -Force -ErrorAction Stop)
    if ($contents.Count -gt 0) { throw "QA root exists without its ASCEND marker and is not empty; refusing to reuse it: $($Paths.QaRoot)" }
    if (-not $Create) { throw "QA root marker is missing; refusing to reset or stop an unverified directory." }
    Set-Content -LiteralPath $Paths.Marker -Value "ASCEND isolated QA data only. Never store owner records here." -Encoding ASCII
}

function Protect-QARoot([object]$Paths) {
    $principal = (& whoami.exe).Trim()
    if ([string]::IsNullOrWhiteSpace($principal)) { throw "Could not identify the current Windows account to protect QA files." }
    $userAce = "{0}:(OI)(CI)F" -f $principal
    & icacls.exe $Paths.QaRoot /inheritance:r /grant:r $userAce "SYSTEM:(OI)(CI)F" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not restrict access to the isolated QA data directory (icacls exit $LASTEXITCODE)." }
}

function Assert-QAPortFree([int]$Port) {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
    try { $listener.Start() }
    catch { throw "Loopback port $Port is already occupied or unavailable. No QA database or fixture was changed." }
    finally { if ($listener.Server.IsBound) { $listener.Stop() } }
}

function Get-VerifiedQAProcess([object]$Paths) {
    if (-not (Test-Path -LiteralPath $Paths.Manifest -PathType Leaf)) { return $null }
    $manifest = Get-Content -LiteralPath $Paths.Manifest -Raw | ConvertFrom-Json
    if ($manifest.status -ne "running" -or [int]$manifest.port -ne 18081) { return $null }
    $expectedStartup = [System.IO.Path]::GetFullPath((Join-Path $Paths.Repository "start_ascend.ps1"))
    $processId = [int]$manifest.server_pid
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $processId" -ErrorAction SilentlyContinue
    if (-not $process) { return $null }
    $actualStartupTicks = (Get-Process -Id $processId -ErrorAction Stop).StartTime.ToUniversalTime().Ticks
    if ($actualStartupTicks -ne [long]$manifest.server_start_ticks) { throw "The recorded QA PID has been reused; refusing to stop it." }
    if ($process.Name -notin @("powershell.exe", "pwsh.exe") -or $process.CommandLine -notlike "*$expectedStartup*" -or $process.CommandLine -notmatch "(?i)-Port\s+18081") {
        throw "The recorded QA PID no longer matches the expected ASCEND 18081 startup command; refusing to stop it."
    }
    return $process
}
