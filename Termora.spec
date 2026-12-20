# PyInstaller spec: builds dist/Termora/ with three executables sharing one runtime.
#   Termora(.exe)          - the windowed application (Termora SSH Manager)
#   termora-askpass(.exe)  - tiny console helper used as SSH_ASKPASS (reads the system credential store)
#   termora-plugin-host(.exe) - runs one plugin per process (started by Termora, JSON-RPC over loopback)
# Build with:  scripts\build.ps1 (Windows) or scripts/build_linux.sh (Linux)
#              (or: pyinstaller --noconfirm Termora.spec)
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"

root = Path(SPECPATH)
excludes = [
    "tkinter", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtQuick", "PySide6.QtQml", "PySide6.Qt3DCore", "PySide6.QtPdf",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtBluetooth", "PySide6.QtPositioning",
    "PySide6.QtSql", "PySide6.QtTest", "PyQt5", "PyQt6", "paramiko", "pytest", "pytestqt", "matplotlib",
    "scipy", "IPython", "pyqtgraph.opengl", "OpenGL",
]

if WINDOWS:
    import winpty

    # pywinpty's ConPTY (conpty.dll) needs its console host OpenConsole.exe next to it, and the
    # legacy backend needs winpty-agent.exe. PyInstaller only collects the DLLs automatically;
    # without these executables every PTY child is killed at start (exit 0xC000013A).
    winpty_dir = Path(winpty.__file__).parent
    pty_binaries = [(str(winpty_dir / exe), "winpty") for exe in ("OpenConsole.exe", "winpty-agent.exe")
                    if (winpty_dir / exe).is_file()]
    assert len(pty_binaries) == 2, f"pywinpty helper executables missing in {winpty_dir}"
    pty_imports = ["winpty"]
    keyring_imports = ["keyring.backends.Windows"]
else:
    pty_binaries = []
    pty_imports = ["ptyprocess"]
    keyring_imports = ["keyring.backends.SecretService", "keyring.backends.kwallet", "keyring.backends.libsecret"]

# Optional native terminal engine (scripts/build_rust_engine.ps1 / .sh). Bundled when present; a build
# without it is valid and uses the Python engine (Settings -> Terminal shows it as unavailable).
engine_imports, engine_binaries = [], []
try:
    import termora_engine  # noqa: F401
    engine_imports = ["termora_engine"]
except ImportError:
    print("NOTE: termora_engine is not installed - building without the Rust terminal engine")
shell_exe = root / "rust_engine" / "target" / "release" / ("termora-shell.exe" if WINDOWS else "termora-shell")
if shell_exe.is_file():
    engine_binaries = [(str(shell_exe), ".")]          # next to Termora(.exe): profiles.termora_shell_executable()
else:
    print("NOTE: termora-shell is not built - Termora Shell will not be offered")

app_a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=pty_binaries + engine_binaries,
    datas=[(str(root / "resources"), "resources")],
    hiddenimports=keyring_imports + pty_imports + engine_imports,
    excludes=excludes,
    noarchive=False,
)
askpass_a = Analysis(
    [str(root / "askpass_main.py")],
    pathex=[str(root)],
    hiddenimports=keyring_imports,
    excludes=excludes + ["PySide6", "shiboken6", "numpy", "pyqtgraph", "pyte", "winpty", "ptyprocess"],
)

# termora-plugin-host: runs ONE plugin per process (see app/plugins). Plugins can only use the Python standard
# library modules bundled here (documented in docs/PLUGINS.md) plus the termora_plugin API.
plugin_stdlib = [
    "json", "re", "time", "datetime", "threading", "textwrap", "collections", "dataclasses", "typing",
    "itertools", "functools", "math", "random", "statistics", "string", "pathlib", "csv", "base64", "hashlib",
    "hmac", "uuid", "decimal", "fractions", "html", "html.parser", "urllib.parse", "urllib.request", "http.client",
    "ssl", "socket", "shlex", "difflib", "pprint", "zipfile", "gzip", "io", "struct", "enum", "contextlib",
    "queue", "logging", "traceback", "importlib.util", "ipaddress", "calendar", "zoneinfo", "secrets",
]
plugin_a = Analysis(
    [str(root / "plugin_host_main.py")],
    pathex=[str(root)],
    hiddenimports=["app.plugins.host.sdk", "app.plugins.host.runtime", "app.plugins.rpc"] + plugin_stdlib,
    excludes=excludes + ["PySide6", "shiboken6", "numpy", "pyqtgraph", "pyte", "winpty", "ptyprocess", "keyring"],
)

app_pyz = PYZ(app_a.pure)
askpass_pyz = PYZ(askpass_a.pure)
plugin_pyz = PYZ(plugin_a.pure)

windows_only = {}
if WINDOWS:
    import runpy
    version = runpy.run_path(str(root / "config.py"))["APP_VERSION"]
    file_tuple = (*map(int, version.split(".")), 0)
    template = (root / "scripts" / "version_info.txt").read_text(encoding="utf-8")
    version_file = Path(workpath) / "termora_version.txt"
    version_file.write_text(template.format(version=version, file_tuple=file_tuple), encoding="utf-8")
    windows_only = {"icon": str(root / "resources" / "icons" / "app.ico"), "version": str(version_file)}
app_exe = EXE(
    app_pyz, app_a.scripts, [], exclude_binaries=True, name="Termora",
    console=False, upx=False, **windows_only,
)
askpass_exe = EXE(
    askpass_pyz, askpass_a.scripts, [], exclude_binaries=True, name="termora-askpass",
    console=True, upx=False, **({"icon": windows_only["icon"]} if WINDOWS else {}),
)

# console=True so plugin print() works; Termora starts it with CREATE_NO_WINDOW and captures the output.
plugin_exe = EXE(
    plugin_pyz, plugin_a.scripts, [], exclude_binaries=True, name="termora-plugin-host",
    console=True, upx=False, **({"icon": windows_only["icon"]} if WINDOWS else {}),
)

coll = COLLECT(
    app_exe, app_a.binaries, app_a.datas,
    askpass_exe, askpass_a.binaries, askpass_a.datas,
    plugin_exe, plugin_a.binaries, plugin_a.datas,
    strip=False, upx=False, name="Termora",
)
