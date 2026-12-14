#!/usr/bin/env bash
# Builds Termora's optional native terminal engine on Linux (x86_64, or aarch64 natively).
#
#   termora_engine  the PyO3 extension (abi3 wheel, CPython >= 3.10) -> installed into ./venv
#   termora-shell   rust_engine/target/release/termora-shell
#
# Needs stable Rust (rustup) and a C toolchain (build-essential). Packaged builds bundle both
# artefacts, so end users never need Rust.
#
# Usage: scripts/build_rust_engine.sh [--test] [--no-ssh] [--no-install]
#
# Cross-building aarch64 from x86_64 is possible with maturin's --zig option
# (pip install ziglang; rustup target add aarch64-unknown-linux-gnu) but is not part of this
# script: build on an ARM64 machine (or CI runner) instead, which is what was verified.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENGINE="$ROOT/rust_engine"
PY="$ROOT/venv/bin/python"
WHEELS="$ROOT/build/rust_wheels"
TEST=0; NOSSH=0; NOINSTALL=0
for a in "$@"; do
  case "$a" in
    --test) TEST=1 ;;
    --no-ssh) NOSSH=1 ;;
    --no-install) NOINSTALL=1 ;;
    *) echo "unknown option $a" >&2; exit 2 ;;
  esac
done
command -v cargo >/dev/null || { echo "cargo not found: install Rust from https://rustup.rs" >&2; exit 1; }
[ -x "$PY" ] || { echo "venv not found: run scripts/build_linux.sh once first" >&2; exit 1; }
"$PY" -m pip install --disable-pip-version-check -q "maturin>=1.7,<2"

cd "$ENGINE"
if [ "$TEST" = 1 ]; then
  cargo test --release -p terminal-core -p termora-shell -p terminal-ssh
fi
cargo build --release -p termora-shell
rm -rf "$WHEELS"
FEATURES=()
[ "$NOSSH" = 1 ] && FEATURES=(--no-default-features)
"$PY" -m maturin build --release -m crates/python-bindings/Cargo.toml -o "$WHEELS" "${FEATURES[@]}"
WHEEL="$(ls "$WHEELS"/termora_engine-*.whl | head -n1)"
echo "Wheel: $WHEEL"
if [ "$NOINSTALL" = 0 ]; then
  "$PY" -m pip install --disable-pip-version-check -q --force-reinstall --no-deps "$WHEEL"
  "$PY" -c "import termora_engine as t; print('termora_engine', t.__version__, t.health_check())"
fi
echo "Done. termora-shell: $ENGINE/target/release/termora-shell"
