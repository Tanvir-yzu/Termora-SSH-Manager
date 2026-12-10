@echo off
rem Installs what Termora's Remote Devices feature needs: Android SDK Platform Tools (adb) and scrcpy.
rem Existing installations are reused. Uses winget when available, otherwise the official archives.
rem Termora itself needs no extra Python packages for this feature.
rem   install_dependencies.bat            install missing tools
rem   install_dependencies.bat -AddToPath also put them on your user PATH
setlocal
set "SCRIPT=%~dp0setup_remote_devices.ps1"
if not exist "%SCRIPT%" (
  echo setup_remote_devices.ps1 was not found next to this file.
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*
set "RC=%ERRORLEVEL%"
echo.
pause
exit /b %RC%
