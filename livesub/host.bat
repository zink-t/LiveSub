@echo off
rem Chrome runs this file when the extension asks for the player's backend.
cd /d "%~dp0.."
set "PY=%CD%\data\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%USERPROFILE%\.livesub\venv\Scripts\python.exe"
"%PY%" -m livesub.host
