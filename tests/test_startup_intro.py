"""Launch animation lifetime and input handling."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLineEdit, QMainWindow

from app.ui.components.startup_intro import StartupIntro


@pytest.fixture
def window(qtbot):
    w = QMainWindow()
    qtbot.addWidget(w)
    w.setCentralWidget(QLineEdit())
    logo = QPixmap(128, 128)
    logo.fill(Qt.blue)
    StartupIntro(w, logo)
    w.show()
    return w


def test_intro_covers_window_then_disposes_once(qtbot, window):
    intro = window.findChild(StartupIntro)
    assert intro.isVisible()
    window.resize(1100, 680)
    assert intro.geometry() == window.rect()
    assert window.childAt(window.rect().center()) is intro
    with qtbot.waitSignal(intro.destroyed, timeout=3500):
        pass
    window.hide()
    window.show()
    assert window.findChild(StartupIntro) is None
    assert window.childAt(window.rect().center()) is window.centralWidget()


@pytest.mark.parametrize("skip", ["click", "escape", "type"])
def test_skip_intro(qtbot, window, skip):
    intro = window.findChild(StartupIntro)
    field = window.centralWidget()
    if skip == "click":
        qtbot.mouseClick(intro, Qt.LeftButton)
    elif skip == "escape":
        qtbot.keyClick(field, Qt.Key_Escape)
    else:
        qtbot.keyClicks(field, "echo hello")
        assert field.text() == "echo hello"
    assert intro.isHidden()
    assert window.isVisible()
