# PyInstaller spec: builds dist/Termora/ with two executables sharing one runtime.
#   Termora.exe          - the windowed application (Termora SSH Manager)
#   termora-askpass.exe  - tiny console helper used as SSH_ASKPASS (reads Windows Credential Manager)
# Build with:  scripts\build.ps1   (or: pyinstaller --noconfirm Termora.spec)
from pathlib import Path

root = Path(SPECPATH)
excludes = [
    "tkinter", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtQuick", "PySide6.QtQml", "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtPdf",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtBluetooth", "PySide6.QtPositioning",
    "PySide6.QtSql", "PySide6.QtTest", "PyQt5", "PyQt6", "paramiko", "pytest", "pytestqt", "matplotlib",
    "scipy", "IPython",
]

import winpty

# pywinpty's ConPTY (conpty.dll) needs its console host OpenConsole.exe next to it, and the
# legacy backend needs winpty-agent.exe. PyInstaller only collects the DLLs automatically;
# without these executables every PTY child is killed at start (exit 0xC000013A).
winpty_dir = Path(winpty.__file__).parent
winpty_helpers = [(str(winpty_dir / exe), "winpty") for exe in ("OpenConsole.exe", "winpty-agent.exe")
                  if (winpty_dir / exe).is_file()]
assert len(winpty_helpers) == 2, f"pywinpty helper executables missing in {winpty_dir}"

app_a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=winpty_helpers,
    datas=[(str(root / "resources"), "resources")],
    hiddenimports=["keyring.backends.Windows", "winpty"],
    excludes=excludes,
    noarchive=False,
)
askpass_a = Analysis(
    [str(root / "askpass_main.py")],
    pathex=[str(root)],
    hiddenimports=["keyring.backends.Windows"],
    excludes=excludes + ["PySide6", "shiboken6", "numpy", "pyqtgraph", "pyte", "winpty"],
)

app_pyz = PYZ(app_a.pure)
askpass_pyz = PYZ(askpass_a.pure)

app_exe = EXE(
    app_pyz, app_a.scripts, [], exclude_binaries=True, name="Termora",
    console=False, icon=str(root / "resources" / "icons" / "app.ico"),
    version=str(root / "scripts" / "version_info.txt"), upx=False,
)
askpass_exe = EXE(
    askpass_pyz, askpass_a.scripts, [], exclude_binaries=True, name="termora-askpass",
    console=True, icon=str(root / "resources" / "icons" / "app.ico"), upx=False,
)

coll = COLLECT(
    app_exe, app_a.binaries, app_a.datas,
    askpass_exe, askpass_a.binaries, askpass_a.datas,
    strip=False, upx=False, name="Termora",
)
