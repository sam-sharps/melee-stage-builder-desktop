<#
.SYNOPSIS
Prepare the native Windows builder and create its desktop launcher.
#>
[CmdletBinding()]
param(
    [string]$BaseIso,
    [string]$SlippiDolphin,
    [string]$DesktopFolder,
    [ValidateRange(1024, 65535)][int]$Port = 8080,
    [switch]$SkipBuild
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$repoRoot = Split-Path -Parent $PSScriptRoot
$runtimeDir = Join-Path $repoRoot '.runtime'
$toolsDir = Join-Path $runtimeDir 'tools'
$settingsPath = Join-Path $runtimeDir 'windows-settings.json'
$uv = Join-Path $toolsDir 'uv.exe'

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Executable exited with code $LASTEXITCODE. See the message above."
    }
}

function Read-Setting {
    param($Settings, [string]$Name)
    if ($Settings -and $Settings.PSObject.Properties[$Name]) {
        return $Settings.$Name
    }
    return $null
}

try {
    if (-not [Environment]::Is64BitOperatingSystem) {
        throw 'The Windows builder requires 64-bit Windows.'
    }
    if (-not (Test-Path -LiteralPath (Join-Path $repoRoot 'melee-decomp\configure.py'))) {
        throw 'The App folder is incomplete: melee-decomp source is missing. Restore a complete clone or app snapshot; the Melee source is included in the repository.'
    }
    New-Item -ItemType Directory -Path $toolsDir -Force | Out-Null

    $settings = $null
    if (Test-Path -LiteralPath $settingsPath) {
        $settings = Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    if (-not $BaseIso) { $BaseIso = Read-Setting $settings 'baseIso' }
    if (-not $BaseIso) { $BaseIso = $env:MELEE_STAGE_BUILDER_ISO }
    if (-not $BaseIso) { $BaseIso = $env:MELEE_BASE_ISO }
    if (-not $BaseIso) {
        $candidates = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'iso') -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Extension -in @('.iso', '.gcm') })
        if ($candidates.Count -eq 1) { $BaseIso = $candidates[0].FullName }
    }
    if (-not $BaseIso) {
        throw 'Supply your clean Melee NTSC-U Rev 2 image with -BaseIso "C:\path\Melee.iso".'
    }
    $BaseIso = (Resolve-Path -LiteralPath $BaseIso).Path
    if (-not $SlippiDolphin) { $SlippiDolphin = Read-Setting $settings 'slippiDolphin' }
    if ($SlippiDolphin) { $SlippiDolphin = (Resolve-Path -LiteralPath $SlippiDolphin).Path }
    if (-not $PSBoundParameters.ContainsKey('Port')) {
        $savedPort = Read-Setting $settings 'port'
        if ($savedPort) { $Port = [int]$savedPort }
    }
    if ($Port -lt 1024 -or $Port -gt 65535) { throw 'The editor port must be between 1024 and 65535.' }
    $activeEditor = $null
    try {
        $activeEditor = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 1 -UseBasicParsing
    } catch { }
    if ($activeEditor -and $activeEditor.PSObject.Properties['root'] -and
        [string]::Equals($activeEditor.root, $repoRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Close the running editor console before running setup, then try again.'
    }
    if (-not $DesktopFolder) {
        $DesktopFolder = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Melee Stage Builder'
    }
    $DesktopFolder = [IO.Path]::GetFullPath($DesktopFolder)

    # Pin the official x64 standalone release and verify its published SHA-256.
    $uvVersion = '0.11.19'
    $uvSha256 = '1665fc8e37b5d70a134820d6d7891747471a2ac8bc940ee7af0b69fd03b28d61'
    $installedVersion = if (Test-Path -LiteralPath $uv) { (& $uv --version) } else { '' }
    if ($installedVersion -notmatch "^uv $([regex]::Escape($uvVersion))( |$)") {
        Write-Host "Installing the local build tools (uv $uvVersion)..."
        $downloadDir = Join-Path $toolsDir ([guid]::NewGuid().ToString())
        New-Item -ItemType Directory -Path $downloadDir | Out-Null
        try {
            $archive = Join-Path $downloadDir 'uv.zip'
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/astral-sh/uv/releases/download/$uvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $archive
            if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $uvSha256) {
                throw 'The uv download did not match its published checksum. Run setup again to retry.'
            }
            Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $downloadDir 'unpacked')
            $downloadedUv = Get-ChildItem -LiteralPath (Join-Path $downloadDir 'unpacked') -Filter 'uv.exe' -File -Recurse | Select-Object -First 1
            if (-not $downloadedUv) { throw 'The uv download did not contain uv.exe.' }
            Copy-Item -LiteralPath $downloadedUv.FullName -Destination $uv -Force
        } finally {
            Remove-Item -LiteralPath $downloadDir -Recurse -Force
        }
    }

    $env:UV_PYTHON_INSTALL_DIR = Join-Path $runtimeDir 'python'
    $env:UV_PYTHON_INSTALL_BIN = '0'
    $env:UV_PYTHON_INSTALL_REGISTRY = '0'
    $env:UV_CACHE_DIR = Join-Path $runtimeDir 'uv-cache'
    $env:UV_NO_DEV = '1'
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:MELEE_STAGE_BUILDER_ISO = $BaseIso
    $env:PATH = "$(Join-Path $repoRoot '.venv\Scripts');$toolsDir;$env:PATH"
    Push-Location $repoRoot
    try {
        Write-Host 'Preparing Python and the locked project dependencies...'
        Invoke-Checked $uv @('python', 'install', '--no-bin', '--no-registry', '3.13')
        $managedPython = & $uv python find --managed-python --system 3.13
        if ($LASTEXITCODE -ne 0 -or -not $managedPython) { throw 'The local Python installation could not be found.' }
        Invoke-Checked $uv @('sync', '--frozen', '--no-dev', '--python', $managedPython.Trim())
        Write-Host 'Verifying the game image and preparing local stage assets...'
        Invoke-Checked $uv @('run', '--frozen', '--no-dev', 'python', 'tools/prepare_private_assets.py', '--base-iso', $BaseIso)
        if (-not $SkipBuild) {
            Write-Host 'Building the Melee runtime natively on Windows...'
            Invoke-Checked $uv @('run', '--frozen', '--no-dev', 'python', 'tools/build_decomp_dol.py', '--build-environment', 'native', '--base-iso', $BaseIso)
        }
    } finally {
        Pop-Location
    }

    $newSettings = [ordered]@{
        schema = 'melee.stage_builder.windows_settings/v1'
        baseIso = $BaseIso
        slippiDolphin = $SlippiDolphin
        port = $Port
    }
    # UTF-8 without a BOM also lets Python tools read the settings directly.
    [IO.File]::WriteAllText($settingsPath, ($newSettings | ConvertTo-Json), (New-Object Text.UTF8Encoding($false)))
    New-Item -ItemType Directory -Path $DesktopFolder -Force | Out-Null
    $shortcutPath = Join-Path $DesktopFolder 'Start Melee Stage Builder.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $env:ComSpec
    $shortcut.Arguments = '/d /c ""' + (Join-Path $repoRoot 'tools\start_stage_builder.cmd') + '""'
    $shortcut.WorkingDirectory = $repoRoot
    $shortcut.Description = 'Open the local Melee Stage Builder editor'
    $shortcut.Save()
    Write-Host ''
    Write-Host "Ready. Double-click: $shortcutPath"
    if ($SkipBuild) { Write-Host 'The runtime build was skipped. If this is a new installation, rerun setup without -SkipBuild before using Build & Launch.' }
} catch {
    Write-Host ''
    Write-Host "Setup stopped: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
