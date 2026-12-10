<#
.SYNOPSIS
  Installs and checks the tools Termora's Remote Devices feature needs: Android SDK Platform Tools (adb)
  and scrcpy. Existing installations are detected and reused; nothing is installed twice.

.DESCRIPTION
  Detection order (same as Termora): PATH, Android SDK (ANDROID_HOME / ANDROID_SDK_ROOT /
  %LOCALAPPDATA%\Android\Sdk), winget, Scoop, Chocolatey, and Termora's tools folder
  (%LOCALAPPDATA%\Termora\tools).

  Installation uses winget (Google.PlatformTools, Genymobile.scrcpy). Without winget, the official
  archives are downloaded from Google (platform-tools) and GitHub (scrcpy releases) into the Termora
  tools folder. Nothing is installed system-wide and administrator rights are not needed.

.PARAMETER Check
  Only report what is installed; change nothing.
.PARAMETER NoScrcpy
  Skip scrcpy (screen mirroring).
.PARAMETER AddToPath
  Add the tools folder(s) to the *user* PATH (only folders not already on it).
.PARAMETER Portable
  Do not use winget; download the official archives into %LOCALAPPDATA%\Termora\tools.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\setup_remote_devices.ps1
  powershell -ExecutionPolicy Bypass -File scripts\setup_remote_devices.ps1 -Check
#>
param([switch]$Check, [switch]$NoScrcpy, [switch]$AddToPath, [switch]$Portable)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Tools = Join-Path $env:LOCALAPPDATA "Termora\tools"

function Write-Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Write-Ok($text) { Write-Host "  [ok] $text" -ForegroundColor Green }
function Write-Warn2($text) { Write-Host "  [!]  $text" -ForegroundColor Yellow }
function Write-Bad($text) { Write-Host "  [x]  $text" -ForegroundColor Red }

function Find-Tool([string]$Name) {
    $cmd = Get-Command "$Name.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    $local = $env:LOCALAPPDATA
    $candidates = @()
    if ($Name -eq "adb") {
        foreach ($sdk in @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT, (Join-Path $local "Android\Sdk"))) {
            if ($sdk) { $candidates += (Join-Path $sdk "platform-tools\adb.exe") }
        }
        $candidates += (Join-Path $Tools "platform-tools\adb.exe")
    }
    $candidates += (Join-Path $local "Microsoft\WinGet\Links\$Name.exe")
    $wingetPkgs = Join-Path $local "Microsoft\WinGet\Packages"
    if (Test-Path $wingetPkgs) {
        $pattern = if ($Name -eq "adb") { "Google.PlatformTools*" } else { "Genymobile.scrcpy*" }
        $candidates += Get-ChildItem $wingetPkgs -Directory -Filter $pattern -ErrorAction SilentlyContinue |
            ForEach-Object { Get-ChildItem $_.FullName -Recurse -Filter "$Name.exe" -ErrorAction SilentlyContinue } |
            Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
    }
    $candidates += (Join-Path $env:USERPROFILE "scoop\shims\$Name.exe")
    $candidates += (Join-Path $env:ProgramData "chocolatey\bin\$Name.exe")
    if (Test-Path $Tools) {
        $candidates += Get-ChildItem $Tools -Directory -Filter "scrcpy*" -ErrorAction SilentlyContinue |
            ForEach-Object { Join-Path $_.FullName "$Name.exe" }
    }
    foreach ($c in $candidates) { if ($c -and (Test-Path $c -PathType Leaf)) { return $c } }
    return $null
}

function Show-Version([string]$Name, [string]$Path) {
    try {
        if ($Name -eq "adb") { $v = ((& $Path version 2>$null | Select-String "^Version ") -replace "^Version ", "") }
        else { $v = (& $Path --version 2>$null | Select-Object -First 1) }
        Write-Ok "$Name found: $Path ($v)"
    } catch { Write-Warn2 "$Name found at $Path but could not be run: $_" }
}

function Test-Winget { return [bool](Get-Command winget.exe -ErrorAction SilentlyContinue) }

function Install-WithWinget([string]$Id) {
    Write-Step "Installing $Id with winget"
    winget install --id $Id -e --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -ne 0) { throw "winget could not install $Id (exit code $LASTEXITCODE)" }
}

function Install-PlatformToolsPortable {
    Write-Step "Downloading Android SDK Platform Tools from Google"
    New-Item -ItemType Directory -Force -Path $Tools | Out-Null
    $zip = Join-Path $env:TEMP "platform-tools-latest-windows.zip"
    Invoke-WebRequest "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" -OutFile $zip
    if (Test-Path (Join-Path $Tools "platform-tools")) { Remove-Item (Join-Path $Tools "platform-tools") -Recurse -Force }
    Expand-Archive $zip -DestinationPath $Tools -Force
    Remove-Item $zip -Force
    # Google signs adb.exe; warn loudly if the downloaded copy does not carry a valid signature.
    $sig = Get-AuthenticodeSignature (Join-Path $Tools "platform-tools\adb.exe")
    if ($sig.Status -eq "Valid") { Write-Ok "adb.exe signature: $($sig.SignerCertificate.Subject)" }
    else { Write-Warn2 "adb.exe signature could not be verified ($($sig.Status)). Delete $Tools\platform-tools if unsure." }
}

function Install-ScrcpyPortable {
    Write-Step "Downloading the latest scrcpy release from GitHub"
    New-Item -ItemType Directory -Force -Path $Tools | Out-Null
    $rel = Invoke-RestMethod "https://api.github.com/repos/Genymobile/scrcpy/releases/latest" -Headers @{ "User-Agent" = "Termora-setup" }
    $asset = $rel.assets | Where-Object { $_.name -like "scrcpy-win64-*.zip" } | Select-Object -First 1
    if (-not $asset) { throw "No Windows 64-bit scrcpy archive found in the latest release." }
    $zip = Join-Path $env:TEMP $asset.name
    Invoke-WebRequest $asset.browser_download_url -OutFile $zip
    Get-ChildItem $Tools -Directory -Filter "scrcpy*" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
    Expand-Archive $zip -DestinationPath $Tools -Force
    Remove-Item $zip -Force
}

function Add-UserPath([string]$Folder) {
    $current = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @($current -split ";" | Where-Object { $_ })
    if ($parts -contains $Folder) { Write-Ok "Already on PATH: $Folder"; return }
    [Environment]::SetEnvironmentVariable("Path", (($parts + $Folder) -join ";"), "User")
    Write-Ok "Added to your user PATH: $Folder (open a new terminal to use it)"
}

# ------------------------------------------------------------------------------------------------ main
Write-Host ""
Write-Host "Termora - Remote Devices setup" -ForegroundColor White
Write-Host "------------------------------"
$adb = Find-Tool "adb"
$scrcpy = if ($NoScrcpy) { $null } else { Find-Tool "scrcpy" }

Write-Step "Checking installed tools"
if ($adb) { Show-Version "adb" $adb } else { Write-Bad "adb (Android SDK Platform Tools) not found" }
if (-not $NoScrcpy) { if ($scrcpy) { Show-Version "scrcpy" $scrcpy } else { Write-Bad "scrcpy not found" } }

if (-not $Check) {
    $useWinget = (Test-Winget) -and (-not $Portable)
    if (-not $adb) {
        if ($useWinget) { Install-WithWinget "Google.PlatformTools" } else { Install-PlatformToolsPortable }
        $adb = Find-Tool "adb"
        if ($adb) { Show-Version "adb" $adb } else { Write-Bad "adb is still not found after installation." }
    }
    if (-not $NoScrcpy -and -not $scrcpy) {
        if ($useWinget) { Install-WithWinget "Genymobile.scrcpy" } else { Install-ScrcpyPortable }
        $scrcpy = Find-Tool "scrcpy"
        if ($scrcpy) { Show-Version "scrcpy" $scrcpy } else { Write-Bad "scrcpy is still not found after installation." }
    }
    if ($AddToPath) {
        if ($adb) { Add-UserPath (Split-Path $adb -Parent) }
        if ($scrcpy) { Add-UserPath (Split-Path $scrcpy -Parent) }
    }
}

if ($adb) {
    Write-Step "Starting the ADB server and listing devices"
    & $adb start-server 2>&1 | Out-Null
    & $adb devices -l
}

Write-Host ""
Write-Step "Connecting a phone"
Write-Host "  USB:   Settings > About phone > tap 'Build number' 7 times > Developer options >"
Write-Host "         'USB debugging' on. Plug in the cable and accept 'Allow USB debugging?'."
Write-Host "         Pixel phones use the built-in Windows driver. Samsung, Xiaomi, OnePlus and others"
Write-Host "         may need their OEM USB driver: https://developer.android.com/studio/run/oem-usb"
Write-Host "  Wi-Fi: Developer options > 'Wireless debugging' (Android 11+). In Termora:"
Write-Host "         Remote Devices > Connect Wi-Fi > Pair with code."
Write-Host ""
if ($adb -and ($scrcpy -or $NoScrcpy)) { Write-Ok "Ready. In Termora open Remote Devices (Settings > Remote Devices > Re-check)."; exit 0 }
if ($Check) { Write-Warn2 "Some tools are missing. Run without -Check to install them."; exit 1 }
exit 1
