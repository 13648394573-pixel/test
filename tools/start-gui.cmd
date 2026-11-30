@echo off
rem Fallback launcher for the TestWorkbench desktop workbench (start-gui.vbs is preferred).
setlocal
set "GUI_DIR=%~dp0"
set "PY=%GUI_DIR%..\app-src\backend\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
start "TestWorkbench Server" /min "%PY%" "%GUI_DIR%workbench_gui_server.py"
endlocal
exit /b 0
