"""SFTP page: search (this folder / subfolders), open CMD here, and the Remote pane toggle."""
from __future__ import annotations

import sys

import pytest

from app.core.file_search import search
from app.models.models import RemoteEntry


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "docs" / "deep" / "deeper").mkdir(parents=True)
    (tmp_path / "docs" / "Report 2026.pdf").write_text("x")
    (tmp_path / "docs" / "deep" / "deeper" / "report-final.docx").write_text("x")
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "reports").mkdir()
    # hidden: the Windows hidden attribute, or a dotfile on Linux
    hidden = tmp_path / ("secret-report.txt" if sys.platform == "win32" else ".secret-report.txt")
    hidden.write_text("x")
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(str(hidden), 0x2)
    return tmp_path


def test_search_finds_nested_and_skips_hidden(tree):
    batches = []
    hits, truncated = search(str(tree), "REPORT", on_batch=batches.append)
    names = sorted(h.name for h in hits)
    assert names == ["Report 2026.pdf", "report-final.docx", "reports"] and not truncated
    assert "secret-report.txt" not in names and ".secret-report.txt" not in names
    assert sum(len(b) for b in batches) == len(hits)
    assert [h.name for h in hits][0] == "reports", "breadth-first: shallow matches first"
    hits, truncated = search(str(tree), "report", max_results=1)
    assert len(hits) == 1 and truncated
    assert search(str(tree), "   ")[0] == []


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring, monkeypatch):
    from app.core import quick_access as qa
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    monkeypatch.setattr(qa, "windows_quick_access", lambda: [])
    ctx = AppContext(tmp_path / "db" / "s.db", credentials=CredentialStore("SearchTest"),
                     openssh=detect(probe_version=False))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1400, 850)
    w.show()
    pg = w.pages["sftp"]
    yield pg
    w.shutdown()
    ctx.close()


def test_filter_this_folder_and_search_subfolders(qtbot, page, tree):
    page.local_cd(str(tree))
    root = page.local_view.rootIndex()
    qtbot.waitUntil(lambda: page.fs_model.rowCount(root) >= 3, timeout=5000)
    page.local_search.setText("note")
    def visible():
        return sorted(page.fs_model.fileName(page.fs_model.index(r, 0, root))
                      for r in range(page.fs_model.rowCount(root)) if not page.local_view.isRowHidden(r, root))
    qtbot.waitUntil(lambda: visible() == ["notes.txt"], timeout=3000)

    page.local_search.setText("report")
    page.deep_search()
    assert page.results_mode()
    qtbot.waitUntil(lambda: page._search_task is None, timeout=10000)
    names = sorted(page.results_tree.topLevelItem(i).text(0) for i in range(page.results_tree.topLevelItemCount()))
    assert "report-final.docx" in names and "Report 2026.pdf" in names
    assert "result" in page.results_title.text()
    item = next(page.results_tree.topLevelItem(i) for i in range(page.results_tree.topLevelItemCount())
                if page.results_tree.topLevelItem(i).text(0) == "report-final.docx")
    assert item.text(1).replace("\\", "/") == "docs/deep/deeper"
    item.setSelected(True)
    assert page._local_selected() == [str(tree / "docs" / "deep" / "deeper" / "report-final.docx")]
    page._reveal(page._local_selected()[0])                 # "Open file location"
    assert not page.results_mode() and page.local_dir == str((tree / "docs" / "deep" / "deeper").resolve())
    assert page.local_search.text() == "", "navigating clears the search"

    page.toggle_local_view()                                # Large icons honour the filter too
    page.local_cd(str(tree))
    page.local_search.setText("note")
    qtbot.waitUntil(lambda: page.icon_view.visible_paths() == [str(tree / "notes.txt")], timeout=3000)
    page.toggle_local_view()


def test_open_cmd_here_and_toggle_remote(qtbot, page, tree, monkeypatch):
    calls = []
    monkeypatch.setattr(page.shell.pages["terminal"], "open_local", lambda kind, cwd="": calls.append((kind, cwd)))
    page.local_cd(str(tree))
    page.btn_cmd.click()
    page.open_terminal_here("powershell")
    assert calls == [("cmd", str(tree.resolve())), ("powershell", str(tree.resolve()))]
    first = [a.text() for a in page.btn_cmd.menu().actions()][0]
    if sys.platform == "win32":
        assert first.startswith("Command Prompt")
    else:
        from app.terminal.profiles import LOCAL_TITLES
        assert first == f"{LOCAL_TITLES['cmd']} here" and page.btn_cmd.text().strip() == "Terminal"

    assert not page.remote_pane.isHidden() and page.btn_remote.isChecked()
    page.toggle_remote()
    assert page.remote_pane.isHidden() and not page.ctx.settings.get("sftp_remote_visible")
    page.toggle_remote()
    assert not page.remote_pane.isHidden() and page.ctx.settings.get("sftp_remote_visible")


def test_remote_filter(page):
    page.remote_model.set_entries([RemoteEntry(n, "/srv/" + n, False, 1, "-rw-r--r--", "")
                                   for n in ("app.py", "notes.txt", "README.md")])
    page.remote_search.setText("NOT")
    assert page.remote_proxy.rowCount() == 1
    page.remote_search.clear()
    assert page.remote_proxy.rowCount() == 3
