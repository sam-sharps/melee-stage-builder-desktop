[CmdletBinding()]
param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$repoRoot = Split-Path -Parent $PSScriptRoot
$runtimeDir = Join-Path $repoRoot '.runtime'
$settingsPath = Join-Path $runtimeDir 'windows-settings.json'
$server = $null

function Read-EditorHealth {
    param([string]$Url)
    try { return Invoke-RestMethod -Uri "$Url/api/health" -TimeoutSec 1 -UseBasicParsing }
    catch { return $null }
}

function Test-OurEditor {
    param($Health)
    return ($Health -and $Health.PSObject.Properties['schema'] -and
        $Health.PSObject.Properties['root'] -and
        $Health.schema -eq 'melee.stage_builder.health/v1' -and
        [string]::Equals([IO.Path]::GetFullPath($Health.root).TrimEnd('\'),
            $repoRoot.TrimEnd('\'), [StringComparison]::OrdinalIgnoreCase))
}

function Stop-EditorProcessTree {
    param([Diagnostics.Process]$RootProcess, [string]$DolphinExecutable)
    # The venv's python.exe launches a second Python process on Windows.
    # Snapshot descendants before stopping them; never include a playing Dolphin.
    try {
        $started = $RootProcess.StartTime.ToUniversalTime()
        $snapshot = @(Get-CimInstance Win32_Process)
        $rootEntry = $snapshot | Where-Object { $_.ProcessId -eq $RootProcess.Id }
        if ($rootEntry -and [Math]::Abs(($rootEntry.CreationDate.ToUniversalTime() - $started).TotalSeconds) -gt 1) { return }
        $pending = @([uint32]$RootProcess.Id)
        $owned = @()
        for ($depth = 0; $pending.Count -gt 0 -and $depth -lt 32; $depth++) {
            $next = @()
            foreach ($parentId in $pending) {
                $entry = $snapshot | Where-Object { $_.ProcessId -eq $parentId }
                if ($entry) { $owned += $entry }
                foreach ($child in $snapshot | Where-Object { $_.ParentProcessId -eq $parentId }) {
                    if ($child.CreationDate.ToUniversalTime() -lt $started.AddSeconds(-1)) { continue }
                    if ($child.Name -like '*Dolphin*' -or ($DolphinExecutable -and
                        [string]::Equals($child.ExecutablePath, $DolphinExecutable, [StringComparison]::OrdinalIgnoreCase))) { continue }
                    $next += [uint32]$child.ProcessId
                }
            }
            $pending = $next
        }
        [Array]::Reverse($owned)
        foreach ($entry in $owned) {
            $process = Get-Process -Id $entry.ProcessId -ErrorAction SilentlyContinue
            if ($process -and [Math]::Abs(($process.StartTime.ToUniversalTime() - $entry.CreationDate.ToUniversalTime()).TotalSeconds) -le 1) {
                Stop-Process -InputObject $process -ErrorAction SilentlyContinue
            }
        }
    } catch {
        Write-Warning "Could not finish editor cleanup: $($_.Exception.Message)"
    }
}

try {
    if (-not (Test-Path -LiteralPath $settingsPath)) {
        throw 'Run tools\setup_windows.ps1 first to select your Melee image and prepare the builder.'
    }
    $settings = Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($settings.schema -ne 'melee.stage_builder.windows_settings/v1') {
        throw 'The Windows settings are unsupported. Run tools\setup_windows.ps1 again.'
    }
    $port = [int]$settings.port
    if ($port -lt 1024 -or $port -gt 65535) { throw 'Invalid editor port. Run setup again with -Port 8080.' }
    $url = "http://127.0.0.1:$port"
    if (Test-OurEditor (Read-EditorHealth $url)) {
        if (-not $NoBrowser) { Start-Process $url }
        Write-Host "The editor is already running at $url"
        exit 0
    }
    $connection = New-Object Net.Sockets.TcpClient
    try {
        $pending = $connection.ConnectAsync('127.0.0.1', $port)
        try { $null = $pending.Wait(500) } catch { }
        if ($connection.Connected) {
            throw "Another application is using port $port. Close it or rerun setup with a different -Port."
        }
    } finally { $connection.Dispose() }

    $python = Join-Path $repoRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) { throw 'Python is missing. Run tools\setup_windows.ps1 again.' }
    if (-not (Test-Path -LiteralPath $settings.baseIso -PathType Leaf)) {
        throw "The game image is missing: $($settings.baseIso). Run setup with its new -BaseIso path."
    }
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $runtimeDir 'python'
    $env:UV_PYTHON_INSTALL_BIN = '0'
    $env:UV_PYTHON_INSTALL_REGISTRY = '0'
    $env:UV_CACHE_DIR = Join-Path $runtimeDir 'uv-cache'
    $env:UV_NO_DEV = '1'
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:MELEE_STAGE_BUILDER_ISO = $settings.baseIso
    $env:STAGE_EDITOR_PORT = [string]$port
    if ($settings.slippiDolphin) { $env:MELEE_SLIPPI_DOLPHIN = $settings.slippiDolphin }
    $env:PATH = "$(Join-Path $repoRoot '.venv\Scripts');$(Join-Path $runtimeDir 'tools');$env:PATH"

    Write-Host 'Melee Stage Builder'
    Write-Host "Opening $url"
    Write-Host 'Keep this window open while editing. Close it to stop the editor.'
    Write-Host ''
    $server = Start-Process -FilePath $python -ArgumentList @('-u', 'stage-editor/server.py') -WorkingDirectory $repoRoot -NoNewWindow -PassThru
    $null = $server.Handle
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    while (-not (Test-OurEditor (Read-EditorHealth $url))) {
        if ($server.HasExited) { throw "The editor stopped during startup (exit $($server.ExitCode)). See the message above." }
        if ([DateTime]::UtcNow -gt $deadline) { throw 'The editor did not become ready within 45 seconds. See the message above.' }
        Start-Sleep -Milliseconds 200
    }
    if (-not $NoBrowser) { Start-Process $url }
    $server.WaitForExit()
    if ($server.ExitCode -ne 0) { throw "The editor stopped (exit $($server.ExitCode)). See the message above." }
} catch {
    Write-Host ''
    Write-Host "The editor could not run: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    if ($server) { Stop-EditorProcessTree $server $env:MELEE_SLIPPI_DOLPHIN }
}
