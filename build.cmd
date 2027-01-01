@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Time Manager - local build

REM ------------------------------------------------------------------ options
set "USE_VENV="
set "RUN_TESTS="
set "CLEAN="
for %%a in (%*) do (
    if /i "%%~a"=="--venv"  set "USE_VENV=1"
    if /i "%%~a"=="--test"  set "RUN_TESTS=1"
    if /i "%%~a"=="--clean" set "CLEAN=--clean"
    if /i "%%~a"=="--help" goto usage
    if /i "%%~a"=="-h"     goto usage
)

echo.
echo  ============================================
echo   Time Manager - build on this computer
echo  ============================================
echo.
echo  This makes the portable app from the source in this folder:
echo     dist\TimeManager\TimeManagerTray.exe
echo     dist\TimeManager-v^<version^>-windows-portable.zip
echo.
echo  It writes only to build\ and dist\ inside this folder. The installed
echo  app and your data in %%APPDATA%%\TimeManager are not touched.
echo.

REM ------------------------------------------------------------ 1. interpreter
REM Uses the Python already on this machine. A virtual environment is only
REM created when --venv is given, for a machine whose packages clash.
set "PY="
if defined TM_PYTHON call :probe "%TM_PYTHON%"
call :probe "C:\Python314\python.exe"
call :probe "C:\Python313\python.exe"
call :probe "C:\Python312\python.exe"
call :probe "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
call :probe "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
call :probe "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
call :probe_launcher 3.14
call :probe_launcher 3.13
call :probe_launcher 3.12
call :probe_path

if not defined PY (
    echo [X] No Python 3.12 or newer found on this computer.
    echo.
    echo     Install it from https://www.python.org/downloads/ and tick
    echo     "Add python.exe to PATH" during the installation. Then run this
    echo     file again. Nothing was changed.
    echo.
    pause
    exit /b 1
)

"%PY%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [X] The Python found is older than 3.12: "%PY%"
    echo     Install Python 3.12 or newer and run this file again.
    echo.
    pause
    exit /b 1
)

set "PYVER="
"%PY%" -c "import sys; print(sys.version.split()[0])" > "%TEMP%\tm-pyver.txt" 2>nul
if exist "%TEMP%\tm-pyver.txt" set /p PYVER=<"%TEMP%\tm-pyver.txt"
del "%TEMP%\tm-pyver.txt" >nul 2>&1
echo  Python %PYVER%  ^(%PY%^)

REM -------------------------------------------------------- 2. optional venv
if not defined USE_VENV goto check_toolchain
if exist ".build-venv\Scripts\python.exe" (
    echo  [--venv] reusing .build-venv
) else (
    echo  [--venv] creating .build-venv - this takes about a minute ...
    "%PY%" -m venv .build-venv
    if errorlevel 1 (
        echo [X] Could not create .build-venv. Nothing was built.
        echo.
        pause
        exit /b 1
    )
)
set "PY=%CD%\.build-venv\Scripts\python.exe"

REM ------------------------------------------------------- 3. the toolchain
REM Checked, not assumed: the app's packages and PyInstaller 6.10+ have to
REM import before the build starts. When they do, there is no pip step at all.
:check_toolchain
"%PY%" -c "import PySide6, psutil, websockets, win32api, PyInstaller; from PyInstaller import __version__ as v; p=v.split('.'); raise SystemExit(0 if (int(p[0]), int(p[1])) >= (6, 10) else 1)" >nul 2>&1
if errorlevel 1 goto install_missing
"%PY%" -c "import PySide6, PyInstaller; print('   PySide6 ' + PySide6.__version__ + ' - PyInstaller ' + PyInstaller.__version__)"
goto toolchain_ok

:install_missing
echo.
echo  This Python is missing something the build needs. pip adds only what is
echo  missing; the packages already there are left alone.
echo.
echo  How long it takes depends on what is missing: PyInstaller alone is
echo  quick, but if PySide6 is among it that download is about 200 MB and
echo  takes a few minutes. It happens once per Python - every build after this
echo  one goes straight to the build. The window is not stuck while it runs,
echo  pip prints its progress.
echo.
"%PY%" -m pip install --upgrade pip >nul 2>&1
"%PY%" -m pip install -r requirements.txt -r requirements-build.txt
if errorlevel 1 (
    echo.
    echo [X] Installing the missing packages failed - see the messages above.
    echo     Nothing was built. Check the internet connection and run this
    echo     file again, or run it with --venv to build in a clean environment.
    echo.
    pause
    exit /b 1
)
"%PY%" -c "import PySide6, psutil, websockets, win32api, PyInstaller; from PyInstaller import __version__ as v; p=v.split('.'); raise SystemExit(0 if (int(p[0]), int(p[1])) >= (6, 10) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [X] The packages still do not import after installing them. Nothing
    echo     was built. Run this file with --venv to build in a clean
    echo     environment instead.
    echo.
    pause
    exit /b 1
)
:toolchain_ok

if not defined RUN_TESTS goto version
"%PY%" -c "import pytest" >nul 2>&1
if not errorlevel 1 goto run_tests
echo  [--test] installing pytest ...
"%PY%" -m pip install -r requirements-dev.txt
if errorlevel 1 (
    echo [X] Could not install pytest. Nothing was built.
    echo.
    pause
    exit /b 1
)
:run_tests
echo.
echo  [--test] running the test suite before the build ...
"%PY%" -m pytest -q
if errorlevel 1 (
    echo.
    echo [X] Tests failed - nothing was built. The output above says what
    echo     broke. Run this file without --test to build anyway.
    echo.
    pause
    exit /b 1
)

REM ------------------------------------------------------------- 4. version
:version
set "VER="
"%PY%" -c "from app import __version__; print(__version__)" > "%TEMP%\tm-ver.txt" 2>nul
if exist "%TEMP%\tm-ver.txt" set /p VER=<"%TEMP%\tm-ver.txt"
del "%TEMP%\tm-ver.txt" >nul 2>&1
if not defined VER (
    echo [X] Could not read the version from app\__init__.py. Nothing was built.
    echo.
    pause
    exit /b 1
)

REM --------------------------------------------------------------- 5. build
echo.
echo  Building Time Manager %VER% ...
echo.
"%PY%" -m PyInstaller time-manager.spec --noconfirm %CLEAN%
if errorlevel 1 (
    echo.
    echo [X] PyInstaller failed - the messages above say where. Nothing was
    echo     zipped, and the installed app is untouched.
    echo     If it is a package clash, run this file with --venv.
    echo     If it is a stale cache, run it with --clean.
    echo.
    pause
    exit /b 1
)
if not exist "dist\TimeManager\TimeManagerTray.exe" (
    echo [X] PyInstaller reported success but dist\TimeManager\TimeManagerTray.exe
    echo     is not there. Nothing was zipped.
    echo.
    pause
    exit /b 1
)

REM ---------------------------------------------------------- 6. portable zip
copy /y "scripts\Start Time Manager.vbs" "dist\TimeManager\" >nul
if not exist "build" mkdir "build"
> "build\version.ini" echo [app]
>> "build\version.ini" echo version=%VER%
set "ZIP=dist\TimeManager-v%VER%-windows-portable.zip"
if exist "%ZIP%" del "%ZIP%" >nul 2>&1
echo.
echo  Zipping dist\TimeManager into %ZIP% ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path 'dist\TimeManager\*' -DestinationPath '%ZIP%' -Force"
if errorlevel 1 (
    echo [X] Zipping failed. The built app is still in dist\TimeManager\ - the
    echo     zip is only the shareable copy of it.
    echo.
    pause
    exit /b 1
)

echo.
echo  ============================================
echo   Build finished - Time Manager %VER%
echo  ============================================
echo   Python used:    %PYVER%  ^(%PY%^)
echo.
echo   Run it:         %CD%\dist\TimeManager\TimeManagerTray.exe
echo   Shareable zip:  %CD%\%ZIP%
echo.
echo   build\ is PyInstaller's scratch folder - never run an exe from there.
echo   This is a local build only: no release and no version.json, so the
echo   update card in the installed app does not see it.
echo   Nothing in %%APPDATA%%\TimeManager was read or written.
echo.
echo   Version %VER% comes from app\__init__.py. Change it there before
echo   building when the new build needs its own number - two builds of the
echo   same version write the same zip name, and the second one replaces it.
echo.
pause
exit /b 0

REM ------------------------------------------------------------------ helpers
:probe
if defined PY goto :eof
if not exist "%~1" goto :eof
"%~1" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if errorlevel 1 goto :eof
set "PY=%~1"
goto :eof

:probe_launcher
if defined PY goto :eof
py -%1 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if errorlevel 1 goto :eof
py -%1 -c "import sys; print(sys.executable)" > "%TEMP%\tm-pyexe.txt" 2>nul
call :read_exe
goto :eof

:probe_path
if defined PY goto :eof
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if errorlevel 1 goto :eof
python -c "import sys; print(sys.executable)" > "%TEMP%\tm-pyexe.txt" 2>nul
call :read_exe
goto :eof

:read_exe
set "PYEXE="
if exist "%TEMP%\tm-pyexe.txt" set /p PYEXE=<"%TEMP%\tm-pyexe.txt"
del "%TEMP%\tm-pyexe.txt" >nul 2>&1
if defined PYEXE set "PY=%PYEXE%"
set "PYEXE="
goto :eof

:usage
echo.
echo  build.cmd - build the portable Time Manager on this computer.
echo.
echo    build.cmd            build with the Python already installed here
echo    build.cmd --test     run the test suite first (several minutes more)
echo    build.cmd --clean    ignore PyInstaller's cache and build from scratch
echo    build.cmd --venv     build in .build-venv if this Python's packages clash
echo.
echo  Output: dist\TimeManager\ and dist\TimeManager-v^<version^>-windows-portable.zip
echo.
pause
exit /b 0
