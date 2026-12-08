"""Explorer-style Large icons view grouped by date modified (SFTP local pane)."""
from __future__ import annotations

import os
import sys
import time
from datetime import date, datetime

import pytest

from app.ui.components.icon_view import date_group, group_entries, load_thumbnail, scan

TODAY = date(2026, 12, 8)          # a Tuesday


def ts(y, m, d, h=12):
    return datetime(y, m, d, h).timestamp()


@pytest.mark.parametrize("when, group", [
    (ts(2026, 12, 8, 9), "Today"),
    (ts(2026, 12, 7), "Yesterday"),            # Monday (this week) but yesterday wins
    (ts(2026, 12, 2), "Last week"),            # Wednesday of the previous week
    (ts(2026, 11, 30), "Last week"),           # Monday of the previous week
    (ts(2026, 12, 1), "Last week"),
    (ts(2026, 11, 29), "Last month"),          # before last week, in November
    (ts(2026, 11, 1), "Last month"),
    (ts(2026, 10, 31), "Earlier this year"),
    (ts(2025, 12, 31), "A long time ago"),
])
def test_explorer_date_groups(when, group):
    assert date_group(when, TODAY) == group


def test_earlier_this_week_and_month():
    friday = date(2026, 12, 18)
    assert date_group(ts(2026, 12, 15), friday) == "Earlier this week"     # Tuesday, same week
    assert date_group(ts(2026, 12, 3), friday) == "Earlier this month"     # 2 weeks ago, same month


def test_scan_skips_hidden_and_groups_newest_first(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "b.txt").write_text("b")
    (tmp_path / "folder").mkdir()
    hidden = tmp_path / "secret.ini"
    hidden.write_text("x")
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(str(hidden), 0x2)
    old = time.time() - 400 * 86400
    os.utime(tmp_path / "a.txt", (old, old))
    entries = scan(str(tmp_path))
    names = {e.name for e in entries}
    assert {"a.txt", "b.txt", "folder"} <= names
    if sys.platform == "win32":
        assert "secret.ini" not in names
    groups = dict(group_entries(entries))
    assert groups["A long time ago"][0].name == "a.txt"
    assert [g for g, _ in group_entries(entries)][-1] == "A long time ago"


def test_thumbnails_are_small(tmp_path):
    from PySide6.QtGui import QColor, QImage
    big = QImage(1600, 900, QImage.Format_RGB32)
    big.fill(QColor("red"))
    path = tmp_path / "photo.png"
    big.save(str(path))
    thumb = load_thumbnail(str(path), 128)
    assert thumb is not None and max(thumb.width(), thumb.height()) <= 128
    (tmp_path / "broken.jpg").write_bytes(b"not an image")
    assert load_thumbnail(str(tmp_path / "broken.jpg")) is None


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring, monkeypatch):
    from app.core import quick_access as qa
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    monkeypatch.setattr(qa, "windows_quick_access", lambda: [])
    ctx = AppContext(tmp_path / "i.db", credentials=CredentialStore("IconTest"), openssh=detect(probe_version=False))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1400, 850)
    w.show()
    pg = w.pages["sftp"]
    yield pg
    w.shutdown()
    ctx.close()


def test_icon_mode_lists_selects_and_opens(qtbot, page, tmp_path, monkeypatch):
    folder = tmp_path / "files"
    (folder / "sub").mkdir(parents=True)
    from PySide6.QtGui import QColor, QImage
    img = QImage(300, 200, QImage.Format_RGB32)
    img.fill(QColor("blue"))
    img.save(str(folder / "pic.png"))
    (folder / "notes.txt").write_text("hi")
    page.local_cd(str(folder))
    page.toggle_local_view()
    assert page.icons_mode() and page.ctx.settings.get("sftp_local_view") == "icons"
    view = page.icon_view
    assert set(view._items) == {str(folder / n) for n in ("sub", "pic.png", "notes.txt")}
    # thumbnails replace the generic icon in the background
    qtbot.waitUntil(lambda: view._thumb_task is None or not view._thumb_task.active, timeout=5000)
    view._items[str(folder / "notes.txt")].setSelected(True)
    assert page._local_selected() == [str(folder / "notes.txt")]
    opened = []
    monkeypatch.setattr(page, "open_local_file", opened.append)
    view.activated.emit(str(folder / "notes.txt"))
    assert opened == [str(folder / "notes.txt")]
    view.activated.emit(str(folder / "sub"))
    assert page.local_dir == str((folder / "sub").resolve()) and view.directory == page.local_dir
    page.local_cd("This PC")
    drive = "C:" if sys.platform == "win32" else "/"
    assert any(p.upper().startswith(drive) for p in view._items), "drives shown as tiles"
    page.toggle_local_view()
    assert not page.icons_mode() and page.ctx.settings.get("sftp_local_view") == "details"
