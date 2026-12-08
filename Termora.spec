# PyInstaller spec: builds dist/Termora/ with two executables sharing one runtime.
#   Termora(.exe)          - the windowed application (Termora SSH Manager)
#   termora-askpass(.exe)  - tiny console helper used as SSH_ASKPASS (reads the system credential store)
# Build with:  scripts\build.ps1 (Windows) or scripts/build_linux.sh (Linux)
#              (or: pyinstaller --noconfirm Termora.spec)
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"

root = Path(SPECPATH)
excludes = [
    "tkinter", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtQuick", "PySide6.QtQml", "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtPdf",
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

app_a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=pty_binaries,
    datas=[(str(root / "resources"), "resources")],
    hiddenimports=keyring_imports + pty_imports,
    excludes=excludes,
    noarchive=False,
)
askpass_a = Analysis(
    [str(root / "askpass_main.py")],
    pathex=[str(root)],
    hiddenimports=keyring_imports,
    excludes=excludes + ["PySide6", "shiboken6", "numpy", "pyqtgraph", "pyte", "winpty", "ptyprocess"],
)

app_pyz = PYZ(app_a.pure)
askpass_pyz = PYZ(askpass_a.pure)

windows_only = ({"icon": str(root / "resources" / "icons" / "app.ico"),
                 "version": str(root / "scripts" / "version_info.txt")} if WINDOWS else {})
app_exe = EXE(
    app_pyz, app_a.scripts, [], exclude_binaries=True, name="Termora",
    console=False, upx=False, **windows_only,
)
askpass_exe = EXE(
    askpass_pyz, askpass_a.scripts, [], exclude_binaries=True, name="termora-askpass",
    console=True, upx=False, **({"icon": windows_only["icon"]} if WINDOWS else {}),
)

coll = COLLECT(
    app_exe, app_a.binaries, app_a.datas,
    askpass_exe, askpass_a.binaries, askpass_a.datas,
    strip=False, upx=False, name="Termora",
)
