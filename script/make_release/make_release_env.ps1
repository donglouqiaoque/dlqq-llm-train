# ============================================================
# make_release_env.ps1 - build the shippable release package
#
# .runtime is the full working environment.
# .release only carries what an end user needs, plus every license file.
#
# Layout produced:
#   .release\dlt-<version>\
#       bin\    the payload that goes into the archive
#       zip\    dlt-<version>-win-x86_64-bin.tar.xz
#       exe\    dlt-<version>-win-x86_64-installer.exe
#
# Steps:
#   0. build the launcher (compile_start\compile_start_exe.bat -ai)
#   1. read project_name / version from code\config\version.json
#   2. rename any existing bin / zip / exe to *.old-<stamp>
#   3. create fresh bin / zip / exe
#   4. jlink a minimal JRE from .runtime\java\jmods -> bin\.runtime\java
#   5. copy the Java license material                  -> bin\.runtime\java\legal
#   6. copy the minimal Python runtime                 -> bin\.runtime\python
#   7. copy the Python license material                -> bin\.runtime\python\licenses
#   8. copy the MCP dependency jars                    -> bin\.runtime\libs
#   9. copy the consolidated license texts             -> bin\licenses
#  10. copy the jar, launcher, code, web, properties   -> bin\
#  11. copy LICENSE and THIRD-PARTY-NOTICES.txt        -> bin\
#  12. archive bin as tar.xz (LZMA2, falls back to zip)-> zip\
#  13. build the installer with Inno Setup             -> exe\
#  14. delete the *.old-* folders
#
# The release keeps the project's .runtime layout because the application
# resolves its bundled Python, Java and MCP jar relative to the project root:
#   <root>\.runtime\python\python.exe
#   <root>\.runtime\java\bin\java.exe
#   <root>\.runtime\dlqq_mcp_server.jar
#   <root>\.runtime\default_workspace
#
# Any failure removes the new bin / zip / exe and restores the previous ones.
# A failure in step 0 leaves .release completely untouched.
#
# Usage:
#   make_release_env.ps1 [-Ai|-NoPause] [-Iscc <path>] [-BuildScript <path>]
#                        [-SkipBuild] [-SkipInstaller] [-SkipZip]
#
#   -Ai / -NoPause  automation mode: never prompt, no final pause
#   -Iscc           Inno Setup compiler path; auto-detected from PATH when empty
#   -BuildScript    launcher build script (default: compile_start_exe.bat)
#   -SkipBuild      package the existing .runtime\start.exe
#   -SkipInstaller  build bin and zip only, do not build the installer
#   -SkipZip        build bin and installer only, do not build the archive
#
# NOTE: torch / numpy / transformers are installed into .runtime\python by the
#       user and are always excluded from the release payload. Other packages
#       present in .runtime\python are still copied; rebuild it with
#       make_runtime_env.ps1 first when a clean, minimal runtime is wanted.
#
# RULE: this file must be saved as UTF-8 WITH a BOM. The generated .iss embeds
#       Simplified Chinese text, and PowerShell 5.1 decodes a BOM-less script
#       with the ANSI code page.
# ============================================================

[CmdletBinding()]
param(
    [Alias('NoPause')]
    [switch]$Ai,
    [string]$Iscc = '',
    [string]$BuildScript = '',
    [switch]$SkipBuild,
    [switch]$SkipInstaller,
    [switch]$SkipZip
)

$ErrorActionPreference = 'Stop'
$script:ExitCode = 0

Add-Type -AssemblyName System.IO.Compression | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem | Out-Null

# ------------------------------------------------------------
# layout
# ------------------------------------------------------------
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectDir  = Split-Path -Parent (Split-Path -Parent $ScriptDir)
$RuntimeDir  = Join-Path $ProjectDir '.runtime'
$ReleaseBase = Join-Path $ProjectDir '.release'
$VersionFile = Join-Path $ProjectDir 'code\config\version.json'
$WorkDir     = Join-Path $ProjectDir '.ai_res\make_release'
$StartExe    = Join-Path $RuntimeDir 'start.exe'
$IconFile    = Join-Path $ProjectDir 'script\compile_start\logo.ico'
$IconPng     = Join-Path $ProjectDir 'script\compile_start\logo.png'

# Modules shipped in the trimmed JRE. Keep this aligned with the MCP server.
$JreModules = @(
    'java.base',
    'java.desktop',
    'java.instrument',
    'java.logging',
    'java.management',
    'java.naming',
    'java.net.http',
    'java.prefs',
    'java.scripting',
    'java.security.jgss',
    'java.security.sasl',
    'java.sql',
    'java.sql.rowset',
    'java.transaction.xa',
    'java.xml',
    'java.xml.crypto',
    'jdk.charsets',
    'jdk.crypto.cryptoki',
    'jdk.crypto.ec',
    'jdk.crypto.mscapi',
    'jdk.localedata',
    'jdk.management',
    'jdk.naming.dns',
    'jdk.httpserver',
    'jdk.net',
    'jdk.nio.mapmode',
    'jdk.security.auth',
    'jdk.security.jgss',
    'jdk.unsupported',
    'jdk.unsupported.desktop',
    'jdk.xml.dom',
    'jdk.zipfs'
)

# Directories removed from the copied Python runtime. These are unrelated to
# the application, the MCP BLE backend, and the training environment.
# Training dependencies (torch / numpy / transformers) are installed into
# .runtime\python by the user and must never be shipped in the release.
$PythonExcludeDirs = @(
    'tcl',
    'Scripts',
    'include',
    'libs',
    'Lib\tkinter',
    'Lib\idlelib',
    'Lib\turtledemo',
    'Lib\turtle.py',
    'Lib\test',
    'Lib\venv',
    'Lib\lib2to3',
    'Lib\__phello__',
    'Lib\wsgiref',
    'Lib\xmlrpc',
    'Lib\curses',
    'Lib\dbm',
    'Lib\unittest',
    'Lib\site-packages\torch',
    'Lib\site-packages\torchgen',
    'Lib\site-packages\functorch',
    'Lib\site-packages\numpy',
    'Lib\site-packages\numpy.libs',
    'Lib\site-packages\transformers'
)

# Glob patterns removed from the copied Python runtime.
$PythonExcludePatterns = @(
    'Lib\site-packages\__pycache__',
    'Lib\site-packages\torch-*.dist-info',
    'Lib\site-packages\torchgen-*.dist-info',
    'Lib\site-packages\functorch-*.dist-info',
    'Lib\site-packages\numpy-*.dist-info',
    'Lib\site-packages\transformers-*.dist-info',
    'DLLs\_test*.pyd',
    'DLLs\_ctypes_test.pyd',
    'DLLs\_tkinter.pyd',
    'DLLs\tcl*.dll',
    'DLLs\tk*.dll',
    'DLLs\_tkinter_d.lib',
    'NEWS.txt',
    '**\__pycache__',
    '**\*.pyc',
    '**\*.pyo'
)

# ------------------------------------------------------------
# helpers
# ------------------------------------------------------------
function Write-Step([string]$Text) { Write-Host "[*] $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text)   { Write-Host "[OK] $Text" -ForegroundColor Green }
function Write-Warn([string]$Text) { Write-Host "[!] $Text" -ForegroundColor Yellow }
function Write-Fail([string]$Text) { Write-Host "[X] $Text" -ForegroundColor Red }

function Write-TextFile([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, [Text.UTF8Encoding]::new($false))
}

function Write-TextFileBom([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, [Text.UTF8Encoding]::new($true))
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

function Ensure-Dir([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Copy-OneFile([string]$From, [string]$To) {
    [IO.File]::Copy($From, $To, $true)
    $attrs = [IO.File]::GetAttributes($To)
    if (($attrs -band [IO.FileAttributes]::ReadOnly) -ne 0) {
        [IO.File]::SetAttributes($To, ($attrs -bxor [IO.FileAttributes]::ReadOnly))
    }
    try {
        [IO.File]::SetLastWriteTime($To, [IO.File]::GetLastWriteTime($From))
    } catch {
    }
}

function Copy-Tree([string]$From, [string]$To) {
    Ensure-Dir $To
    $rootLength = (Resolve-Path -LiteralPath $From).Path.Length + 1
    Get-ChildItem -LiteralPath $From -Recurse -Force | ForEach-Object {
        $relative = $_.FullName.Substring($rootLength)
        $destPath = Join-Path $To $relative
        if ($_.PSIsContainer) {
            Ensure-Dir $destPath
        } else {
            Ensure-Dir (Split-Path -Parent $destPath)
            Copy-OneFile $_.FullName $destPath
        }
    }
}

function Test-Excluded([string]$Relative, [string[]]$ExcludeDir, [string[]]$ExcludePattern) {
    foreach ($excluded in $ExcludeDir) {
        if ($Relative -eq $excluded -or $Relative.StartsWith($excluded + '\')) {
            return $true
        }
    }
    $segments = $Relative.Split('\')
    for ($count = 1; $count -le $segments.Length; $count++) {
        $candidate = ($segments[0..($count - 1)] -join '\')
        foreach ($pattern in $ExcludePattern) {
            if ($candidate -like $pattern) {
                return $true
            }
        }
    }
    return $false
}

function Copy-TreeFiltered([string]$From, [string]$To,
                           [string[]]$ExcludeDir, [string[]]$ExcludePattern) {
    Ensure-Dir $To
    $sourceRoot = (Resolve-Path -LiteralPath $From).Path
    $rootLength = $sourceRoot.Length + 1
    Get-ChildItem -LiteralPath $From -Recurse -Force | ForEach-Object {
        $relative = $_.FullName.Substring($rootLength)
        if (Test-Excluded $relative $ExcludeDir $ExcludePattern) {
            return
        }
        $destPath = Join-Path $To $relative
        if ($_.PSIsContainer) {
            Ensure-Dir $destPath
        } else {
            Ensure-Dir (Split-Path -Parent $destPath)
            Copy-OneFile $_.FullName $destPath
        }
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

function Get-NumericVersion([string]$Version) {
    $value = $Version.Trim() -replace '^[vV]', ''
    $match = [regex]::Match($value, '^\d+(\.\d+){0,3}')
    if (-not $match.Success) { return '1.0.0.0' }
    $parts = $match.Value.Split('.')
    while ($parts.Count -lt 4) { $parts += '0' }
    return ($parts[0..3] -join '.')
}

# Locate ISCC.exe without requiring the caller to know the install path.
# Search order: explicit parameter, PATH, Inno Setup uninstall registry entries,
# then the standard Program Files locations.
function Find-IsccCompiler([string]$ExplicitPath) {
    if (-not [string]::IsNullOrWhiteSpace($ExplicitPath)) {
        return $ExplicitPath
    }
    foreach ($name in @('ISCC.exe', 'ISCC')) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($null -ne $command -and -not [string]::IsNullOrWhiteSpace($command.Source)) {
            return $command.Source
        }
    }
    $registryRoots = @(
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
    )
    foreach ($root in $registryRoots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $keys = Get-ChildItem -LiteralPath $root -ErrorAction SilentlyContinue
        foreach ($key in $keys) {
            $props = Get-ItemProperty -LiteralPath $key.PSPath -ErrorAction SilentlyContinue
            if ($null -eq $props -or $props.DisplayName -notlike 'Inno Setup*') {
                continue
            }
            $location = [string]$props.InstallLocation
            if ([string]::IsNullOrWhiteSpace($location)) { continue }
            $candidate = Join-Path $location 'ISCC.exe'
            if (Test-Path -LiteralPath $candidate) {
                return $candidate
            }
        }
    }
    foreach ($folder in @('ProgramFiles', 'ProgramFilesX86')) {
        $base = [Environment]::GetFolderPath($folder)
        if ([string]::IsNullOrWhiteSpace($base)) { continue }
        foreach ($version in @('Inno Setup 7', 'Inno Setup 6')) {
            $candidate = Join-Path $base (Join-Path $version 'ISCC.exe')
            if (Test-Path -LiteralPath $candidate) {
                return $candidate
            }
        }
    }
    $localBase = [Environment]::GetFolderPath('LocalApplicationData')
    if (-not [string]::IsNullOrWhiteSpace($localBase)) {
        foreach ($version in @('Inno Setup 7', 'Inno Setup 6')) {
            $candidate = Join-Path $localBase (Join-Path 'Programs' (Join-Path $version 'ISCC.exe'))
            if (Test-Path -LiteralPath $candidate) {
                return $candidate
            }
        }
    }
    return ''
}

# ------------------------------------------------------------
# rollback state
# ------------------------------------------------------------
$PrevBin = $null
$PrevZip = $null
$PrevExe = $null
$NewBin  = $null
$NewZip  = $null
$NewExe  = $null
function Invoke-Rollback {
    Write-Warn 'Rolling back...'
    foreach ($path in @($NewBin, $NewZip, $NewExe)) {
        if ($path -and (Test-Path -LiteralPath $path)) {
            Remove-Quiet $path
        }
    }
    foreach ($pair in @(
        @{ Old = $PrevBin; New = $NewBin },
        @{ Old = $PrevZip; New = $NewZip },
        @{ Old = $PrevExe; New = $NewExe }
    )) {
        if ($pair.Old -and (Test-Path -LiteralPath $pair.Old)) {
            if ($pair.New -and (Test-Path -LiteralPath $pair.New)) {
                Remove-Quiet $pair.New
            }
            Move-Item -LiteralPath $pair.Old -Destination $pair.New -ErrorAction Stop
            Write-Warn "Restored: $($pair.New)"
        }
    }
}

# ------------------------------------------------------------
# main
# ------------------------------------------------------------
Write-Host ''
Write-Host '============================================================'
Write-Host ' dlqq-llm-train - build release package'
Write-Host '============================================================'
Write-Host ''

try {
    # ---- 0. read version ----------------------------------
    if (-not (Test-Path -LiteralPath $VersionFile)) {
        throw "Version config not found: $VersionFile"
    }
    $versionData = Get-Content -LiteralPath $VersionFile -Raw | ConvertFrom-Json
    $ProjectName = [string]$versionData.project_name
    $Version = [string]$versionData.version
    if ([string]::IsNullOrWhiteSpace($ProjectName) -or
        [string]::IsNullOrWhiteSpace($Version)) {
        throw "project_name / version missing in: $VersionFile"
    }
    $ProjectName = $ProjectName.Trim()
    $Version = $Version.Trim()
    $Package = "$ProjectName-$Version"
    $InnoVersion = Get-NumericVersion $Version

    if ([string]::IsNullOrWhiteSpace($BuildScript)) {
        $BuildScript = Join-Path $ProjectDir 'script\compile_start\compile_start_exe.bat'
    }

    Write-Step "Project  : $ProjectName"
    Write-Step "Version  : $Version"
    Write-Step "Package  : $Package"

    # ---- 1. build launcher --------------------------------
    if ($SkipBuild) {
        Write-Warn 'Skipping the launcher build (-SkipBuild).'
    } else {
        if (-not (Test-Path -LiteralPath $BuildScript)) {
            throw "Launcher build script not found: $BuildScript"
        }
        Write-Step "Building the launcher: $BuildScript -ai"
        & $BuildScript -ai
        if ($LASTEXITCODE -ne 0) {
            throw "Launcher build failed with exit code $LASTEXITCODE."
        }
    }

    # ---- 2. validate inputs -------------------------------
    $JavaHome  = Join-Path $RuntimeDir 'java'
    $JlinkExe  = Join-Path $JavaHome 'bin\jlink.exe'
    $JmodsDir  = Join-Path $JavaHome 'jmods'
    $JarFile   = Join-Path $RuntimeDir 'dlqq_mcp_server.jar'
    $PyRuntime = Join-Path $RuntimeDir 'python'
    $LibsDir   = Join-Path $RuntimeDir 'libs'
    $ProjectLicense = Join-Path $ProjectDir 'LICENSE'
    $Notices = Join-Path $ProjectDir 'THIRD-PARTY-NOTICES.txt'
    $BundledLibsNotice = Join-Path $ProjectDir 'licenses\PYTHON-BUNDLED-LIBS.txt'
    $DemoModelDir = Join-Path $ProjectDir 'model\chat_demo'
    $DemoResDir = Join-Path $ProjectDir 'res\chat_demo'

    $required = @(
        @{ Path = $StartExe;       Name = '.runtime\start.exe (run compile_start first)' },
        @{ Path = $IconFile;       Name = 'script\compile_start\logo.ico' },
        @{ Path = $IconPng;        Name = 'script\compile_start\logo.png' },
        @{ Path = $JlinkExe;       Name = 'Java jlink.exe' },
        @{ Path = $JmodsDir;       Name = 'Java jmods' },
        @{ Path = $JarFile;        Name = 'dlqq_mcp_server.jar' },
        @{ Path = (Join-Path $PyRuntime 'python.exe'); Name = 'Python runtime' },
        @{ Path = $LibsDir;        Name = 'MCP dependency jars' },
        @{ Path = $ProjectLicense; Name = 'LICENSE' },
        @{ Path = $Notices;        Name = 'THIRD-PARTY-NOTICES.txt' },
        @{ Path = $BundledLibsNotice; Name = 'licenses\PYTHON-BUNDLED-LIBS.txt' },
        @{ Path = $DemoModelDir;   Name = 'model\chat_demo' },
        @{ Path = $DemoResDir;     Name = 'res\chat_demo' }
    )
    foreach ($item in $required) {
        if (-not (Test-Path -LiteralPath $item.Path)) {
            throw "Missing $($item.Name): $($item.Path)"
        }
    }
    Write-Ok 'All required inputs are present.'

    # ---- 3. prepare release directories -------------------
    $ReleaseDir = Join-Path $ReleaseBase $Package
    $NewBin = Join-Path $ReleaseDir 'bin'
    $NewZip = Join-Path $ReleaseDir 'zip'
    $NewExe = Join-Path $ReleaseDir 'exe'
    $Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $PrevBin = Join-Path $ReleaseDir "bin.old-$Stamp"
    $PrevZip = Join-Path $ReleaseDir "zip.old-$Stamp"
    $PrevExe = Join-Path $ReleaseDir "exe.old-$Stamp"

    Ensure-Dir $ReleaseDir
    foreach ($pair in @(
        @{ Live = $NewBin; Old = $PrevBin },
        @{ Live = $NewZip; Old = $PrevZip },
        @{ Live = $NewExe; Old = $PrevExe }
    )) {
        if (Test-Path -LiteralPath $pair.Live) {
            Write-Step "Renaming: $($pair.Live) -> $($pair.Old)"
            Move-Item -LiteralPath $pair.Live -Destination $pair.Old -ErrorAction Stop
        }
    }
    Ensure-Dir $NewBin
    Ensure-Dir $NewZip
    Ensure-Dir $NewExe
    Write-Ok 'Created bin / zip / exe.'

    # ---- 4. minimal JRE -----------------------------------
    $BinRuntime = Join-Path $NewBin '.runtime'
    Ensure-Dir $BinRuntime
    $BinJava = Join-Path $BinRuntime 'java'
    Write-Step "Generating the minimal JRE with jlink -> $BinJava"
    $jlinkArgs = @(
        '--module-path', $JmodsDir,
        '--add-modules', ($JreModules -join ','),
        '--output', $BinJava,
        '--strip-debug',
        '--no-man-pages',
        '--no-header-files',
        '--compress=zip-6'
    )
    & $JlinkExe @jlinkArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Warn 'jlink failed with compression, retrying without it...'
        Remove-Quiet $BinJava
        $jlinkArgs = @(
            '--module-path', $JmodsDir,
            '--add-modules', ($JreModules -join ','),
            '--output', $BinJava,
            '--strip-debug',
            '--no-man-pages',
            '--no-header-files'
        )
        & $JlinkExe @jlinkArgs
        if ($LASTEXITCODE -ne 0) {
            throw 'jlink failed. See the output above.'
        }
    }
    $jreStats = Get-DirStats $BinJava
    Write-Ok ("JRE built: {0} files, {1} MB." -f $jreStats.Count, $jreStats.MB)

    # ---- 5. Java license material -------------------------
    $SrcLegal = Join-Path $JavaHome 'legal'
    if (Test-Path -LiteralPath $SrcLegal) {
        Copy-Tree $SrcLegal (Join-Path $BinJava 'legal')
        Write-Ok 'Copied Java legal\.'
    } else {
        Write-Warn "No legal directory in the JDK: $SrcLegal"
    }
    $BaseLicense = Join-Path $SrcLegal 'java.base\LICENSE'
    if (Test-Path -LiteralPath $BaseLicense) {
        $javaLicense = @"
This Java runtime is a trimmed image generated with jlink from the JDK that
ships with this product (Microsoft Build of OpenJDK).

The complete license texts are under the legal\ directory:
  legal\java.base\LICENSE                  GNU General Public License v2
  legal\java.base\ASSEMBLY_EXCEPTION       Classpath exception
  legal\java.base\ADDITIONAL_LICENSE_INFO  Additional licensing information
  legal\<module>\...                       Per-module notices

The file legal\java.base\LICENSE is reproduced verbatim below.

--------------------------------------------------------------------------
$([IO.File]::ReadAllText($BaseLicense))
"@
        Write-TextFile (Join-Path $BinJava 'LICENSE') $javaLicense
        Write-Ok 'Added Java LICENSE.'
    } else {
        Write-Warn "No java.base LICENSE found: $BaseLicense"
    }

    # ---- 6. minimal Python runtime ------------------------
    $BinPython = Join-Path $BinRuntime 'python'
    Write-Step "Copying the Python runtime -> $BinPython"
    Copy-TreeFiltered $PyRuntime $BinPython $PythonExcludeDirs $PythonExcludePatterns

    # The release only ships the interpreter, pip/ensurepip and the MCP BLE
    # backend. Everything else in site-packages is a user-installed training
    # dependency (including transitive packages) and must not leak.
    $SitePackages = Join-Path $BinPython 'Lib\site-packages'
    if (Test-Path -LiteralPath $SitePackages) {
        $keepTop = @('pip', 'setuptools', 'pkg_resources', '_distutils_hack',
                     'bleak', 'typing_extensions', 'winrt')
        $keepDistPrefix = @('pip-', 'setuptools-', 'bleak-',
                            'typing_extensions-', 'winrt_')
        Get-ChildItem -LiteralPath $SitePackages -Force | ForEach-Object {
            $name = $_.Name
            $allowed = $false
            if ($_.PSIsContainer) {
                if ($name -match '\.dist-info$') {
                    $allowed = $false
                    foreach ($prefix in $keepDistPrefix) {
                        if ($name.StartsWith($prefix)) { $allowed = $true; break }
                    }
                } elseif ($name -in $keepTop -or $name -like 'winrt*') {
                    $allowed = $true
                }
            } elseif ($name -in @('typing_extensions.py',
                                   'distutils-precedence.pth')) {
                $allowed = $true
            }
            if (-not $allowed) {
                Remove-Quiet $_.FullName
            }
        }
    }

    # Hard guarantee: training dependencies installed into .runtime\python
    # must never leak into the release payload.
    foreach ($forbidden in @('torch', 'numpy', 'transformers')) {
        $forbiddenPath = Join-Path $SitePackages $forbidden
        if (Test-Path -LiteralPath $forbiddenPath) {
            throw "Release Python must not contain ${forbidden}: $forbiddenPath"
        }
    }
    $pyStats = Get-DirStats $BinPython
    Write-Ok ("Python copied: {0} files, {1} MB." -f $pyStats.Count, $pyStats.MB)

    $BinPyExe = Join-Path $BinPython 'python.exe'
    if (-not (Test-Path -LiteralPath $BinPyExe)) {
        throw "The trimmed Python runtime is broken, python.exe is missing: $BinPyExe"
    }
    $trimmedVersion = & $BinPyExe -B -c "import sys;print(sys.version.split()[0])" 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "The trimmed Python interpreter failed to start: $trimmedVersion"
    }
    $pyImports = & $BinPyExe -B -c "import pip, setuptools, bleak; print('ok')" 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "The trimmed Python runtime is missing pip/setuptools/bleak: $pyImports"
    }
    Write-Ok "Trimmed interpreter starts: Python $trimmedVersion"

    Get-ChildItem -LiteralPath $BinPython -Recurse -Directory -Filter '__pycache__' -Force -ErrorAction SilentlyContinue |
        ForEach-Object { Remove-Quiet $_.FullName }

    # ---- 7. Python license material -----------------------
    $PyLicenses = Join-Path $PyRuntime 'licenses'
    if (Test-Path -LiteralPath $PyLicenses) {
        Copy-Tree $PyLicenses (Join-Path $BinPython 'licenses')
        Write-Ok 'Copied Python licenses\.'
    }
    Ensure-Dir (Join-Path $BinPython 'licenses')
    [IO.File]::Copy($BundledLibsNotice, (Join-Path $BinPython 'licenses\PYTHON-BUNDLED-LIBS.txt'), $true)

    $PyLicenseFile = Join-Path $PyRuntime 'LICENSE.txt'
    if (Test-Path -LiteralPath $PyLicenseFile) {
        [IO.File]::Copy($PyLicenseFile, (Join-Path $BinPython 'LICENSE.txt'), $true)
    }

    # Collect licenses embedded in each installed distribution.
    $SitePackages = Join-Path $BinPython 'Lib\site-packages'
    if (Test-Path -LiteralPath $SitePackages) {
        Get-ChildItem -LiteralPath $SitePackages -Directory -Filter '*.dist-info' | ForEach-Object {
            $distInfo = $_
            $distName = $distInfo.Name -replace '-[^-]+\.dist-info$', ''
            $targets = @(
                (Join-Path $distInfo.FullName 'LICENSE'),
                (Join-Path $distInfo.FullName 'LICENSE.txt'),
                (Join-Path $distInfo.FullName 'LICENSE.md'),
                (Join-Path $distInfo.FullName 'COPYING'),
                (Join-Path $distInfo.FullName 'licenses')
            )
            foreach ($target in $targets) {
                if (Test-Path -LiteralPath $target) {
                    if ((Get-Item -LiteralPath $target).PSIsContainer) {
                        Copy-Tree $target (Join-Path $BinPython "licenses\$distName")
                    } else {
                        $extension = [IO.Path]::GetExtension($target)
                        [IO.File]::Copy($target, (Join-Path $BinPython "licenses\$distName-LICENSE$extension"), $true)
                    }
                }
            }
        }
    }
    Write-Ok 'Collected per-package licenses.'

    # ---- 8. dependency jars --------------------------------
    $BinLibs = Join-Path $BinRuntime 'libs'
    Write-Step "Copying the dependency jars -> $BinLibs"
    Copy-Tree $LibsDir $BinLibs
    $libStats = Get-DirStats $BinLibs
    Write-Ok ("Copied {0} jars ({1} MB)." -f $libStats.Count, $libStats.MB)

    # ---- 9. consolidated license texts --------------------
    $SrcLicenses = Join-Path $ProjectDir 'licenses'
    if (-not (Test-Path -LiteralPath $SrcLicenses)) {
        $SrcLicenses = Join-Path $RuntimeDir 'licenses'
    }
    if (-not (Test-Path -LiteralPath $SrcLicenses)) {
        throw "Consolidated license texts not found: $(Join-Path $ProjectDir 'licenses')"
    }
    Copy-Tree $SrcLicenses (Join-Path $NewBin 'licenses')
    Write-Ok 'Copied licenses\.'

    # ---- 10. jar, launcher, application files -------------
    Write-Step 'Copying launcher, MCP jar and application files...'
    [IO.File]::Copy($StartExe, (Join-Path $NewBin 'start.exe'), $true)
    [IO.File]::Copy($JarFile, (Join-Path $BinRuntime 'dlqq_mcp_server.jar'), $true)
    [IO.File]::Copy($IconFile, (Join-Path $BinRuntime 'logo.ico'), $true)
    [IO.File]::Copy($IconPng, (Join-Path $BinRuntime 'logo.png'), $true)

    Ensure-Dir (Join-Path $BinRuntime 'default_workspace')
    Copy-TreeFiltered (Join-Path $ProjectDir 'code') (Join-Path $NewBin 'code') @('__pycache__') @('*.pyc', '*.pyo')
    Copy-TreeFiltered (Join-Path $ProjectDir 'web') (Join-Path $NewBin 'web') @('__pycache__') @('*.pyc', '*.pyo')
    Copy-Tree (Join-Path $ProjectDir 'properties') (Join-Path $NewBin 'properties')
    # Ship the built-in chat_demo corpus and trained model so a fresh install
    # can run the demo without downloading corpus or weights.
    Copy-Tree $DemoModelDir (Join-Path $NewBin 'model\chat_demo')
    Copy-Tree $DemoResDir (Join-Path $NewBin 'res\chat_demo')

    # README files are repository documentation, not part of the installed
    # product; the release intentionally does not ship them.
    [IO.File]::Copy($ProjectLicense, (Join-Path $NewBin 'LICENSE'), $true)
    [IO.File]::Copy($Notices, (Join-Path $NewBin 'THIRD-PARTY-NOTICES.txt'), $true)
    Write-Ok 'Copied application files.'

    $binStats = Get-DirStats $NewBin
    Write-Host ''
    Write-Ok ("Payload ready: {0} files, {1} MB." -f $binStats.Count, $binStats.MB)

    # ---- 11. compressed archive ---------------------------
    $XzPath = Join-Path $NewZip "$Package-win-x86_64-bin.tar.xz"
    $ZipPath = Join-Path $NewZip "$Package-win-x86_64-bin.zip"
    if ($SkipZip) {
        Write-Warn 'Skipping the archive (-SkipZip).'
    } else {
        $TarExe = (Get-Command tar.exe -ErrorAction SilentlyContinue)
        if ($TarExe) {
            Write-Step "Creating the tar.xz archive -> $XzPath"
            if (Test-Path -LiteralPath $XzPath) { Remove-Item -LiteralPath $XzPath -Force }
            $StagePath = Join-Path $ReleaseDir $Package
            $renamed = $false
            try {
                Move-Item -LiteralPath $NewBin -Destination $StagePath -ErrorAction Stop
                $renamed = $true
                & $TarExe.Source -cJf $XzPath -C $ReleaseDir $Package
                if ($LASTEXITCODE -ne 0) {
                    throw "tar failed with exit code $LASTEXITCODE."
                }
            } finally {
                if ($renamed -and (Test-Path -LiteralPath $StagePath)) {
                    Move-Item -LiteralPath $StagePath -Destination $NewBin -ErrorAction Stop
                }
            }
            if (-not (Test-Path -LiteralPath $XzPath)) {
                throw "The archive was not produced: $XzPath"
            }
            $xzSize = [math]::Round((Get-Item -LiteralPath $XzPath).Length / 1MB, 1)
            Write-Ok "tar.xz created: $xzSize MB"
        } else {
            Write-Warn 'tar.exe is unavailable, falling back to zip.'
            Write-Step "Creating the zip -> $ZipPath"
            if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
            $binRootLength = (Resolve-Path -LiteralPath $NewBin).Path.Length + 1
            $archive = [IO.Compression.ZipFile]::Open($ZipPath, 'Create')
            try {
                Get-ChildItem -LiteralPath $NewBin -Recurse -File | ForEach-Object {
                    $relative = $_.FullName.Substring($binRootLength) -replace '\\', '/'
                    $entryName = "$Package/$relative"
                    [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                        $archive, $_.FullName, $entryName,
                        [IO.Compression.CompressionLevel]::Optimal)
                }
            } finally {
                $archive.Dispose()
            }
            $zipSize = [math]::Round((Get-Item -LiteralPath $ZipPath).Length / 1MB, 1)
            Write-Ok "Zip created: $zipSize MB"
        }
    }

    # ---- 12. installer ------------------------------------
    $InstallerPath = Join-Path $NewExe "$Package-win-x86_64-installer.exe"
    if ($SkipInstaller) {
        Write-Warn 'Skipping the installer (-SkipInstaller).'
    } else {
        $Iscc = Find-IsccCompiler $Iscc
        if ([string]::IsNullOrWhiteSpace($Iscc)) {
            throw 'Inno Setup compiler not found (PATH, uninstall registry, Program Files). Pass -Iscc <path>.'
        }
        if (-not (Test-Path -LiteralPath $Iscc)) {
            throw "Inno Setup compiler not found: $Iscc"
        }
        if (-not (Test-Path -LiteralPath $IconFile)) {
            throw "Icon file not found: $IconFile"
        }
        $LangDir = Join-Path (Split-Path -Parent $Iscc) 'Languages'
        $LangFile = Join-Path $LangDir 'ChineseSimplified.isl'
        if (-not (Test-Path -LiteralPath $LangFile)) {
            throw "Inno Setup language file not found: $LangFile"
        }

        Write-Step 'Generating the Inno Setup script...'
        Ensure-Dir $WorkDir
        $IssPath = Join-Path $WorkDir "$Package-installer.iss"
        $AppName = '鸫楼桥鹊AI大语言模型'
        $AppPublisher = '鸫楼桥鹊'
        $AppURL = 'https://www.donglouqiaoque.com'

        $issText = @"
; Generated by make_release_env.ps1 - do not edit by hand.
; Installer UI language: Simplified Chinese only.

#define MyAppName "$AppName"
#define MyAppExeName "start.exe"
#define MyAppVersion "$Version"
#define MyAppPublisher "$AppPublisher"
#define MyAppURL "$AppURL"
#define MyAppId "{{3F7D2A61-8B4E-4C7A-9D21-6E5A0B3C8F42}"
#define SrcDir "$NewBin"
#define OutDir "$NewExe"
#define OutBase "$Package-win-x86_64-installer"
#define IconFile "$IconFile"
#define LangDir "$LangDir"

[Languages]
Name: "chinesesimplified"; MessagesFile: "{#LangDir}\ChineseSimplified.isl"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
VersionInfoVersion=$InnoVersion
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} 安装程序
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion=$InnoVersion
DefaultDirName=D:\Soft\dlqq\dlt\{#MyAppVersion}
UsePreviousAppDir=no
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutDir}
OutputBaseFilename={#OutBase}
SetupIconFile={#IconFile}
UninstallDisplayName={#MyAppName} {#MyAppVersion}
UninstallDisplayIcon={app}\start.exe
Compression=lzma2/max
SolidCompression=yes
InternalCompressLevel=max
LZMANumBlockThreads=4
WizardStyle=modern
ShowLanguageDialog=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile={#SrcDir}\LICENSE

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\启动 {#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"; Comment: "启动 {#MyAppName}"
Name: "{group}\第三方许可清单"; Filename: "{app}\THIRD-PARTY-NOTICES.txt"
Name: "{group}\打开安装目录"; Filename: "{app}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: postinstall nowait skipifsilent
Filename: "{app}\THIRD-PARTY-NOTICES.txt"; Description: "查看第三方许可清单"; Flags: postinstall shellexec skipifsilent unchecked

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.runtime\python"
Type: filesandordirs; Name: "{app}\.runtime\java"
Type: filesandordirs; Name: "{app}\.runtime\libs"
Type: filesandordirs; Name: "{app}\code\__pycache__"
Type: filesandordirs; Name: "{app}\code\web\__pycache__"
Type: dirifempty; Name: "{app}\licenses"

[Code]
var
  KeepUserData: Boolean;

function InitializeUninstall(): Boolean;
var
  Answer: Integer;
begin
  Result := True;
  KeepUserData := True;

  Answer := TaskDialogMsgBox(
    '是否保留程序在运行期间生成的用户数据？',
    '  .cache              训练缓存、会话和附件' + #13#10 +
    '  model               本地模型权重' + #13#10 +
    '  res                 训练语料' + #13#10 +
    '  .runtime\default_workspace  Agent 工作区' + #13#10 + #13#10 +
    '选择「保留」保留数据（下次安装可直接沿用）。' + #13#10 +
    '选择「删除」连同数据一起删除。' + #13#10 +
    '选择「取消」放弃卸载。',
    mbConfirmation, MB_YESNOCANCEL, ['保留', '删除'], IDYES);

  if Answer = IDCANCEL then
  begin
    Result := False;
    Exit;
  end;

  KeepUserData := (Answer = IDYES);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataCache: String;
  DataModel: String;
  DataRes: String;
  DataWorkspace: String;
  DataRuntime: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataCache := ExpandConstant('{app}\.cache');
    DataModel := ExpandConstant('{app}\model');
    DataRes := ExpandConstant('{app}\res');
    DataWorkspace := ExpandConstant('{app}\.runtime\default_workspace');
    DataRuntime := ExpandConstant('{app}\.runtime');

    if KeepUserData then
    begin
      RemoveDir(DataCache);
      RemoveDir(DataModel);
      RemoveDir(DataRes);
      RemoveDir(DataWorkspace);
      RemoveDir(DataRuntime);
    end
    else
    begin
      DelTree(DataCache, True, True, True);
      DelTree(DataModel, True, True, True);
      DelTree(DataRes, True, True, True);
      DelTree(DataWorkspace, True, True, True);
      DelTree(DataRuntime, True, True, True);
    end;

    RemoveDir(ExpandConstant('{app}'));
  end;
end;
"@
        Write-TextFileBom $IssPath $issText
        Write-Ok "Inno Setup script: $IssPath"

        Write-Step 'Compiling the installer...'
        & $Iscc "/Q" $IssPath
        if ($LASTEXITCODE -ne 0) {
            throw "ISCC failed with exit code $LASTEXITCODE."
        }
        if (-not (Test-Path -LiteralPath $InstallerPath)) {
            throw "The installer was not produced: $InstallerPath"
        }
        $installerSize = [math]::Round((Get-Item -LiteralPath $InstallerPath).Length / 1MB, 1)
        Write-Ok "Installer created: $installerSize MB"
    }

    # ---- 13. finalize ------------------------------------
    Write-Step 'Finalizing the package...'
    foreach ($pair in @(
        @{ Live = $NewZip; Old = $PrevZip; Label = 'zip'; Skip = $SkipZip },
        @{ Live = $NewExe; Old = $PrevExe; Label = 'exe'; Skip = $SkipInstaller }
    )) {
        if ($pair.Skip) {
            if (Test-Path -LiteralPath $pair.Old) {
                if (Test-Path -LiteralPath $pair.Live) {
                    Remove-Quiet $pair.Live
                }
                Move-Item -LiteralPath $pair.Old -Destination $pair.Live -ErrorAction Stop
                Write-Warn "Kept the previous $($pair.Label): $($pair.Live)"
            }
        }
    }
    foreach ($old in @($PrevExe, $PrevZip, $PrevBin)) {
        if (Test-Path -LiteralPath $old) {
            Remove-Quiet $old
        }
    }
    Write-Ok 'Previous package cleaned up.'

    Write-Host ''
    Write-Host '============================================================'
    Write-Host ' Done.'
    Write-Host '============================================================'
    Write-Host " Release   : $ReleaseDir"
    Write-Host " Payload   : $NewBin ($($binStats.Count) files, $($binStats.MB) MB)"
    if (-not $SkipZip) {
        if (Test-Path -LiteralPath $XzPath) {
            Write-Host " Archive   : $XzPath"
        } else {
            Write-Host " Archive   : $ZipPath"
        }
    }
    if (-not $SkipInstaller) { Write-Host " Installer : $InstallerPath" }
    Write-Host ''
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
