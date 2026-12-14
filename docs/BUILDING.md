# Building Termora

## Windows (x64)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1                 # tests + build into dist\Termora
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -SkipTests
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -SkipRust       # Python engine only
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -DistPath dist_release -Zip -Installer
```

`build.ps1` now:

1. installs Python dependencies (requirements-dev.txt, which includes maturin);
2. **if `cargo` is available** (and `-SkipRust` is not given) runs `scripts\build_rust_engine.ps1`, which
   builds `termora-shell.exe` and the `termora_engine` wheel and installs the wheel into `venv\`;
   without cargo it prints a notice and builds the Python-engine-only variant;
3. runs the test suite, then PyInstaller with `Termora.spec`. The spec bundles `termora_engine`
   (hidden import) and copies `termora-shell(.exe)` next to `Termora(.exe)` when they exist;
4. smoke-tests the frozen build: `--self-test-pty`, **`--self-test-engines`** (a real session through
   each engine; a bundled engine that does not work fails the build), `--self-test-keyring`,
   `--self-test-plugins`.

The result needs no Rust or Python on the user's machine.

## Linux (x86_64; ARM64 on an ARM64 host)

```bash
scripts/build_rust_engine.sh     # optional: Rust engine + termora-shell into ./venv
scripts/build_linux.sh           # existing Linux build (PyInstaller uses Termora.spec, which picks the engine up)
```

The Linux build of the Rust engine has **not been verified** in this development environment
(Windows only, no WSL or Docker). The code paths are portable (portable-pty uses openpty,
termora-shell uses POSIX signals, the tests have Unix branches) and should be verified on a Linux
CI runner — see DEVELOPMENT_CHECKLIST.md. Cross-building ARM64 from x86_64 is possible with
`maturin build --zig --target aarch64-unknown-linux-gnu` but is not scripted or tested.

## Wheels and versions

* `termora_engine` is an **abi3** wheel (`cp310-abi3`): one wheel per OS/architecture works for every
  CPython ≥ 3.10.
* The app accepts engine versions `0.1.x` (`app/terminal/engine/rust_backend.py: COMPATIBLE`). Bump
  both together when the Python API of the extension changes incompatibly.
* Rust dependencies are locked in `rust_engine/Cargo.lock`.

## Licences

New Rust dependencies (portable-pty, alacritty_terminal, vte, PyO3, russh, ring, tokio, thiserror and
their dependencies) are MIT / Apache-2.0 / ISC style licences. Add them to THIRD_PARTY_NOTICES.md
before the first release that ships the engine (`cargo about` or `cargo license` can list them).
