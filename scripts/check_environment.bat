@echo off
rem Reports whether adb and scrcpy are installed and lists connected Android devices. Changes nothing.
setlocal
set "SCRIPT=%~dp0setup_remote_devices.ps1"
if not exist "%SCRIPT%" (
  echo setup_remote_devices.ps1 was not found next to this file.
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" -Check %*
set "RC=%ERRORLEVEL%"
echo.
pause
exit /b %RC%
