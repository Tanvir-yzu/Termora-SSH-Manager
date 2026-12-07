"""Terminal colour themes: registry, resolution, live switching and the picker."""
from __future__ import annotations

import re

import pytest

from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from app.terminal.color_schemes import SCHEMES, get_scheme, resolve


def test_registry_is_complete_and_valid():
    expected = {"openssh-dark", "openssh-light", "flexoki-dark", "flexoki-light", "kanagawa-wave", "kanagawa-dragon",
                "kanagawa-lotus", "hacker-blue", "hacker-green", "hacker-red", "everforest-dark", "everforest-light",
                "night-owl", "light-owl", "aura"}
    assert expected == set(SCHEMES)
    hexcol = re.compile(r"^#[0-9A-Fa-f]{6}$")
    for s in SCHEMES.values():
        assert len(s.normal) == 8 and len(s.bright) == 8
        colors = s.colors()
        assert len(colors) == 20 and all(hexcol.match(c) for c in colors.values()), s.id
        assert {"brown", "brightbrown", "background", "cursor"} <= set(colors)


def test_resolve_auto_and_aliases():
    assert resolve("auto", "dark") == "openssh-dark" and resolve("auto", "light") == "openssh-light"
    assert resolve("night-owl", "light") == "night-owl"
    assert resolve("no-such", "dark") == "openssh-dark"
    assert resolve("light", "dark") == "openssh-light"
    assert get_scheme("missing").id == "openssh-dark"


@pytest.fixture
def window(qtbot, tmp_path, memory_keyring):
    ctx = AppContext(tmp_path / "c.db", credentials=CredentialStore("SchemeTest"), openssh=detect(probe_version=False))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    yield w
    w.shutdown()
    ctx.close()


def test_picker_switches_all_panes_live(window):
    from PySide6.QtGui import QColor

    from app.models.models import AuthMethod, Server
    from app.ui.pages.terminal_page import TerminalTab
    page = window.pages["terminal"]
    s = window.ctx.servers.create(Server(name="v", host="example.com", username="u", auth_method=AuthMethod.AGENT))
    panes = [TerminalTab(page, s), TerminalTab(page, s)]
    for p in panes:
        page.add_session_tab(p)
    assert all(p.term.view._scheme_name == "openssh-dark" for p in panes)
    page.themes.cards["kanagawa-wave"].clicked.emit("kanagawa-wave")
    assert window.ctx.settings.get("terminal_color_scheme") == "kanagawa-wave"
    for p in panes:
        assert p.term.view._scheme_name == "kanagawa-wave"
        assert p.term.view._colors["background"] == QColor("#1F1F28")
        assert p.term.view.popup._colors["text"] == QColor("#DCD7BA"), "suggestion popup follows the scheme"
    assert page.themes.cards["kanagawa-wave"].property("selected") == "true"
    assert page.themes.cards["kanagawa-wave"].title.text().endswith("✓")
    assert page.themes.cards["auto"].property("selected") == "false"
    # Settings combo stays in sync, and "auto" follows the app theme
    st = window.pages["settings"]
    assert st.term_scheme.currentData() == "kanagawa-wave"
    page.set_color_scheme("auto")
    window.set_theme("light")
    assert all(p.term.view._scheme_name == "openssh-light" for p in panes)
    # a new pane starts with the configured scheme
    page.set_color_scheme("hacker-green")
    new = TerminalTab(page, s)
    assert new.term.view._scheme_name == "hacker-green"
    new.shutdown()
