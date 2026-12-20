<#
.SYNOPSIS
  Builds the Windows 64-bit distribution of Termora SSH Manager into dist\Termora.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\build.ps1            # tests + build
  powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -SkipTests
#>
param([switch]$SkipTests, [switch]$Zip, [switch]$Installer, [switch]$SkipRust, [string]$DistPath = "dist")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$target = Join-Path (Join-Path $Root $DistPath) "Termora"
$running = Get-Process -Name Termora, termora-askpass, OpenSSHManager, osm-askpass -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($target + "\", [StringComparison]::OrdinalIgnoreCase) }
if ($running) {
    throw "Termora is running from $target (PID $($running.Id -join ', ')). Close it first, or build elsewhere with -DistPath dist_staging."
}

$Py = Join-Path $Root "venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    Write-Host "Creating virtual environment (Python 3.12)..." -ForegroundColor Cyan
    py -3.12 -m venv venv
    if ($LASTEXITCODE -ne 0) { throw "Python 3.12 not found. Install it from python.org." }
}
& $Py -m pip install --disable-pip-version-check -q -r requirements-dev.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }

& $Py scripts\make_assets.py
if ($LASTEXITCODE -ne 0) { throw "Asset generation failed" }

# Optional native terminal engine: built and installed into venv\ when Rust is available.
if (-not $SkipRust -and (Get-Command cargo -ErrorAction SilentlyContinue)) {
    Write-Host "Building the Rust terminal engine..." -ForegroundColor Cyan
    & powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "build_rust_engine.ps1")
    if ($LASTEXITCODE -ne 0) { throw "Rust engine build failed (use -SkipRust to build without it)" }
} elseif (-not $SkipRust) {
    Write-Host "cargo not found: building WITHOUT the Rust terminal engine (Python engine only)." -ForegroundColor Yellow
}

if (-not $SkipTests) {
    Write-Host "Running test suite..." -ForegroundColor Cyan
    & $Py -m pytest tests -q -p no:cacheprovider
    if ($LASTEXITCODE -ne 0) { throw "Tests failed - aborting build" }
}

Write-Host "Building with PyInstaller..." -ForegroundColor Cyan
& $Py -m PyInstaller --noconfirm --clean --distpath $DistPath Termora.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$Dist = $target
# License terms and third-party notices (LGPL: PySide6/Qt, pyte) must ship with every build.
Copy-Item LICENSE, THIRD_PARTY_NOTICES.md -Destination $Dist -Force
Copy-Item README.md, docs\INSTALL.md, docs\TROUBLESHOOTING.md, docs\PLUGINS.md -Destination $Dist -Force -ErrorAction SilentlyContinue
# Remote Devices: setup scripts (adb / scrcpy) and their documentation ship next to Termora.exe.
$toolsOut = Join-Path $Dist "tools"
New-Item -ItemType Directory -Force -Path $toolsOut | Out-Null
Copy-Item scripts\setup_remote_devices.ps1, scripts\install_dependencies.bat, scripts\check_environment.bat -Destination $toolsOut -Force
$rdDocs = Join-Path $Dist "docs\remote_devices"
New-Item -ItemType Directory -Force -Path $rdDocs | Out-Null
Copy-Item docs\remote_devices\*.md -Destination $rdDocs -Force

Write-Host "Smoke-testing the packaged application..." -ForegroundColor Cyan
$env:OSM_DATA_DIR = Join-Path $env:TEMP "osm_build_smoke"
$p = Start-Process -FilePath (Join-Path $Dist "Termora.exe") -ArgumentList "--smoke-test" -PassThru -Wait
if ($p.ExitCode -ne 0) { Remove-Item Env:\OSM_DATA_DIR; throw "Packaged smoke test failed with exit code $($p.ExitCode)" }

Write-Host "Checking the terminal (ConPTY) inside the packaged application..." -ForegroundColor Cyan
foreach ($exe in "OpenConsole.exe", "winpty-agent.exe") {
    if (-not (Test-Path (Join-Path $Dist "_internal\winpty\$exe"))) { throw "Missing _internal\winpty\$exe - terminals would not work" }
}
$p = Start-Process -FilePath (Join-Path $Dist "Termora.exe") -ArgumentList "--self-test-pty" -PassThru -Wait
if ($p.ExitCode -ne 0) { Remove-Item Env:\OSM_DATA_DIR; throw "Packaged PTY self-test failed with exit code $($p.ExitCode) (see logs\pty_self_test.txt)" }

Write-Host "Checking Windows Credential Manager access inside the packaged application..." -ForegroundColor Cyan
$p = Start-Process -FilePath (Join-Path $Dist "Termora.exe") -ArgumentList "--self-test-engines" -PassThru -Wait
if ($p.ExitCode -ne 0) { Remove-Item Env:\OSM_DATA_DIR; throw "Packaged terminal engine self-test failed with exit code $($p.ExitCode) (see logs\engine_self_test.txt)" }
$p = Start-Process -FilePath (Join-Path $Dist "Termora.exe") -ArgumentList "--self-test-keyring" -PassThru -Wait
if ($p.ExitCode -ne 0) { Remove-Item Env:\OSM_DATA_DIR; throw "Packaged credential self-test failed with exit code $($p.ExitCode) (see logs\keyring_self_test.txt)" }

Write-Host "Checking the plugin host (bundled Broadcast plugin over authenticated JSON-RPC)..." -ForegroundColor Cyan
if (-not (Test-Path (Join-Path $Dist "termora-plugin-host.exe"))) { Remove-Item Env:\OSM_DATA_DIR; throw "termora-plugin-host.exe is missing" }
$p = Start-Process -FilePath (Join-Path $Dist "Termora.exe") -ArgumentList "--self-test-plugins" -PassThru -Wait
$pluginLog = Join-Path $env:OSM_DATA_DIR "logs\plugins_self_test.txt"
Remove-Item Env:\OSM_DATA_DIR
if ($p.ExitCode -ne 0) { if (Test-Path $pluginLog) { Get-Content $pluginLog }; throw "Packaged plugin self-test failed with exit code $($p.ExitCode)" }

$Version = & $Py -c "import config; print(config.APP_VERSION)"
if ($Zip) {
    $zipPath = Join-Path (Join-Path $Root $DistPath) "Termora-$Version-win64.zip"
    if (Test-Path $zipPath) { Remove-Item $zipPath }
    Compress-Archive -Path $Dist -DestinationPath $zipPath
    Write-Host "Created $zipPath" -ForegroundColor Green
}
if ($Installer) {
    $iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
              "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $iscc) { throw "Inno Setup 6 not found. Install it with: winget install JRSoftware.InnoSetup" }
    & $iscc /Q "/DDistDir=$Dist" "/DOutDir=$(Join-Path $Root $DistPath)" installer\Termora.iss
    if ($LASTEXITCODE -ne 0) { throw "Installer compilation failed" }
    Write-Host "Created $(Join-Path (Join-Path $Root $DistPath) "Termora-Setup-$Version.exe")" -ForegroundColor Green
}
Write-Host "Build complete: $Dist" -ForegroundColor Green
