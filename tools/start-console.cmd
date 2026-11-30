@echo off
chcp 65001 >nul
setlocal
set "CONSOLE_DIR=%~dp0"
set "ROOT=%CONSOLE_DIR%.."
set "PY=%ROOT%\app-src\backend\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
title TestWorkbench Terminal Console
"%PY%" "%CONSOLE_DIR%workbench_console.py" %*
echo.
pause
endlocal
