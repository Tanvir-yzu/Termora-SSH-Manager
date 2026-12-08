"""SFTP local pane: Explorer-style Quick access sidebar."""
from __future__ import annotations

import sys

import pytest

from app.core import quick_access as qa
from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore


def test_standard_folders_fallback_and_pins(tmp_path, monkeypatch):
    monkeypatch.setattr(qa, "windows_quick_access", lambda: [])
    base, pins = qa.quick_access([str(tmp_path), str(tmp_path / "missing")])
    names = [n for n, _ in base]
    assert names[:2] == ["Desktop", "Downloads"] or set(names) <= {"Desktop", "Downloads", "Documents", "Pictures",
                                                                    "Music", "Videos"}
    assert pins == [(tmp_path.name, str(tmp_path))], "missing folders are skipped"
    monkeypatch.setattr(qa, "windows_quick_access", lambda: [("Here", str(tmp_path))])
    base, pins = qa.quick_access([str(tmp_path)])
    assert base == [("Here", str(tmp_path))] and pins == [], "no duplicates of Explorer entries"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell")
def test_reads_explorer_quick_access_folders_only():
    items = qa.windows_quick_access()
    from pathlib import Path
    assert all(Path(p).is_dir() for _n, p in items), "only real folders (no recent files / zip files)"


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring, monkeypatch):
    ctx = AppContext(tmp_path / "q.db", credentials=CredentialStore("QATest"), openssh=detect(probe_version=False))
    work = tmp_path / "work"
    (work / "proj").mkdir(parents=True)
    monkeypatch.setattr(qa, "windows_quick_access", lambda: [("Work", str(work))])
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    pg = w.pages["sftp"]
    pg._work = work
    yield pg
    w.shutdown()
    ctx.close()


def rows(page):
    q = page.quick
    return [(q.item(i).text(), q.item(i).data(q.PATH_ROLE)) for i in range(q.count())]


def test_sidebar_lists_sections_and_navigates(page):
    page.refresh_quick_access()
    r = rows(page)
    assert r[0] == ("QUICK ACCESS", None) and ("Work", str(page._work)) in r
    if sys.platform == "win32":
        assert ("THIS PC", None) in r and any(text.endswith("(C:)") for text, _p in r)
    else:
        assert ("THIS PC", None) in r and any(p == "/" for _t, p in r)
    q = page.quick
    work_row = next(i for i in range(q.count()) if q.item(i).text() == "Work")
    q.itemClicked.emit(q.item(work_row))
    assert page.local_dir == str(page._work.resolve())
    assert q.currentRow() == work_row, "current folder is highlighted"
    page.local_cd(str(page._work / "proj"))
    assert not q.selectedItems(), "no highlight for folders that are not in the list"


def test_pin_and_unpin(page):
    proj = str(page._work / "proj")
    page.pin_folder(proj)
    assert page.ctx.settings.get("sftp_pinned_folders") == [proj]
    assert ("PINNED IN TERMORA", None) in rows(page) and any(p == proj for _t, p in rows(page))
    page.unpin_folder(proj)
    assert page.ctx.settings.get("sftp_pinned_folders") == []
    assert not any(p == proj for _t, p in rows(page))


def test_sidebar_can_be_hidden(page):
    page.toggle_quick_access()
    assert page.quick.isHidden() and page.ctx.settings.get("sftp_quick_access_visible") is False
    page.toggle_quick_access()
    assert not page.quick.isHidden()
