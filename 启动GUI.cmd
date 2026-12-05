@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"

rem KeepBreaker GUI launcher (portable friendly).
rem Order: bundled runtime -> real pythonw on PATH -> pyw -> real python -> DSH runtime.

set "PYW="
set "PY="

if exist "%~dp0runtime\pythonw.exe" set "PYW=%~dp0runtime\pythonw.exe"
if exist "%~dp0runtime\python.exe" set "PY=%~dp0runtime\python.exe"

if not defined PYW (
    for /f "delims=" %%P in ('where pythonw 2^>nul') do (
        echo %%P | findstr /i "WindowsApps" >nul
        if errorlevel 1 (
            if not defined PYW (
                "%%P" -c "import sys" >nul 2>nul
                if not errorlevel 1 set "PYW=%%P"
            )
        )
    )
)
if not defined PY (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        echo %%P | findstr /i "WindowsApps" >nul
        if errorlevel 1 (
            if not defined PY (
                "%%P" -c "import sys" >nul 2>nul
                if not errorlevel 1 set "PY=%%P"
            )
        )
    )
)
if not defined PYW if defined PY set "PYW=%PY%"
if not defined PYW (
    pyw -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PYW=pyw"
)
if not defined PYW if defined DSH_HOME if exist "%DSH_HOME%\dsh-runtimes\dsh-primary-runtime\dependencies\python\pythonw.exe" set "PYW=%DSH_HOME%\dsh-runtimes\dsh-primary-runtime\dependencies\python\pythonw.exe"

if defined PYW (
    if /i "%PYW%"=="pyw" (
        start "" pyw -3 "%~dp0keep_fit_gui.py"
    ) else (
        start "" "%PYW%" "%~dp0keep_fit_gui.py"
    )
    exit /b 0
)

echo [KeepBreaker] No usable Python 3 found.
echo.
echo   1. Install Python 3.10+ from https://www.python.org/downloads/
echo      (tick "Add python.exe to PATH")
echo   2. Or use the portable build in dist\KeepBreaker-portable\
echo      (it already contains a Python runtime).
echo.
pause
exit /b 9009
