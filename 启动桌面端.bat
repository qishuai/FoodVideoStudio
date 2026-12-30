@echo off
setlocal
cd /d "%~dp0"
rem FoodVideoStudio desktop launcher: local web UI (ASCII only on purpose).
set "APP="
for %%F in ("%~dp0*.py") do (
    findstr /m /c:"FVS_DESKTOP_GUI" "%%~fF" >nul 2>nul && set "APP=%%~fF"
)
if not defined APP (
    echo ERROR: Desktop GUI script not found next to this .bat file.
    pause
    exit /b 1
)
rem 1) Python on PATH (reject Microsoft Store stub and Python <3.10)
where python >nul 2>nul
if not errorlevel 1 (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
    if not errorlevel 1 (python "%APP%" & exit /b 0)
)
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
    if not errorlevel 1 (py -3 "%APP%" & exit /b 0)
)
rem 2) WorkBuddy bundled Python (common install locations)
for %%D in ("D:\Program Files\WorkBuddy" "C:\Program Files\WorkBuddy" "%LOCALAPPDATA%\Programs\WorkBuddy") do (
    for /d %%V in ("%%~D\versions\*") do (
        if exist "%%~V\resources\vendor\python\python.exe" ("%%~V\resources\vendor\python\python.exe" "%APP%" & exit /b 0)
    )
)
echo ERROR: Python was not found on this computer.
echo Please install Python 3.10 or newer from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" during installation,
echo then double-click this file again.
pause
exit /b 1
