@echo off
setlocal
cd /d "%~dp0"
rem FoodVideoStudio desktop launcher: auto-check/install env, then open local web UI (ASCII only).

set "APP="
for %%F in ("%~dp0*.py") do (
    findstr /m /c:"FVS_DESKTOP_GUI" "%%~fF" >nul 2>nul && set "APP=%%~fF"
)
if not defined APP (
    echo ERROR: Desktop GUI script not found next to this .bat file.
    pause
    exit /b 1
)

set "PY_EXE="
set "PY_ARGS="
call :find_python
if defined PY_EXE goto :check_media

echo [Setup] Python 3.10+ not found. Trying to install Python automatically...
call :install_python
call :find_python
if defined PY_EXE goto :check_media

echo.
echo ERROR: Could not find or install Python 3.10+ automatically.
echo Please install Python 3.10 or newer from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" during installation,
echo then double-click this file again.
pause
exit /b 1

:check_media
if exist "%~dp0scripts\bootstrap_env.py" (
    "%PY_EXE%" %PY_ARGS% "%~dp0scripts\bootstrap_env.py"
)

"%PY_EXE%" %PY_ARGS% "%APP%"
exit /b %errorlevel%

:find_python
set "PY_EXE="
set "PY_ARGS="
rem 1) Python on PATH (reject Microsoft Store stub and Python <3.10)
where python >nul 2>nul
if not errorlevel 1 (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PY_EXE=python"
        exit /b 0
    )
)
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PY_EXE=py"
        set "PY_ARGS=-3"
        exit /b 0
    )
)
rem 2) WorkBuddy bundled Python (common install locations)
for %%D in ("D:\Program Files\WorkBuddy" "C:\Program Files\WorkBuddy" "%LOCALAPPDATA%\Programs\WorkBuddy") do (
    if exist "%%~D\versions" (
        for /d %%V in ("%%~D\versions\*") do (
            if exist "%%~V\resources\vendor\python\python.exe" (
                set "PY_EXE=%%~V\resources\vendor\python\python.exe"
                exit /b 0
            )
        )
    )
)
rem 3) Standard Python install directories (useful right after install before PATH refreshes)
for /d %%V in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
    if exist "%%~V\python.exe" (
        "%%~V\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
        if not errorlevel 1 (
            set "PY_EXE=%%~V\python.exe"
            exit /b 0
        )
    )
)
for /d %%V in ("C:\Program Files\Python3*" "D:\Program Files\Python3*") do (
    if exist "%%~V\python.exe" (
        "%%~V\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
        if not errorlevel 1 (
            set "PY_EXE=%%~V\python.exe"
            exit /b 0
        )
    )
)
exit /b 1

:install_python
rem Try winget first (built into Windows 10/11 App Installer)
where winget >nul 2>nul
if not errorlevel 1 (
    echo [Setup] Installing Python 3.12 via winget...
    winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements
    if not errorlevel 1 exit /b 0
)
rem Fallback: download official Python 3.12 per-user installer via PowerShell (no admin needed)
echo [Setup] Downloading official Python 3.12 installer...
set "PY_INST=%TEMP%\fvs_python_installer.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' -OutFile $env:PY_INST -UseBasicParsing; exit 0 } catch { exit 1 }"
if errorlevel 1 (
    echo [Setup] Failed to download Python installer.
    exit /b 1
)
echo [Setup] Installing Python 3.12 for current user...
"%PY_INST%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
set "INST_ERR=%errorlevel%"
del /q "%PY_INST%" >nul 2>nul
exit /b %INST_ERR%
