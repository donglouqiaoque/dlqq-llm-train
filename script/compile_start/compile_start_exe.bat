@echo off
setlocal EnableExtensions
chcp 65001 >nul

REM ============================================================
REM compile_start_exe.bat - build .runtime\start.exe
REM
REM Compiles script\compile_start\start.c with the bundled MinGW gcc and
REM embeds script\compile_start\logo.ico via windres.
REM
REM Usage:
REM   compile_start_exe.bat [-ai]
REM
REM   -ai (ai, --ai and /ai are also accepted) selects AI/automation
REM       mode: skips the final pause and passes -s (strip symbols).
REM
REM Output:
REM   .runtime\start.exe
REM
REM Toolchain:
REM   gcc / windres : .runtime\mingw64\bin   (self-contained runtime)
REM   .env\bin\mingw64 is a read-only sample used only to bootstrap .runtime.
REM
REM RULE: this file must stay ASCII-only.
REM ============================================================

set "HERE=%~dp0"
if "%HERE:~-1%"=="\" set "HERE=%HERE:~0,-1%"
for %%I in ("%HERE%\..\..") do set "PROJECT_DIR=%%~fI"

set "SCRIPT_DIR=%HERE%"
set "ENV_BIN=%PROJECT_DIR%\.env\bin"
set "RUNTIME_DIR=%PROJECT_DIR%\.runtime"
set "MINGW_BIN=%RUNTIME_DIR%\mingw64\bin"
set "SRC=%SCRIPT_DIR%\start.c"
set "RC=%SCRIPT_DIR%\start.rc"
set "RES=%SCRIPT_DIR%\start.res"
set "OUT=%RUNTIME_DIR%\start.exe"
set "ICON=%SCRIPT_DIR%\logo.ico"
set "ICON_PNG=%SCRIPT_DIR%\logo.png"

set "AI_MODE=0"
set "NOPAUSE=0"
:parse
if "%~1"=="" goto parsed
if /i "%~1"=="ai"   ( set "AI_MODE=1" & shift & goto parse )
if /i "%~1"=="-ai"  ( set "AI_MODE=1" & shift & goto parse )
if /i "%~1"=="--ai" ( set "AI_MODE=1" & shift & goto parse )
if /i "%~1"=="/ai"  ( set "AI_MODE=1" & shift & goto parse )
if /i "%~1"=="nopause"  ( set "NOPAUSE=1" & shift & goto parse )
if /i "%~1"=="-nopause" ( set "NOPAUSE=1" & shift & goto parse )
if /i "%~1"=="/nopause" ( set "NOPAUSE=1" & shift & goto parse )
shift & goto parse
:parsed
if "%AI_MODE%"=="1" set "NOPAUSE=1"

REM MinGW-w64 is part of the self-contained runtime.
REM When it is missing, bootstrap it once from the read-only sample in .env\bin.
set "GCC=%MINGW_BIN%\gcc.exe"
set "WINDRES=%MINGW_BIN%\windres.exe"
if not exist "%GCC%" (
    call :bootstrap_mingw
    if errorlevel 1 (
        call :do_pause
        exit /b 1
    )
)
if not exist "%GCC%" (
    echo [ERROR] gcc not found: "%GCC%"
    echo [ERROR] Expected the bundled MinGW-w64 under: "%MINGW_BIN%"
    echo [ERROR] Bootstrap source: "%ENV_BIN%\mingw64"
    call :do_pause
    exit /b 1
)
if not exist "%WINDRES%" (
    echo [ERROR] windres not found: "%WINDRES%"
    echo [ERROR] Expected the bundled MinGW-w64 under: "%MINGW_BIN%"
    echo [ERROR] Bootstrap source: "%ENV_BIN%\mingw64"
    call :do_pause
    exit /b 1
)
if not exist "%SRC%" (
    echo [ERROR] Source not found: "%SRC%"
    call :do_pause
    exit /b 1
)
if not exist "%ICON%" (
    echo [ERROR] Icon not found: "%ICON%"
    echo         The icon is embedded into the exe; restore it and retry.
    call :do_pause
    exit /b 1
)
if not exist "%ICON_PNG%" (
    echo [ERROR] Web icon not found: "%ICON_PNG%"
    echo         It is served as the site icon; restore it and retry.
    call :do_pause
    exit /b 1
)
if not exist "%RUNTIME_DIR%\" (
    echo [ERROR] Runtime directory not found: "%RUNTIME_DIR%"
    call :do_pause
    exit /b 1
)

echo [INFO] Project : "%PROJECT_DIR%"
echo [INFO] Source  : "%SRC%"
echo [INFO] Icon    : "%ICON%"
echo [INFO] Output  : "%OUT%"
echo.

echo [INFO] Compiling icon resource...
pushd "%SCRIPT_DIR%" >nul
windres "%RC%" -O coff -o "%RES%"
set "WINDRES_RC=%ERRORLEVEL%"
popd >nul
if not "%WINDRES_RC%"=="0" (
    echo [ERROR] windres failed.
    call :do_pause
    exit /b 1
)

set "STRIP_FLAG="
if "%AI_MODE%"=="1" set "STRIP_FLAG=-s"

echo [INFO] Compiling executable...
gcc "%SRC%" "%RES%" -o "%OUT%" -mwindows %STRIP_FLAG% -O2 -Wall -Wextra -static -static-libgcc -lshell32 -luser32 -lkernel32
if errorlevel 1 (
    echo [ERROR] gcc failed.
    del /q "%RES%" >nul 2>&1
    call :do_pause
    exit /b 1
)

del /q "%RES%" >nul 2>&1

if not exist "%OUT%" (
    echo [ERROR] Output was not produced: "%OUT%"
    call :do_pause
    exit /b 1
)

REM The WebUI serves /logo.ico from .runtime\logo.ico; keep the runtime copy
REM next to the compiled launcher even when the original logo was deleted.
copy /y "%ICON%" "%RUNTIME_DIR%\logo.ico" >nul
if errorlevel 1 (
    echo [ERROR] Failed to copy the icon to "%RUNTIME_DIR%\logo.ico"
    call :do_pause
    exit /b 1
)
copy /y "%ICON_PNG%" "%RUNTIME_DIR%\logo.png" >nul
if errorlevel 1 (
    echo [ERROR] Failed to copy the web icon to "%RUNTIME_DIR%\logo.png"
    call :do_pause
    exit /b 1
)

echo.
echo [INFO] ========================================
echo [INFO] Build completed
echo [INFO] ========================================
echo [INFO] EXE : "%OUT%"
for %%A in ("%OUT%") do echo [INFO] Size: %%~zA bytes
echo.

call :do_pause
endlocal
exit /b 0

:do_pause
if "%NOPAUSE%"=="0" pause
exit /b 0

REM ------------------------------------------------------------
REM bootstrap_mingw
REM   Copies MinGW-w64 from the read-only sample .env\bin into
REM   .runtime when the runtime copy is missing. .env is only a
REM   template and is never modified.
REM   Returns 0 on success, 1 when the sample is absent or the copy fails.
REM ------------------------------------------------------------
:bootstrap_mingw
setlocal EnableExtensions
set "SRC=%ENV_BIN%\mingw64"
set "DST=%RUNTIME_DIR%\mingw64"

if not exist "%SRC%\" (
    echo [ERROR] MinGW-w64 is missing from .runtime and the sample is absent.
    echo [ERROR] Expected the read-only sample at: "%SRC%"
    echo [ERROR] Restore .env\bin\mingw64 (or .env\zip) and retry.
    endlocal & exit /b 1
)

echo [INFO] Bootstrapping MinGW-w64: "%SRC%" -^> "%DST%"
if not exist "%DST%\" mkdir "%DST%" >nul 2>&1
robocopy "%SRC%" "%DST%" /E /NFL /NDL /NJH /NJS /NP /R:1 /W:1 >nul
if errorlevel 8 (
    echo [ERROR] Failed to copy MinGW-w64 into .runtime.
    endlocal & exit /b 1
)
echo [INFO] Bootstrapped MinGW-w64.
endlocal & exit /b 0
