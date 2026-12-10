"""Terminal tabs: rename (inline editor), colours, duplicate and close-others."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from app.core.context import AppContext
from app.core.openssh import detect
from app.models.models import AuthMethod, Server
from app.security.credentials import CredentialStore


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring, monkeypatch):
    # Splits and duplicates call connect_session(); without this they ran a real ssh-keyscan against
    # example.com, slowing teardown and risking a modal host-key dialog that hangs the suite.
    from app.ui.components.terminal_pane import TerminalSession
    monkeypatch.setattr(TerminalSession, "connect_session", lambda self: None)
    ctx =AppContext(tmp_path / "t.db", credentials=CredentialStore("TabTest"), openssh=detect(probe_version=False))
    ctx.settings.set("confirm_on_close_sessions", False)
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1200, 800)
    w.show()
    w.navigate("terminal")
    p = w.pages["terminal"]
    from app.ui.pages.terminal_page import TerminalTab
    s = ctx.servers.create(Server(name="bd", host="example.com", username="root", auth_method=AuthMethod.AGENT))
    for _ in range(3):
        p.add_session_tab(TerminalTab(p, s))       # not connected: no network in tests
    yield p
    w.shutdown()
    ctx.close()


def test_inline_rename_and_reset(qtbot, page):
    bar = page.tab_bar
    assert bar.tabText(0) == "SSH: bd"
    bar.start_rename(0)
    ed = bar._editor
    assert ed is not None and ed.isVisible() and ed.text() == "SSH: bd"
    ed.setText("Production DB")
    qtbot.keyClick(ed, Qt.Key_Return)
    assert bar.tabText(0) == "Production DB" and bar._editor is None
    # Esc cancels
    bar.start_rename(1)
    bar._editor.setText("nope")
    qtbot.keyClick(bar._editor, Qt.Key_Escape)
    assert bar.tabText(1) == "SSH: bd"
    # the custom name survives state/title updates and splits
    area = page.tabs.widget(0)
    page._update_tab(area)
    assert bar.tabText(0) == "Production DB"
    page.split_pane(area.active, Qt.Horizontal)
    assert bar.tabText(0) == "Production DB  ⧉2"
    bar.start_rename(0)
    assert bar._editor.text() == "Production DB", "split counter is not part of the name"
    bar._finish(commit=False)
    page.rename_tab(0, "")
    assert bar.tabText(0).startswith("SSH: bd")


def test_colors_follow_tabs_when_moved(qtbot, page):
    bar = page.tab_bar
    page.set_tab_color(0, "#e5484d")
    assert bar.tab_color(0) == "#e5484d" and page.tabs.widget(0).color == "#e5484d"
    red_area = page.tabs.widget(0)
    bar.moveTab(0, 2)
    assert page.tabs.indexOf(red_area) == 2 and bar.tab_color(2) == "#e5484d" and bar.tab_color(0) == ""
    img = bar.grab().toImage()
    r = bar.tabRect(2)
    # the stripe runs along the bottom of the pill (tab rect minus its 8 px bottom margin)
    stripe = QColor(img.pixel(int(r.center().x() * img.devicePixelRatio()), int((r.bottom() - 10) * img.devicePixelRatio())))
    assert stripe.red() > 180 and stripe.green() < 120, "coloured stripe is painted"
    bar._set_color(2, "")
    assert bar.tab_color(2) == "" and red_area.color == ""


def test_duplicate_keeps_color_and_close_others(qtbot, page):
    page.set_tab_color(1, "#30a46c")
    n = page.tabs.count()
    page._duplicate_at(1)
    assert page.tabs.count() == n + 1 and page.tab_bar.tab_color(page.tabs.count() - 1) == "#30a46c"
    keep = page.tabs.widget(1)
    page.close_other_tabs(1)
    assert page.tabs.count() == 1 and page.tabs.widget(0) is keep


def test_pane_headers_fit_after_repeated_splits(qtbot, page):
    """Regression: in narrow split panes header buttons were squeezed to empty boxes or cut off."""
    from PySide6.QtCore import Qt
    area = page.current_area()
    seen_overflow = False
    for _ in range(4):                          # 1, 2, 3, 4, 5 panes side by side
        qtbot.wait(60)
        for pane in area.sessions():
            hdr = pane.header
            shown = [b for b in pane._overflow_order + [pane.btn_more] if not b.isHidden()]
            for b in shown:
                g = b.geometry()
                assert g.right() <= hdr.width(), f"{b.toolTip()} cut off (pane {hdr.width()}px)"
                assert g.width() >= b.sizeHint().width() - 1, f"{b.toolTip()} squeezed (pane {hdr.width()}px)"
            hidden = pane._hidden_buttons
            assert pane.btn_more.isHidden() == (not hidden)
            if hidden:
                seen_overflow = True
                assert hidden[0].text() == "A−", "least important buttons move first"
                pane._fill_more_menu()
                assert len(pane._more_menu.actions()) == len(hidden), "every hidden button is in the More menu"
            assert pane.status_label.minimumSizeHint().width() <= 20 and pane.title_label.minimumSizeHint().width() <= 20
        page.split_pane(area.sessions()[-1], Qt.Horizontal)
    assert seen_overflow, "narrow panes use the More menu"
