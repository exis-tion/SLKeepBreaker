@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"

rem Same as the main GUI launcher but keeps a console so errors are visible.

set "PY="
if exist "%~dp0runtime\python.exe" set "PY=%~dp0runtime\python.exe"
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
if not defined PY (
    py -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=py"
)
if not defined PY if defined DSH_HOME if exist "%DSH_HOME%\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe" set "PY=%DSH_HOME%\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"

if not defined PY (
    echo [KeepBreaker] No usable Python 3 found.
    pause
    exit /b 9009
)

if /i "%PY%"=="py" (
    py -3 "%~dp0keep_fit_gui.py" %*
) else (
    "%PY%" "%~dp0keep_fit_gui.py" %*
)
echo.
echo [exit code %ERRORLEVEL%]
pause
exit /b %ERRORLEVEL%
