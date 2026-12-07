"""Edit a server file and save it back: opened remote files are uploaded again whenever they are saved."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from app.core.edit_sync import EditSync, local_stamp
from app.models.models import AuthMethod, RemoteEntry, Server


def _touch(path: Path, text: str) -> None:
    path.write_text(text)
    st = path.stat()
    later = st.st_mtime + 2                      # make sure the mtime really moves on fast machines
    os.utime(path, (later, later))


def test_watcher_reports_saves_including_atomic_replace(qtbot, tmp_path):
    f = tmp_path / "nginx.conf"
    f.write_text("a")
    sync = EditSync()
    watched = sync.watch(1, "web", "/etc/nginx/nginx.conf", str(f), (1, "2026-12-08 10:00"))
    assert sync.get(str(f)) is watched and not watched.needs_upload()

    with qtbot.waitSignal(sync.changed, timeout=10000) as sig:
        _touch(f, "bb")
    assert sig.args[0] is watched and watched.needs_upload()
    sync.mark_synced(watched, local_stamp(str(f)))
    assert not watched.needs_upload()

    # editors such as VS Code / Notepad++ may write a temp file and rename it over the original
    tmp = tmp_path / "nginx.conf.tmp"
    tmp.write_text("ccc")
    later = time.time() + 5
    os.utime(tmp, (later, later))
    with qtbot.waitSignal(sync.changed, timeout=10000):
        os.replace(tmp, f)
    sync.mark_synced(watched, local_stamp(str(f)))

    # a skipped version is not reported again until the file changes once more
    _touch(f, "dddd")
    watched.skipped = local_stamp(str(f))
    assert not watched.needs_upload()

    sync.unwatch(str(f))
    assert sync.files() == []
    with qtbot.assertNotEmitted(sync.changed, wait=1500):
        _touch(f, "eeeee")


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring, monkeypatch):
    from app.core import file_open
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    ctx = AppContext(tmp_path / "e.db", credentials=CredentialStore("EditTest"), openssh=detect(probe_version=False))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    monkeypatch.setattr(file_open, "open_with_default_app", lambda p: True)
    monkeypatch.setattr(file_open, "show_in_explorer", lambda p: None)

    remote = {"stamp": (5, "2026-12-08 10:00")}
    uploads: list[tuple[str, str, str]] = []

    def fake_transfer(server, job, on_progress=None):
        if job.direction == "download":
            Path(job.local_path).write_text("hello")
        else:
            uploads.append((job.local_path, job.remote_path, Path(job.local_path).read_text()))
            remote["stamp"] = (len(uploads) + 100, f"2026-12-08 10:{len(uploads):02d}")
        job.status, job.percent = "done", 100

    monkeypatch.setattr(ctx.sftp, "run_transfer", fake_transfer)
    monkeypatch.setattr(ctx.sftp, "remote_stamp", lambda server, path: remote["stamp"])
    pg = w.pages["sftp"]
    pg.server = ctx.servers.create(Server(name="web", host="example.com", username="u",
                                          auth_method=AuthMethod.AGENT))
    pg._fake = (remote, uploads)
    yield pg
    w.shutdown()
    ctx.close()


def test_saving_an_opened_remote_file_uploads_it_back(qtbot, page, monkeypatch):
    remote, uploads = page._fake
    import app.ui.pages.sftp_page as sp
    answers: list[str] = []
    monkeypatch.setattr(sp, "confirm", lambda *a, **k: answers.append(a[1]) or answers_allow[0])
    answers_allow = [False]

    page.open_remote_file(RemoteEntry("app.conf", "/etc/app.conf", False, 5, "", ""))
    qtbot.waitUntil(lambda: bool(page.edits.files()) and not page.edits.files()[0].busy, timeout=5000)
    f = page.edits.files()[0]
    assert f.remote_path == "/etc/app.conf" and f.remote_stamp == (5, "2026-12-08 10:00")
    assert page.btn_edits.isVisibleTo(page) and "1 file" in page.btn_edits.text()
    assert not uploads, "opening is not a save"

    # 1) save → uploaded back to the same path
    _touch(Path(f.local_path), "edited once")
    qtbot.waitUntil(lambda: f.uploads == 1 and not f.busy, timeout=15000)
    assert uploads == [(f.local_path, "/etc/app.conf", "edited once")]
    assert f.remote_stamp == remote["stamp"], "baseline follows our own upload"

    # 2) someone else changes the server copy → ask; "No" keeps the local copy and uploads nothing
    remote["stamp"] = (999, "2026-12-08 11:30")
    _touch(Path(f.local_path), "edited twice")
    qtbot.waitUntil(lambda: answers == ["File changed on the server"] and not f.busy, timeout=15000)
    assert len(uploads) == 1 and not f.needs_upload(), "a skipped save is not retried in a loop"

    # 3) next save, user agrees to replace the server copy
    answers_allow[0] = True
    _touch(Path(f.local_path), "edited three times")
    qtbot.waitUntil(lambda: f.uploads == 2 and not f.busy, timeout=15000)
    assert uploads[-1][2] == "edited three times" and len(answers) == 2

    # stop syncing: later saves stay local
    page.stop_edit_sync(f.local_path)
    assert not page.edits.files() and page.btn_edits.isHidden()
    _touch(Path(f.local_path), "local only")
    qtbot.wait(2500)
    assert len(uploads) == 2


def test_reopening_with_unsent_changes_keeps_the_local_copy(qtbot, page):
    remote, uploads = page._fake
    page.open_remote_file(RemoteEntry("a.txt", "/home/u/a.txt", False, 5, "", ""))
    qtbot.waitUntil(lambda: bool(page.edits.files()) and not page.edits.files()[0].busy, timeout=5000)
    f = page.edits.files()[0]
    f.busy = True                                   # pretend an upload is still running
    _touch(Path(f.local_path), "work in progress")
    jobs_before = len(page.jobs)
    page.open_remote_file(RemoteEntry("a.txt", "/home/u/a.txt", False, 5, "", ""))
    assert len(page.jobs) == jobs_before, "no download over unsent edits"
    assert Path(f.local_path).read_text() == "work in progress"
