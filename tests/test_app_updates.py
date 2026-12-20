"""Exercise the update lifecycle without contacting GitHub or running an installer."""
import hashlib
import threading
from types import SimpleNamespace

import pytest

import config
from app.services import app_updates as updates

BODY = b"test installer"
SHA = hashlib.sha256(BODY).hexdigest()


def metadata(version="1.10.0", **overrides):
    return {
        "tag_name": f"v{version}", "draft": False, "prerelease": False,
        "assets": [{"name": f"Termora-Setup-{version}.exe", "state": "uploaded",
                    "id": 37, "size": len(BODY), "digest": f"sha256:{SHA}"}],
        **overrides,
    }


def test_version_selection():
    releases = [metadata("2.0.0", draft=True), metadata("3.0.0", prerelease=True),
                metadata("4.0.0", tag_name="plugin-example-v4.0.0"), metadata("2.0.0-beta"),
                metadata(), metadata("1.9.2"), metadata("2.0.1", assets=[])]
    assert updates.newer_release(releases, "1.9.1").version == "1.10.0"
    assert updates.newer_release(releases, "1.10.0") is None
    assert updates.newer_release(releases, "1.11.0") is None
    assert updates.newer_release([metadata(tag_name="v2.0.0")], "1.0.0") is None


@pytest.mark.parametrize("field,value", [("digest", None), ("digest", "sha256:abcd"), ("id", -1),
                                          ("size", 0), ("size", updates.MAX_SIZE + 1)])
def test_unverified_release_rejected(field, value):
    release = metadata()
    release["assets"][0][field] = value
    with pytest.raises(ValueError, match="verify"):
        updates.newer_release([release], "1.0.0")


@pytest.fixture
def downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "_cache", lambda: tmp_path)
    monkeypatch.setattr(config, "APP_VERSION", "1.1.0")
    client = SimpleNamespace(body=BODY, downloads=0, cancel=False)

    def download(url, dest, *, hosts, max_bytes, cancel, progress):
        assert url == updates.API + "/assets/37"
        assert max_bytes == len(BODY)
        client.downloads += 1
        dest.write_bytes(client.body)
        progress(len(client.body), max_bytes)
        if client.cancel:
            cancel.set()
        return len(client.body), hashlib.sha256(client.body).hexdigest()

    client.get_json = lambda *a, **kw: [metadata()]
    client.download = download
    monkeypatch.setattr(updates, "GitHubClient", lambda *a, **kw: client)
    return client


def fetch():
    return updates.check_and_download(cancel_event=threading.Event(), progress=lambda _: None)


def test_download_and_recheck_before_install(downloads, tmp_path, monkeypatch):
    release = fetch()
    target = tmp_path / release.filename
    assert target.read_bytes() == BODY
    assert fetch() == release and downloads.downloads == 1
    target.write_bytes(b"x" * len(BODY))
    monkeypatch.setattr(updates, "installed_here", lambda: True)
    with pytest.raises(ValueError, match="changed"):
        updates.launch_installer(release, restart=True)
    assert fetch() == release and downloads.downloads == 2
    monkeypatch.setattr(updates, "installed_here", lambda: False)
    with pytest.raises(ValueError, match="eligible"):
        updates.launch_installer(release, restart=False)


def test_interrupted_or_corrupt_never_staged(downloads, tmp_path):
    downloads.body = b"x" * len(BODY)
    with pytest.raises(ValueError, match="discarded"):
        fetch()
    downloads.body = BODY
    downloads.cancel = True
    assert fetch() is None
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("restart", [True, False])
def test_installer_uses_current_folder_and_waits_for_exit(downloads, tmp_path, monkeypatch, restart):
    import ctypes
    import os

    release = fetch()
    launches = []
    kernel = SimpleNamespace(SetDllDirectoryW=lambda _: None)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    monkeypatch.setattr(updates, "installed_here", lambda: True)
    monkeypatch.setattr(updates.subprocess, "Popen", lambda args, **kw: launches.append(args))
    updates.launch_installer(release, restart)
    args, = launches
    assert args[0] == str(tmp_path / release.filename)
    assert f"/DIR={config.app_base_dir()}" in args
    assert f"/RELAUNCH={int(restart)}" in args
    assert f"/WAITPID={os.getpid()}" in args
    assert {"/CURRENTUSER", "/NORESTART", "/NOCLOSEAPPLICATIONS"} <= set(args)


def test_automatic_updates_and_cancelled_restart(qtbot, monkeypatch):
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QPixmap

    from app.ui.pages.about_page import AboutPage

    class Bus(QObject):
        toast = Signal(str, str)

    prefs = {"app_auto_update": True}
    settings = SimpleNamespace(get=prefs.get, set=prefs.__setitem__)
    ctx = SimpleNamespace(settings=settings, bus=Bus(), openssh=SimpleNamespace(version="", directory=""))
    shell = SimpleNamespace(ctx=ctx, brand_artwork=lambda size: QPixmap(size, size), close=lambda: False)
    release = updates.newer_release([metadata()], "1.0.0")
    monkeypatch.setattr(config, "IS_WINDOWS", True)
    monkeypatch.setattr(updates, "installed_here", lambda: True)
    monkeypatch.setattr(updates, "check_and_download", lambda: release)
    page = AboutPage(shell)
    qtbot.addWidget(page)
    page.start_updates()
    assert page._timer.isActive()
    page._auto_check()
    qtbot.waitUntil(lambda: page.pending_update is not None)
    assert page.update_on_exit() == release
    page.automatic.setChecked(False)
    assert page.update_on_exit() is None
    assert not page._timer.isActive() and not prefs["app_auto_update"]
    page.check_button.click()
    qtbot.waitUntil(lambda: page.pending_update is not None)
    assert page.update_on_exit() is None
    page.restart_button.click()
    assert not page.restart_requested and page.update_on_exit() is None
    shell.close = lambda: True
    page.restart_button.click()
    assert page.restart_requested and page.update_on_exit() == release
