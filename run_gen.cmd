@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"

rem KeepBreaker CLI launcher.
rem Order: bundled runtime -> real python.exe on PATH -> py -3 -> DSH runtime.
rem The Microsoft Store "python" stub in WindowsApps is skipped on purpose.

set "PY_EXE="
if exist "%~dp0runtime\python.exe" set "PY_EXE=%~dp0runtime\python.exe"

if not defined PY_EXE (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        echo %%P | findstr /i "WindowsApps" >nul
        if errorlevel 1 (
            if not defined PY_EXE (
                "%%P" -c "import sys" >nul 2>nul
                if not errorlevel 1 set "PY_EXE=%%P"
            )
        )
    )
)
if not defined PY_EXE (
    py -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY_EXE=py"
)
if not defined PY_EXE if defined DSH_HOME if exist "%DSH_HOME%\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe" set "PY_EXE=%DSH_HOME%\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"

if not defined PY_EXE (
    echo [run_gen] No usable Python 3 found.
    echo Install Python 3.10+ or use the portable build in dist\KeepBreaker-portable\.
    echo Note: the Microsoft Store "python" stub in WindowsApps does not work.
    exit /b 9009
)

if /i "%PY_EXE%"=="py" (
    py -3 "%~dp0keep_fit_gen.py" %*
) else (
    "%PY_EXE%" "%~dp0keep_fit_gen.py" %*
)
exit /b %ERRORLEVEL%
