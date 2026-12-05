@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem Build dist\KeepBreaker-portable (app + trimmed Python runtime + zip).
rem Run this on a PC that has Python 3 with tkinter.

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
    echo [build_portable] No usable Python 3 found.
    pause
    exit /b 9009
)

if /i "%PY%"=="py" (
    py -3 "%~dp0tools\make_portable.py" %*
) else (
    "%PY%" "%~dp0tools\make_portable.py" %*
)
set "CODE=%ERRORLEVEL%"
echo.
if not "%CODE%"=="0" echo [build_portable] FAILED with code %CODE%
pause
exit /b %CODE%
