"""Windows Explorer integration (per user, no administrator rights).

* **App Paths** — ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\termora.exe``
  lets you type ``termora`` in File Explorer's address bar or in Run (Win+R).
* **Folder context menu** — "Open in Termora" on a folder and on a folder's background
  (on Windows 11 it appears under *Show more options*).

The installer registers both; Settings → General → Terminal can add or remove them (useful for the
portable build).
"""
from __future__ import annotations

import sys

APP_PATH_KEY = r"Software\Microsoft\Windows\CurrentVersion\App Paths\termora.exe"
MENU_KEYS = (r"Software\Classes\Directory\Background\shell\Termora", r"Software\Classes\Directory\shell\Termora")
MENU_ARGS = {MENU_KEYS[0]: '--dir "%V"', MENU_KEYS[1]: '--dir "%1"'}
MENU_TEXT = "Open in Termora"


def _winreg():
    if sys.platform != "win32":
        raise OSError("Explorer integration is only available on Windows")
    import winreg
    return winreg


def _read_default(key: str) -> str | None:
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            return winreg.QueryValueEx(k, "")[0]
    except OSError:
        return None


def _delete_tree(key: str) -> None:
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_ALL_ACCESS) as k:
            while True:
                try:
                    sub = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _delete_tree(key + "\\" + sub)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except FileNotFoundError:
        pass


# -- "termora" in the address bar / Run -------------------------------------------------------------
def app_path_target(key: str = APP_PATH_KEY) -> str | None:
    return _read_default(key)


def register_app_path(exe: str, key: str = APP_PATH_KEY) -> None:
    winreg = _winreg()
    from pathlib import Path
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, exe)
        winreg.SetValueEx(k, "Path", 0, winreg.REG_SZ, str(Path(exe).parent))


def unregister_app_path(key: str = APP_PATH_KEY) -> None:
    _delete_tree(key)


# -- "Open in Termora" folder menu ---------------------------------------------------------------------
def context_menu_target(keys: tuple[str, ...] = MENU_KEYS) -> str | None:
    """The exe the menu points to (None if not registered)."""
    cmd = _read_default(keys[0] + r"\command")
    if not cmd or not cmd.startswith('"'):
        return None
    return cmd[1:].split('"', 1)[0]


def register_context_menu(exe: str, keys: tuple[str, ...] = MENU_KEYS) -> None:
    winreg = _winreg()
    for key in keys:
        args = MENU_ARGS.get(key, '--dir "%V"' if "Background" in key else '--dir "%1"')
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, MENU_TEXT)
            winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, f'"{exe}",0')
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + r"\command") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, f'"{exe}" {args}')


def unregister_context_menu(keys: tuple[str, ...] = MENU_KEYS) -> None:
    for key in keys:
        _delete_tree(key)
