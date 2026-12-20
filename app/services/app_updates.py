"""Windows per-user updates from Termora's public GitHub releases."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import config
from app.services.plugin_store.github_client import GitHubClient
from app.services.plugin_store.registry_config import DOWNLOAD_HOSTS, RegistryConfig

REPO = RegistryConfig("Tanvir-yzu", "Termora-SSH-Manager")
API = f"https://api.github.com/repos/{REPO.slug}/releases"
UNINSTALL_KEY = (r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
                 r"\{6B2F3C1E-8A4D-4C7B-9E21-0F5A7D3B9C44}_is1")
MAX_SIZE = 350 * 1024 * 1024
VERSION = re.compile(r"v?([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})")


def installed_here() -> bool:
    if not config.IS_WINDOWS or not config.IS_FROZEN or config.is_portable():
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
            path = winreg.QueryValueEx(key, "InstallLocation")[0]
        return bool(path) and config.app_base_dir().samefile(path)
    except OSError:
        return False


def _number(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


@dataclass(frozen=True)
class Release:
    version: str
    asset_id: int
    size: int
    sha256: str

    @property
    def filename(self) -> str:
        return f"Termora-Setup-{self.version}.exe"


def newer_release(releases: list, current: str) -> Release | None:
    """Ignore plugin tags, drafts and previews, regardless of their upload order."""
    if not isinstance(releases, list):
        raise TypeError("Unexpected release list from GitHub.")
    best = _number(current)
    result = None
    for entry in releases:
        if not isinstance(entry, dict) or entry.get("draft") is not False or entry.get("prerelease") is not False:
            continue
        tag = VERSION.fullmatch(str(entry.get("tag_name")))
        if not tag or _number(tag[1]) <= best:
            continue
        name = f"Termora-Setup-{tag[1]}.exe"
        for asset in entry.get("assets", []):
            if asset.get("name") != name or asset.get("state") != "uploaded":
                continue
            digest = re.fullmatch(r"sha256:([0-9a-f]{64})", str(asset.get("digest")))
            size, asset_id = asset.get("size"), asset.get("id")
            if (not digest or type(size) is not int or not 0 < size <= MAX_SIZE
                    or type(asset_id) is not int or asset_id <= 0):
                raise ValueError(f"Cannot verify the Windows installer for {tag[1]}.")
            best = _number(tag[1])
            result = Release(tag[1], asset_id, size, digest[1])
    return result


def _verified(path: Path, release: Release) -> bool:
    if path.is_symlink() or not path.is_file() or path.stat().st_size != release.size:
        return False
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() == release.sha256


def _cache() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "Termora" / "updates"


def check_and_download(*, cancel_event, progress) -> Release | None:
    client = GitHubClient(REPO, timeout=12, retries=1)
    client.user_agent = f"Termora/{config.APP_VERSION} (Windows update)"
    releases = client.get_json(f"{API}?per_page=100", hosts=frozenset({"api.github.com"}), cancel=cancel_event)
    release = newer_release(releases, config.APP_VERSION)
    cache = _cache()
    cache.mkdir(parents=True, exist_ok=True)
    for old in cache.glob("Termora-Setup-*.exe"):
        match = VERSION.fullmatch(old.stem.removeprefix("Termora-Setup-"))
        if match and _number(match[1]) <= _number(config.APP_VERSION):
            try:
                old.unlink()
            except OSError:
                pass  # The last installer can still be exiting after a restart.
    if release is None or cancel_event.is_set():
        return None
    target = cache / release.filename
    if _verified(target, release):
        return release
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        partial = Path(tmp) / "download.part"
        size, digest = client.download(
            f"{API}/assets/{release.asset_id}", partial, hosts=DOWNLOAD_HOSTS, max_bytes=release.size,
            cancel=cancel_event, progress=lambda n, _: progress((release.version, n * 100 // release.size)))
        if size != release.size or digest != release.sha256:
            raise ValueError("Installer verification failed. The download was discarded.")
        if cancel_event.is_set():
            return None
        partial.replace(target)
    return release


def launch_installer(release: Release, restart: bool) -> None:
    """Called only after a normal exit. Never trust a staged file by name alone."""
    if (not installed_here() or not VERSION.fullmatch(release.version)
            or _number(release.version) <= _number(config.APP_VERSION)):
        raise ValueError("This installation is no longer eligible for the update.")
    installer = _cache() / release.filename
    if not _verified(installer, release):
        raise ValueError("The downloaded installer changed. Check for updates again.")
    args = [str(installer), "/CURRENTUSER", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
            "/NOCLOSEAPPLICATIONS", "/NORESTARTAPPLICATIONS", f"/DIR={config.app_base_dir()}",
            f"/WAITPID={os.getpid()}", f"/RELAUNCH={int(restart)}", f"/LOG={_cache() / 'setup.log'}"]
    # PyInstaller changes Windows' DLL search path. Do not pass it to the external installer.
    import ctypes
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    subprocess.Popen(args, cwd=installer.parent, close_fds=True)
