@echo off
setlocal
set "signals_project=%~dp0.."
if exist "%signals_project%\.venv\Scripts\python.exe" (
  "%signals_project%\.venv\Scripts\python.exe" "%~dp0signals_gui.py" %*
) else (
  py -3 "%~dp0signals_gui.py" %*
)
