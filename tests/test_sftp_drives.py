"""SFTP local pane: drive picker and the 'This PC' view (like Windows Explorer)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows drives")


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring):
    ctx = AppContext(tmp_path / "d.db", credentials=CredentialStore("DriveTest"), openssh=detect(probe_version=False))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    yield w.pages["sftp"]
    w.shutdown()
    ctx.close()


def test_drive_list_matches_explorer_names(page):
    from app.ui.pages.sftp_page import list_drives
    drives = list_drives()
    assert any(d["root"].upper() == "C:/" for d in drives)
    c = next(d for d in drives if d["root"].upper() == "C:/")
    assert c["text"].endswith("(C:)") and c["text"] != "(C:)"       # "Local Disk (C:)" or its label
    combo = page.drives
    assert combo.itemText(0) == "This PC" and combo.count() == len(drives) + 1
    assert not combo.itemIcon(1).isNull(), "native drive icon"


def test_navigate_drives_and_this_pc(qtbot, page, tmp_path):
    page.local_cd(str(tmp_path))
    assert page.drives.currentData().upper() == str(tmp_path)[:2].upper() + "/"
    root = Path(str(tmp_path)[:3])
    page.local_cd(str(root))
    page.local_up()                                   # from a drive root → This PC
    assert page.local_dir == "" and page.local_path.text() == "This PC" and page.drives.currentIndex() == 0
    qtbot.waitUntil(lambda: page.fs_model.rowCount(page.local_view.rootIndex()) >= 1, timeout=5000)
    names = [page.fs_model.data(page.fs_model.index(i, 0, page.local_view.rootIndex()))
             for i in range(page.fs_model.rowCount(page.local_view.rootIndex()))]
    assert any("(C:)" in n for n in names)
    # picking a drive in the combo opens it
    i = next(i for i in range(1, page.drives.count()) if page.drives.itemData(i).upper() == "C:/")
    page.drives.setCurrentIndex(i)
    page.drives.activated.emit(i)
    assert page.local_dir.upper().startswith("C:")
    # typing "This PC" in the path box works too
    page.local_path.setText("This PC")
    page.local_path.returnPressed.emit()
    assert page.local_dir == ""


def test_this_pc_is_never_a_transfer_target(page):
    page.local_cd("This PC")
    toasts = []
    page.ctx.bus.toast.connect(lambda m, lvl: toasts.append(m))
    from app.models.models import RemoteEntry
    page._queue_downloads([RemoteEntry("f", "/f", False, 1, "", "")], page.local_dir)
    assert toasts and "This PC" in toasts[-1] and not page.jobs
    page.local_mkdir()
    assert "Open a drive" in toasts[-1]
