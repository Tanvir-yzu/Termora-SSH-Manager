#!/usr/bin/env bash
# Builds the Linux x86_64 distribution of Termora SSH Manager.
#
#   scripts/build_linux.sh               tests + build  -> dist/Termora/ and dist/Termora-<ver>-x86_64.AppImage
#   scripts/build_linux.sh --skip-tests  build only
#
# Needs: Python 3.12, and on Debian/Ubuntu the Qt runtime libraries:
#   sudo apt install libegl1 libgl1 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 \
#                    libxcb-shape0 libxcb-xinerama0 libxcb-randr0 libxcb-render-util0 libxcb-image0 \
#                    libdbus-1-3 libfontconfig1 openssh-client file
set -euo pipefail

SKIP_TESTS=0
for arg in "$@"; do
    case "$arg" in
        --skip-tests) SKIP_TESTS=1 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-python3}"
VERSION="$("$PY" -c 'import config; print(config.APP_VERSION)')"
DIST="$ROOT/dist"
APP="$DIST/Termora"

echo "== Termora $VERSION for Linux =="
"$PY" -m pip install --disable-pip-version-check -q -r requirements-dev.txt

if [ "$SKIP_TESTS" -eq 0 ]; then
    echo "== Running test suite =="
    QT_QPA_PLATFORM=offscreen "$PY" -m pytest tests -q -p no:cacheprovider
fi

echo "== Building with PyInstaller =="
"$PY" -m PyInstaller --noconfirm --clean --distpath "$DIST" Termora.spec

echo "== Self-tests of the packaged app =="
export OSM_DATA_DIR="$(mktemp -d)"
QT_QPA_PLATFORM=offscreen "$APP/Termora" --smoke-test || { echo "smoke test failed" >&2; exit 1; }
"$APP/Termora" --self-test-pty || { echo "PTY self-test failed" >&2; cat "$OSM_DATA_DIR/logs/pty_self_test.txt" || true; exit 1; }
[ -x "$APP/termora-plugin-host" ] || { echo "termora-plugin-host is missing" >&2; exit 1; }
QT_QPA_PLATFORM=offscreen "$APP/Termora" --self-test-plugins || { echo "plugin self-test failed" >&2; cat "$OSM_DATA_DIR/logs/plugins_self_test.txt" || true; exit 1; }
# The credential test needs a running desktop keyring (GNOME Keyring / KWallet).
#   TERMORA_KEYRING_TEST=required (default) | optional (only warn) | skip
case "${TERMORA_KEYRING_TEST:-required}" in
    skip) ;;
    *)
        if ! "$APP/Termora" --self-test-keyring; then
            cat "$OSM_DATA_DIR/logs/keyring_self_test.txt" 2>/dev/null || true
            if [ "${TERMORA_KEYRING_TEST:-required}" = "optional" ]; then
                echo "WARNING: keyring self-test failed (no usable keyring in this environment)" >&2
            else
                echo "keyring self-test failed" >&2; exit 1
            fi
        fi ;;
esac
rm -rf "$OSM_DATA_DIR"
unset OSM_DATA_DIR

# License terms and third-party notices (LGPL: PySide6/Qt, pyte) must ship with every build.
install -m 644 LICENSE THIRD_PARTY_NOTICES.md "$APP/"

echo "== Packaging tar.gz =="
tar -C "$DIST" -czf "$DIST/Termora-$VERSION-linux-x86_64.tar.gz" Termora

echo "== Packaging AppImage =="
APPDIR="$DIST/Termora.AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/lib/termora" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp -a "$APP/." "$APPDIR/usr/lib/termora/"
install -m 755 packaging/linux/AppRun "$APPDIR/AppRun"
install -m 644 packaging/linux/termora.desktop "$APPDIR/termora.desktop"
install -m 644 packaging/linux/termora.desktop "$APPDIR/usr/share/applications/termora.desktop"
install -m 644 resources/icons/app.png "$APPDIR/termora.png"
install -m 644 resources/icons/app.png "$APPDIR/usr/share/icons/hicolor/256x256/apps/termora.png"
ln -sf termora.png "$APPDIR/.DirIcon"

# appimagetool is pinned to a release and checked against its SHA-256, so a changed or tampered
# download stops the build instead of producing an AppImage. To upgrade, change both values.
APPIMAGETOOL_VERSION="1.9.1"
APPIMAGETOOL_SHA256="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
TOOL="$DIST/appimagetool-$APPIMAGETOOL_VERSION-x86_64.AppImage"
if [ ! -x "$TOOL" ]; then
    curl -fsSL -o "$TOOL.part" \
        "https://github.com/AppImage/appimagetool/releases/download/$APPIMAGETOOL_VERSION/appimagetool-x86_64.AppImage"
    echo "$APPIMAGETOOL_SHA256  $TOOL.part" | sha256sum -c - || { rm -f "$TOOL.part"; echo "appimagetool checksum mismatch" >&2; exit 1; }
    mv "$TOOL.part" "$TOOL"
    chmod +x "$TOOL"
fi
# --appimage-extract-and-run: works where FUSE is unavailable (containers, CI runners)
ARCH=x86_64 "$TOOL" --appimage-extract-and-run --no-appstream "$APPDIR" "$DIST/Termora-$VERSION-x86_64.AppImage"

echo
echo "Done:"
ls -lh "$DIST"/Termora-"$VERSION"-*
