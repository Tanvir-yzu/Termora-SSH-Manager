"""SFTP page: double-click opens files with their Windows app (local and remote), safely."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.core import file_open
from app.core.context import AppContext
from app.core.openssh import detect
from app.models.models import AuthMethod, RemoteEntry, Server
from app.security.credentials import CredentialStore
from app.ui.pages.sftp_page import safe_local_name


def test_executable_detection_and_safe_names():
    for name in ("setup.exe", "run.BAT", "x.ps1", "a.vbs", "link.lnk", "tool.msi", "s.hta"):
        assert file_open.is_executable(name), name
    for name in ("photo.jpg", "pic.PNG", "index.html", "notes.txt", "doc.pdf", "data.csv"):
        assert not file_open.is_executable(name), name
    assert safe_local_name("photo.jpg") == "photo.jpg"
    assert "\\" not in safe_local_name(r"..\..\evil.exe") and "/" not in safe_local_name("a/b")
    assert safe_local_name('a:b*c?"<>|.html') == "a_b_c_____.html"
    assert safe_local_name("...") == "file"


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring, monkeypatch):
    ctx = AppContext(tmp_path / "s.db", credentials=CredentialStore("OpenTest"), openssh=detect(probe_version=False))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    opened, shown, asked = [], [], []
    monkeypatch.setattr(file_open, "open_with_default_app", lambda p: opened.append(str(p)) or True)
    monkeypatch.setattr(file_open, "show_in_explorer", lambda p: shown.append(str(p)))
    import app.ui.pages.sftp_page as sp
    monkeypatch.setattr(sp, "confirm", lambda *a, **k: asked.append(a[1]) or False)    # user says "No"
    monkeypatch.setattr(ctx.sftp, "remote_stamp", lambda server, path: (1, "2026-12-08 10:00"))
    pg = w.pages["sftp"]
    pg._test = (opened, shown, asked)
    yield pg
    w.shutdown()
    ctx.close()


def test_local_double_click_opens_files(page, tmp_path):
    opened, shown, asked = page._test
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"\xff\xd8")
    html = tmp_path / "index.html"
    html.write_text("<h1>x</h1>")
    page.local_cd(str(tmp_path))
    page.open_local_file(str(img))
    page.open_local_file(str(html))
    assert opened == [str(img), str(html)] and not asked
    exe = tmp_path / "setup.exe"
    exe.write_bytes(b"MZ")
    page.open_local_file(str(exe))
    assert asked == ["Run this program?"] and str(exe) not in opened, "programs need confirmation"
    assert not page.jobs, "double-click never uploads any more"


def test_remote_open_downloads_a_copy_then_opens(page, monkeypatch):
    opened, shown, _ = page._test
    page.server = page.ctx.servers.create(Server(name="s", host="example.com", username="u",
                                                 auth_method=AuthMethod.AGENT))
    monkeypatch.setattr(page, "_pump", lambda: None)           # no real transfer in this test
    page.open_remote_file(RemoteEntry("chart.png", "/srv/chart.png", False, 1234, "", ""))
    job = page.jobs[-1]
    assert job.open_after and job.direction == "download" and job.local_path.endswith("chart.png")
    assert "opened" in Path(job.local_path).parts
    Path(job.local_path).write_bytes(b"png")
    page._running = 1
    job.status = "done"
    page._job_done(job)
    assert opened == [job.local_path]
    # a program from the server is never started — it is shown in Explorer instead
    page.open_remote_file(RemoteEntry("payload.exe", "/tmp/payload.exe", False, 10, "", ""))
    exe_job = page.jobs[-1]
    Path(exe_job.local_path).write_bytes(b"MZ")
    page._running = 1
    exe_job.status = "done"
    page._job_done(exe_job)
    assert exe_job.local_path not in opened and shown == [exe_job.local_path]
