<#
.SYNOPSIS
  Builds Termora's optional native terminal engine (Windows x64).

  * termora_engine  - the PyO3 extension (abi3 wheel, CPython >= 3.10), built with maturin and
                      installed into venv\ so the app and PyInstaller pick it up
  * termora-shell   - the Termora Shell executable (rust_engine\target\release\termora-shell.exe)

  Needs the stable Rust toolchain (rustup, MSVC target) and the "Desktop development with C++"
  build tools. Users of a packaged Termora build do NOT need Rust: both are bundled.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\build_rust_engine.ps1
  powershell -ExecutionPolicy Bypass -File scripts\build_rust_engine.ps1 -Test        # + cargo test
  powershell -ExecutionPolicy Bypass -File scripts\build_rust_engine.ps1 -NoSsh       # leave out native SSH
  powershell -ExecutionPolicy Bypass -File scripts\build_rust_engine.ps1 -NoInstall   # only build the wheel
#>
param([switch]$Test, [switch]$NoSsh, [switch]$NoInstall)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Engine = Join-Path $Root "rust_engine"
$Py = Join-Path $Root "venv\Scripts\python.exe"
$WheelDir = Join-Path $Root "build\rust_wheels"

if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    throw "cargo not found. Install Rust from https://rustup.rs (stable, x86_64-pc-windows-msvc)."
}
if (-not (Test-Path $Py)) { throw "venv not found: run scripts\build.ps1 once (or create venv\) first." }
& $Py -m pip install --disable-pip-version-check -q "maturin>=1.7,<2"
if ($LASTEXITCODE -ne 0) { throw "Could not install maturin" }

Push-Location $Engine
try {
    if ($Test) {
        Write-Host "cargo test (terminal-core, termora-shell, terminal-ssh)..." -ForegroundColor Cyan
        cargo test --release -p terminal-core -p termora-shell -p terminal-ssh
        if ($LASTEXITCODE -ne 0) { throw "Rust tests failed" }
    }
    Write-Host "Building termora-shell..." -ForegroundColor Cyan
    cargo build --release -p termora-shell
    if ($LASTEXITCODE -ne 0) { throw "termora-shell build failed" }

    Write-Host "Building the termora_engine wheel..." -ForegroundColor Cyan
    if (Test-Path $WheelDir) { Remove-Item $WheelDir -Recurse -Force }
    $features = @()
    if ($NoSsh) { $features = @("--no-default-features") }
    & $Py -m maturin build --release -m crates\python-bindings\Cargo.toml -o $WheelDir @features
    if ($LASTEXITCODE -ne 0) { throw "maturin build failed" }
} finally {
    Pop-Location
}

$wheel = Get-ChildItem $WheelDir -Filter "termora_engine-*.whl" | Select-Object -First 1
if (-not $wheel) { throw "No wheel produced in $WheelDir" }
Write-Host "Wheel: $($wheel.FullName)" -ForegroundColor Green

if (-not $NoInstall) {
    & $Py -m pip install --disable-pip-version-check -q --force-reinstall --no-deps $wheel.FullName
    if ($LASTEXITCODE -ne 0) {
        throw "Installing the wheel failed. If Termora is running from source (python main.py), close it: Windows locks the loaded termora_engine.pyd."
    }
    & $Py -c "import termora_engine as t; print('termora_engine', t.__version__, t.health_check())"
    if ($LASTEXITCODE -ne 0) { throw "The installed extension does not import" }
}
Write-Host "Done. termora-shell: $Engine\target\release\termora-shell.exe" -ForegroundColor Green
