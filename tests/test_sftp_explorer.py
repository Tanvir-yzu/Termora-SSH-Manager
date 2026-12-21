"""SFTP page, Windows 11 Explorer style: folder tabs with history, breadcrumb, command bar and Cut/Copy/Paste."""
from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QItemSelectionModel, QMimeData, QUrl
from PySide6.QtGui import QGuiApplication

from app.models.models import RemoteEntry
from app.ui.pages.sftp_page import unique_name


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring, monkeypatch):
    from app.core import quick_access as qa
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    monkeypatch.setattr(qa, "windows_quick_access", list)
    ctx = AppContext(tmp_path / "db" / "s.db", credentials=CredentialStore("ExplorerTest"),
                     openssh=detect(probe_version=False))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    p = w.pages["sftp"]
    yield p
    QGuiApplication.clipboard().clear()
    w.shutdown()
    ctx.close()


@pytest.fixture
def folders(tmp_path):
    a, b = tmp_path / "work" / "a", tmp_path / "work" / "b"
    a.mkdir(parents=True)
    b.mkdir()
    (a / "notes.txt").write_text("from a")
    (a / "sub").mkdir()
    (a / "sub" / "deep.txt").write_text("deep")
    (b / "notes.txt").write_text("from b")
    return a, b


def select(qtbot, page, *paths: Path) -> None:
    qtbot.waitUntil(lambda: all(page.fs_model.index(str(p)).isValid() for p in paths), timeout=5000)
    sm = page.local_view.selectionModel()
    sm.clearSelection()
    for p in paths:
        sm.select(page.fs_model.index(str(p)), QItemSelectionModel.Select | QItemSelectionModel.Rows)


def test_unique_name_never_returns_an_existing_path(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    assert unique_name(tmp_path, "a.txt", copy=True).name == "a - Copy.txt"
    (tmp_path / "a - Copy.txt").write_text("x")
    assert unique_name(tmp_path, "a.txt", copy=True).name == "a - Copy (2).txt"
    assert unique_name(tmp_path, "a.txt").name == "a (2).txt"
    (tmp_path / "dir.v2").mkdir()
    assert unique_name(tmp_path, "dir.v2").name == "dir.v2 (2)"


def test_tabs_back_forward_and_persistence(page, folders):
    a, b = folders
    tabs = page.local_tabs
    page.local_cd(str(a))
    page.local_cd(str(b))
    assert tabs.can_back() and not tabs.can_forward()
    tabs.back()
    assert Path(page.local_dir) == a and tabs.can_forward()
    tabs.forward()
    assert Path(page.local_dir) == b and not tabs.can_forward()
    page.local_cd(str(a / "sub"))
    tabs.back()
    page.local_cd(str(a))                         # a new place clears Forward, like Explorer
    assert not tabs.can_forward()
    # a new tab opens the home folder; switching tabs goes back to each tab's folder
    tabs.new_tab()
    assert tabs.bar.count() == 2 and Path(page.local_dir) == Path.home()
    assert tabs.bar.tabText(1) == Path.home().name
    tabs.bar.setCurrentIndex(0)
    assert Path(page.local_dir) == a
    saved = page.ctx.settings.get("sftp_local_tabs")
    assert [Path(p) for p in saved["paths"]] == [a, Path.home()] and saved["current"] == 0
    tabs.new_tab(str(b))                          # "Open in new tab"
    assert tabs.bar.currentIndex() == 1 and Path(page.local_dir) == b and tabs.bar.count() == 3
    tabs.close_current()
    assert tabs.bar.count() == 2
    tabs.close_tab(0)
    tabs.close_tab(0)                             # the last tab cannot be closed
    assert tabs.bar.count() == 1


def test_missing_folder_keeps_history(page, folders, tmp_path):
    a, b = folders
    page.local_cd(str(a))
    page.local_cd(str(b))
    page.local_tabs.back()
    assert Path(page.local_dir) == a
    # Delete b only after leaving it: deleting the folder QFileSystemModel is watching and then
    # navigating away intermittently hung inside Qt's Windows file watcher (suite-wide hang).
    b.joinpath("notes.txt").unlink()
    b.rmdir()
    page.local_tabs.forward()                     # b is gone: stay on a, nothing recorded
    assert Path(page.local_dir) == a


def test_breadcrumb_and_typed_path(page, folders):
    a, _b = folders
    page.local_cd(str(a / "sub"))
    crumbs = page._local_crumbs()
    assert crumbs[0] == ("This PC", "") and crumbs[-2:] == [("a", str(a)), ("sub", str(a / "sub"))]
    page.local_crumbs.navigate.emit(str(a))
    assert Path(page.local_dir) == a
    assert [n for n, _p, _i in page._local_children(str(a))] == ["sub"]
    page.local_crumbs.start_edit()
    assert page.local_crumbs.editing and page.local_path.text() == str(a)
    page.local_path.setText(str(a / "sub"))
    page.local_path.returnPressed.emit()
    assert Path(page.local_dir) == a / "sub" and not page.local_crumbs.editing


def test_command_bar_follows_selection(qtbot, page, folders):
    a, _b = folders
    page.local_cd(str(a))
    assert not page.lc_cut.isEnabled() and not page.lc_rename.isEnabled() and page.lc_new.isEnabled()
    select(qtbot, page, a / "notes.txt")
    assert page.lc_cut.isEnabled() and page.lc_copy.isEnabled() and page.lc_rename.isEnabled()
    assert not page.btn_upload.isEnabled(), "no server connected"
    select(qtbot, page, a / "notes.txt", a / "sub")
    assert page.lc_delete.isEnabled() and not page.lc_rename.isEnabled()
    assert not page.rc_new.isEnabled() and not page.remote_nav[3].isEnabled(), "remote pane needs a connection"


def test_copy_paste_same_folder_makes_a_copy(qtbot, page, folders):
    a, _b = folders
    page.local_cd(str(a))
    select(qtbot, page, a / "notes.txt", a / "sub")
    page.clip_set("local", "copy")
    urls = [Path(u.toLocalFile()) for u in QGuiApplication.clipboard().mimeData().urls()]
    assert sorted(urls) == sorted([a / "notes.txt", a / "sub"]), "File Explorer can paste them too"
    assert page.lc_paste.isEnabled()
    page.local_paste()
    qtbot.waitUntil(lambda: (a / "notes - Copy.txt").exists() and (a / "sub - Copy" / "deep.txt").exists(),
                    timeout=5000)
    assert (a / "notes.txt").read_text() == "from a"


def test_paste_conflicts_ask_and_never_overwrite_silently(qtbot, page, folders, monkeypatch):
    a, b = folders
    page.local_cd(str(a))
    select(qtbot, page, a / "notes.txt")
    page.clip_set("local", "copy")
    page.local_cd(str(b))
    asked = []
    monkeypatch.setattr(page, "ask_conflict", lambda names, dest: asked.append(names) or None)   # Cancel
    page.local_paste()
    assert asked == [["notes.txt"]] and (b / "notes.txt").read_text() == "from b"
    monkeypatch.setattr(page, "ask_conflict", lambda names, dest: "keep")
    page.local_paste()
    qtbot.waitUntil(lambda: (b / "notes (2).txt").exists(), timeout=5000)
    assert (b / "notes.txt").read_text() == "from b" and (b / "notes (2).txt").read_text() == "from a"
    monkeypatch.setattr(page, "ask_conflict", lambda names, dest: "replace")
    page.local_paste()
    qtbot.waitUntil(lambda: (b / "notes.txt").read_text() == "from a", timeout=5000)


def test_cut_paste_moves_and_refuses_folder_into_itself(qtbot, page, folders, monkeypatch):
    a, b = folders
    page.local_cd(str(a))
    select(qtbot, page, a / "sub")
    page.clip_set("local", "cut")
    errors = []
    monkeypatch.setattr("app.ui.pages.sftp_page.show_error", lambda *args: errors.append(args[2]))
    page.local_cd(str(a / "sub"))
    page.local_paste()
    assert errors and "into itself" in errors[0] and (a / "sub").exists()
    page.local_cd(str(b))
    page.local_paste()
    qtbot.waitUntil(lambda: (b / "sub" / "deep.txt").exists() and not (a / "sub").exists(), timeout=5000)
    # The move runs in a worker thread; the cut is cleared in its done-callback, which the GUI thread
    # gets a moment after the files have moved. Wait for that callback, not just for the files.
    qtbot.waitUntil(lambda: page.current_clip() is None, timeout=5000)   # a cut is used up by pasting it


def test_paste_files_copied_in_file_explorer(qtbot, page, folders):
    a, b = folders
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(a / "sub" / "deep.txt"))])
    QGuiApplication.clipboard().setMimeData(md)
    page.local_cd(str(b))
    clip = page.current_clip()
    assert clip and clip["side"] == "local" and clip["op"] == "copy" and clip.get("external")
    page.local_paste()
    qtbot.waitUntil(lambda: (b / "deep.txt").exists(), timeout=5000)


def test_cross_pane_paste_uploads_and_downloads(qtbot, page, folders, monkeypatch, make_server):
    a, _b = folders
    page.local_cd(str(a))
    page.server = make_server(id=7)
    page.remote_path = "/srv"
    uploads, downloads = [], []
    monkeypatch.setattr(page, "_queue_uploads", lambda paths, d: uploads.append((paths, d)))
    monkeypatch.setattr(page, "_queue_downloads", lambda entries, d: downloads.append(([e.path for e in entries], d)))
    select(qtbot, page, a / "notes.txt")
    page.clip_set("local", "copy")
    assert page._can_paste_remote()
    page.remote_paste()
    assert [([Path(p) for p in paths], d) for paths, d in uploads] == [([a / "notes.txt"], "/srv")]
    # remote → local: a download into the local folder
    entry = RemoteEntry("app.conf", "/etc/app.conf", False, 10, "", "")
    page.remote_model.set_entries([entry])
    page.remote_view.selectAll()
    page.clip_set("remote", "copy")
    assert QGuiApplication.clipboard().text() == "/etc/app.conf"
    assert page._can_paste_local() and not page._can_paste_remote(), "SFTP cannot copy on the server"
    page.local_paste()
    assert [(paths, Path(d)) for paths, d in downloads] == [(["/etc/app.conf"], a)]
    page.server = None


def test_new_text_document_never_replaces(page, folders, monkeypatch):
    a, _b = folders
    page.local_cd(str(a))
    errors = []
    monkeypatch.setattr("app.ui.pages.sftp_page.show_error", lambda *args: errors.append(args[1]))
    monkeypatch.setattr("app.ui.pages.sftp_page.ask_text", lambda *a, **k: "notes.txt")
    page.local_new_file()
    assert errors and (a / "notes.txt").read_text() == "from a"
    monkeypatch.setattr("app.ui.pages.sftp_page.ask_text", lambda *a, **k: "todo.txt")
    page.local_new_file()
    assert (a / "todo.txt").exists()


def test_select_all_invert_and_sort_menu(qtbot, page, folders):
    a, _b = folders
    page.local_cd(str(a))
    qtbot.waitUntil(lambda: page.fs_model.rowCount(page.local_view.rootIndex()) == 2, timeout=5000)
    page.local_select("all")
    assert len(page._local_selected()) == 2
    select(qtbot, page, a / "notes.txt")
    page.local_select("invert")
    assert [Path(p).name for p in page._local_selected()] == ["sub"]
    page.local_select("none")
    assert page._local_selected() == []
    page.local_sort_menu.aboutToShow.emit()
    size = next(x for x in page.local_sort_menu.actions() if x.text() == "Size")
    size.trigger()
    assert page.local_view.header().sortIndicatorSection() == 1


def test_connection_panel_and_transfer_actions(qtbot, page, folders, make_server, monkeypatch):
    local = folders[0]
    page.local_cd(str(local))
    assert page.btn_connect.isHidden() and not page.btn_add.isHidden()
    assert not page.remote_idle.isHidden() and page.remote_chrome.isHidden()
    server = page.ctx.servers.create(make_server(name="Staging"))
    page._fill_servers()
    assert page.server_combo.currentData() == server.id
    assert not page.btn_connect.isHidden() and page.btn_add.isHidden()
    monkeypatch.setattr("app.ui.pages.sftp_page.ensure_host_trusted", lambda _c, _s, _p, start, abort: start())
    monkeypatch.setattr(page.ctx.sftp, "home", lambda _s: "/srv")
    remote = RemoteEntry("app.conf", "/srv/app.conf", False, 512, "-rw-r--r--", "Dec 20")
    monkeypatch.setattr(page.ctx.sftp, "list_dir", lambda _s, _p: [remote])
    page.set_remote_visible(False)
    page.btn_connect.click()
    assert not page.server_combo.isEnabled()
    qtbot.waitUntil(lambda: page.remote_path == "/srv")
    assert page.remote_idle.isHidden() and not page.remote_pane.isHidden()
    assert page.remote_count.text() == "1 item" and page.connection_state.text() == "Connected"
    assert not page.btn_upload.isEnabled() and not page.rc_download.isEnabled()

    # Hold the queue so we can inspect the destinations without opening a network connection.
    monkeypatch.setattr(page, "MAX_PARALLEL", 0)
    select(qtbot, page, local / "notes.txt")
    page.remote_view.selectRow(0)
    assert page.local_count.text() == page.remote_count.text() == "1 selected"
    page.btn_upload.click()
    page.rc_download.click()
    assert [(j.direction, j.remote_path) for j in page.jobs] == [
        ("upload", "/srv/notes.txt"), ("download", "/srv/app.conf")]
    assert Path(page.jobs[1].local_path) == local / "app.conf"
    assert not page.transfer_area.isHidden() and not page.clear_jobs.isEnabled()
    page.queue_toggle.click()
    assert page.transfer_area.isHidden() and len(page.jobs) == 2
    for job in page.jobs:
        page.rows[job.id].cancel.click()
    assert page.clear_jobs.isEnabled() and "2 cancelled" in page.transfer_summary.toolTip()
    page.clear_jobs.click()
    assert not page.jobs and page.transfer_area.isHidden() and page.queue_toggle.isHidden()
    page.btn_connect.click()
    assert page.server is None and not page.remote_idle.isHidden()
    assert page.remote_chrome.isHidden() and not page.btn_upload.isEnabled()


def test_compact_columns_and_queue_resize(qtbot, page, make_server):
    from app.services.sftp_service import TransferJob

    page.shell.resize(1100, 680)
    page.shell.show()
    page.shell.navigate("sftp")
    page.server = page.ctx.servers.create(make_server())
    page._set_connected(True)
    qtbot.waitUntil(lambda: page.remote_view.isColumnHidden(4))
    page.remote_view_menu.aboutToShow.emit()
    toggle = next(a for a in page.remote_view_menu.actions() if a.text() == "Always show all columns")
    toggle.trigger()
    assert all(not page.remote_view.isColumnHidden(i) for i in range(5))
    toggle.trigger()
    assert page.remote_view.isColumnHidden(4)
    page._add_job(TransferJob("download", "a.txt", "/srv/a.txt", status="done", percent=100))
    qtbot.waitUntil(lambda: page.transfer_area.isVisible())
    page.clear_jobs.click()
    qtbot.waitUntil(lambda: page.queue.height() < 90)
    assert page.main_split.height() + page.queue.height() + page.vsplit.handleWidth() == page.vsplit.height()
