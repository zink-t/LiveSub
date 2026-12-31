@echo off
rem Opens the window of the installer. "install.bat update" only fetches the newest parsers for web sites.
setlocal
title LiveSub
if /i "%~1"=="update" goto update
if not exist "%~dp0installer\window.ps1" goto packed
start "" /min powershell -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File "%~dp0installer\window.ps1"
exit /b

:packed
rem Double-clicked inside the zip file: Windows has unpacked this file only.
powershell -NoProfile -WindowStyle Hidden -Command "Add-Type -AssemblyName PresentationFramework; [void][Windows.MessageBox]::Show([regex]::Unescape('\u8bf7\u5148\u5b8c\u6574\u89e3\u538b\u538b\u7f29\u5305\uff0c\u518d\u53cc\u51fb\u8fd0\u884c install.bat\u3002'), 'LiveSub')"
exit /b

:update
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" -Update
echo.
pause
