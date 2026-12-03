# ============================================================
# make_runtime_env.ps1 - rebuild .runtime\python from the clean sample
#
# .env holds the pristine upstream environment and is READ ONLY.
# .runtime holds the working environment: pristine copy + bundled libs.
#
# This script only handles Python. Java / MinGW are copied by the user
# manually from .env\bin into .runtime and are not touched here.
#
# Flow (happy path):
#   rename old python -> copy .env\bin\python -> pip install libs -> delete old
#
# Flow (failure):
#   delete the new python -> rename old back -> report the error
#
# Usage:
#   make_runtime_env.ps1 [-Ai|-NoPause] [-Packages bleak] [-Source <dir>]
#
#   -Ai / -NoPause  automation mode: never prompt, no final pause
#   -Packages   one or more pip requirement specifiers (default: bleak)
#   -Source     source interpreter directory (default: .env\bin\python)
#
# Result:
#   .runtime\python                rebuilt interpreter with the requested libs
#   .runtime\python\VERSION.txt    what was installed and when
#
# RULE: keep this file ASCII-only.
# ============================================================

[CmdletBinding()]
param(
    [Alias('NoPause')]
    [switch]$Ai,
    [string[]]$Packages = @('bleak'),
    [string]$Source = ''
)

$ErrorActionPreference = 'Stop'
$script:ExitCode = 0

# ------------------------------------------------------------
# layout
# ------------------------------------------------------------
$ScriptDir  = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectDir = Split-Path -Parent (Split-Path -Parent $ScriptDir)
$EnvBin     = Join-Path $ProjectDir '.env\bin'
$RuntimeDir = Join-Path $ProjectDir '.runtime'

if ([string]::IsNullOrWhiteSpace($Source)) {
    $Source = Join-Path $EnvBin 'python'
}
$Source  = [IO.Path]::GetFullPath($Source)
$Target  = Join-Path $RuntimeDir 'python'
$Stamp   = Get-Date -Format 'yyyyMMdd-HHmmss'
$Backup  = Join-Path $RuntimeDir "python.old-$Stamp"
$Staging = Join-Path $RuntimeDir "python.new-$Stamp"

# ------------------------------------------------------------
# helpers
# ------------------------------------------------------------
function Write-Step([string]$Text) { Write-Host "[*] $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text)   { Write-Host "[OK] $Text" -ForegroundColor Green }
function Write-Warn([string]$Text) { Write-Host "[!] $Text" -ForegroundColor Yellow }
function Write-Fail([string]$Text) { Write-Host "[X] $Text" -ForegroundColor Red }

function Write-TextFile([string]$Path, [string]$Text) {
    # UTF-8 without BOM so consumers never see a stray \ufeff
    [IO.File]::WriteAllText($Path, $Text, [Text.UTF8Encoding]::new($false))
}

function Get-DirStats([string]$Path) {
    $files = Get-ChildItem -LiteralPath $Path -Recurse -File -ErrorAction SilentlyContinue
    $count = ($files | Measure-Object).Count
    $bytes = ($files | Measure-Object -Property Length -Sum).Sum
    if ($null -eq $bytes) { $bytes = 0 }
    [pscustomobject]@{
        Count = $count
        Bytes = [int64]$bytes
        MB    = [math]::Round($bytes / 1MB, 1)
    }
}

# Copy a tree with .NET APIs: much faster than Copy-Item on ~2500 files and
# it keeps the original timestamps.
function Copy-Tree([string]$From, [string]$To) {
    if (-not (Test-Path -LiteralPath $To)) {
        New-Item -ItemType Directory -Path $To -Force | Out-Null
    }
    $rootLength = (Resolve-Path -LiteralPath $From).Path.Length + 1
    Get-ChildItem -LiteralPath $From -Recurse -Force | ForEach-Object {
        $relative = $_.FullName.Substring($rootLength)
        $destPath = Join-Path $To $relative
        if ($_.PSIsContainer) {
            if (-not (Test-Path -LiteralPath $destPath)) {
                New-Item -ItemType Directory -Path $destPath -Force | Out-Null
            }
        } else {
            $destDir = Split-Path -Parent $destPath
            if (-not (Test-Path -LiteralPath $destDir)) {
                New-Item -ItemType Directory -Path $destDir -Force | Out-Null
            }
            [IO.File]::Copy($_.FullName, $destPath, $true)
            $attrs = [IO.File]::GetAttributes($destPath)
            if (($attrs -band [IO.FileAttributes]::ReadOnly) -ne 0) {
                [IO.File]::SetAttributes($destPath, ($attrs -bxor [IO.FileAttributes]::ReadOnly))
            }
            try {
                [IO.File]::SetLastWriteTime($destPath, [IO.File]::GetLastWriteTime($_.FullName))
            } catch {
                # timestamps are cosmetic, never fail the build because of them
            }
        }
    }
}

function Ensure-Dir([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Remove-Quiet([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    try {
        Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction Stop
    } catch {
        Write-Warn "Could not remove: $Path"
        Write-Warn $_.Exception.Message
    }
}

# ------------------------------------------------------------
# rollback state: 0 = untouched, 1 = old renamed, 2 = staging created
# ------------------------------------------------------------
$Stage = 0

function Invoke-Rollback {
    Write-Warn 'Rolling back...'
    if ($Stage -ge 2) {
        Remove-Quiet $Staging
        Write-Warn "Removed the incomplete new environment: $Staging"
    }
    if ($Stage -ge 1 -and (Test-Path -LiteralPath $Backup)) {
        if (Test-Path -LiteralPath $Target) {
            Remove-Quiet $Target
        }
        try {
            Move-Item -LiteralPath $Backup -Destination $Target -ErrorAction Stop
            Write-Warn "Restored the previous environment: $Target"
        } catch {
            Write-Fail "Could not restore $Backup -> $Target"
            Write-Fail $_.Exception.Message
            Write-Fail "The previous environment is still available at: $Backup"
        }
    }
}

# ------------------------------------------------------------
# main
# ------------------------------------------------------------
Write-Host ''
Write-Host '============================================================'
Write-Host ' dlqq-llm-train - rebuild .runtime\python'
Write-Host '============================================================'
Write-Host ''

try {
    Write-Step "Project  : $ProjectDir"
    Write-Step "Source   : $Source"
    Write-Step "Target   : $Target"
    Write-Step "Packages : $($Packages -join ', ')"
    Write-Host ''

    # ---- 1. validate the pristine source -------------------
    $SourceExe = Join-Path $Source 'python.exe'
    if (-not (Test-Path -LiteralPath $SourceExe)) {
        throw "python.exe not found in the source: $SourceExe`nRestore .env\bin\python (or .env\zip) and retry."
    }

    $sourceVersion = & $SourceExe -c "import sys;print(sys.version.split()[0])" 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "The source interpreter failed to start: $SourceExe`n$sourceVersion"
    }
    $sourceVersion = ("$sourceVersion").Trim()
    Write-Ok "Source interpreter: Python $sourceVersion"

    if (-not (Test-Path -LiteralPath $RuntimeDir)) {
        New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null
    }

    # ---- 2. move the old environment aside ----------------
    if (Test-Path -LiteralPath $Target) {
        Write-Step "Renaming the old environment: $Target -> $Backup"
        try {
            Move-Item -LiteralPath $Target -Destination $Backup -ErrorAction Stop
        } catch {
            throw "Cannot rename the old environment. Stop any process that uses it (the MCP server, the BLE backend) and retry.`n$($_.Exception.Message)"
        }
        $Stage = 1
        Write-Ok 'Old environment moved aside.'
    } else {
        Write-Step 'No existing .runtime\python, nothing to move aside.'
    }

    # ---- 3. copy the pristine environment ------------------
    Write-Step "Copying the pristine environment: $Source -> $Staging"
    Copy-Tree $Source $Staging
    $Stage = 2
    $staged = Get-DirStats $Staging
    Write-Ok ("Copied {0} files ({1} MB)." -f $staged.Count, $staged.MB)

    # ---- 4. install the third-party libraries --------------
    $StagingExe = Join-Path $Staging 'python.exe'
    Write-Step "Installing packages: $($Packages -join ' ')"
    Write-Host ''

    $pipArgs = @(
        '-m', 'pip', 'install',
        '--no-warn-script-location',
        '--disable-pip-version-check',
        '--no-input'
    ) + $Packages

    & $StagingExe @pipArgs
    $pipExit = $LASTEXITCODE
    Write-Host ''

    if ($pipExit -ne 0) {
        throw "pip install failed with exit code $pipExit. Check the network / proxy settings and retry."
    }
    Write-Ok 'Packages installed.'

    # ---- 5. collect the license texts ----------------------
    # The interpreter license plus every installed distribution license, so
    # the release can ship the complete legal material from .runtime alone.
    Write-Step 'Collecting the license texts...'
    $LicensesDir = Join-Path $Staging 'licenses'
    Ensure-Dir $LicensesDir

    $SourceLicense = Join-Path $Staging 'LICENSE.txt'
    if (Test-Path -LiteralPath $SourceLicense) {
        [IO.File]::Copy($SourceLicense, (Join-Path $LicensesDir 'PYTHON-LICENSE.txt'), $true)
        Write-Ok 'Added PYTHON-LICENSE.txt.'
    }

    $LicenseCount = 0
    $SitePackages = Join-Path $Staging 'Lib\site-packages'
    if (Test-Path -LiteralPath $SitePackages) {
        Get-ChildItem -LiteralPath $SitePackages -Directory -Filter '*.dist-info' | ForEach-Object {
            $distInfo = $_
            $distName = $distInfo.Name -replace '-[^-]+\.dist-info$', ''
            foreach ($candidate in @('LICENSE', 'LICENSE.txt', 'LICENSE.md', 'COPYING', 'COPYING.txt', 'NOTICE')) {
                $file = Join-Path $distInfo.FullName $candidate
                if (Test-Path -LiteralPath $file) {
                    $extension = [IO.Path]::GetExtension($file)
                    [IO.File]::Copy($file, (Join-Path $LicensesDir "$distName-LICENSE$extension"), $true)
                    $LicenseCount++
                    break
                }
            }
            $nested = Join-Path $distInfo.FullName 'licenses'
            if (Test-Path -LiteralPath $nested) {
                Copy-Tree $nested (Join-Path $LicensesDir $distName)
                $LicenseCount++
            }
        }
    }
    Write-Ok "Collected $LicenseCount per-package license file(s)."

    # ---- 6. record what we built ---------------------------
    $installed = & $StagingExe -c "import importlib.metadata as m;names=sorted({d.metadata['Name'] for d in m.distributions() if d.metadata['Name']});print(', '.join(n+'=='+m.version(n) for n in names))" 2>&1
    $installed = ("$installed").Trim()

    $final = Get-DirStats $Staging
    $versionText = @(
        "Python $sourceVersion",
        "built $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
        "files $($final.Count), size $($final.MB) MB",
        "source $Source",
        "packages $installed"
    ) -join "`r`n"
    Write-TextFile (Join-Path $Staging 'VERSION.txt') ($versionText + "`r`n")
    Write-Ok 'VERSION.txt written.'

    # ---- 7. activate the new environment -------------------
    Move-Item -LiteralPath $Staging -Destination $Target -ErrorAction Stop
    $Stage = 0
    Write-Ok "New environment activated: $Target"

    # ---- 8. drop the old environment -----------------------
    if (Test-Path -LiteralPath $Backup) {
        Write-Step "Removing the old environment: $Backup"
        Remove-Quiet $Backup
        $Stage = 0
        Write-Ok 'Old environment removed.'
    }

    Write-Host ''
    Write-Host '============================================================'
    Write-Host ' Done.'
    Write-Host '============================================================'
    Write-Host " Python  : $Target\python.exe"
    Write-Host " Version : $sourceVersion"
    Write-Host " Files   : $($final.Count) ($($final.MB) MB)"
    Write-Host ''

    # ---- 9. verify the imports the BLE backend needs -------
    Write-Step 'Verifying the imports needed by the BLE backend...'
    $TargetExe = Join-Path $Target 'python.exe'
    & $TargetExe -c "import bleak,asyncio,json,threading,ctypes,ssl,zlib,sqlite3;import importlib.metadata as m;print('bleak', m.version('bleak'))"
    if ($LASTEXITCODE -ne 0) {
        Write-Warn 'The import check failed. The environment was built but is not usable.'
        $script:ExitCode = 1
    } else {
        Write-Ok 'Import check passed.'
    }
}
catch {
    Write-Host ''
    Write-Fail $_.Exception.Message
    Invoke-Rollback
    $script:ExitCode = 1
}
finally {
    if (-not $Ai) {
        Write-Host ''
        Read-Host 'Press Enter to continue' | Out-Null
    }
}

exit $script:ExitCode
