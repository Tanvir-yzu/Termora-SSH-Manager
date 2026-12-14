# Rust engine – developer setup

End users of a packaged build need nothing: the engine (`termora_engine` extension and
`termora-shell`) is bundled. These steps are for running Termora **from source** with the Rust engine.

## Requirements

| | Windows 10/11 x64 | Linux x86_64 / ARM64 |
|---|---|---|
| Rust | stable via [rustup](https://rustup.rs), target `x86_64-pc-windows-msvc` | stable via rustup |
| C toolchain | Visual Studio Build Tools ("Desktop development with C++") | `build-essential` (gcc, make) |
| Python | the project venv (CPython 3.10+; the project uses 3.12) | same |
| maturin | installed by the build script (`maturin>=1.7,<2`, also in requirements-dev.txt) | same |

No CMake, NASM or Docker is needed (the SSH crypto uses `ring`, not aws-lc-rs).

## Build and install into the venv

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_rust_engine.ps1          # Windows
```
```bash
scripts/build_rust_engine.sh                                                     # Linux
```

Options: `-Test` / `--test` (run `cargo test` first), `-NoSsh` / `--no-ssh` (leave out the native SSH
client), `-NoInstall` / `--no-install` (only build the wheel into `build/rust_wheels/`).

For quick iteration inside `rust_engine/crates/python-bindings`: `maturin develop --release`
(installs an editable build into the active venv).

**Windows locks a loaded extension.** If Termora is running from source (`python main.py`), close it
before reinstalling the engine, otherwise pip reports that the module is in use.

## Check

```
venv\Scripts\python.exe -c "import termora_engine as t; print(t.__version__, t.health_check())"
venv\Scripts\python.exe main.py --self-test-engines      # exit 0 = both engines work; logs\engine_self_test.txt
```

In the app: Settings → Terminal shows both engines as *Healthy*; new panes show **Rust** in their header.

## Without Rust

Nothing breaks: the Rust card shows *Unavailable* with the reason, Auto mode uses Python, and Termora
Shell is not offered. `TERMORA_DISABLE_RUST_ENGINE=1` simulates this with the engine installed.
