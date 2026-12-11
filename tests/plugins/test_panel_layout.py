"""Plugin panels stay readable: a long panel scrolls instead of squashing its fields, every field is tall
enough for its own font (so text is never cut off at 125%/150% display scaling or with a bigger font), links
can be read-only with a Copy button, and a checklist keeps room for several rows."""
from __future__ import annotations

import pytest
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
)

from app.plugins import ui_protocol
from app.ui.components.plugins.declarative import FIELD_PAD, DeclarativeView, _WrapRow


def _spec():
    fields = []
    for i in range(12):
        fields.append({"type": "row", "children": [
            {"type": "select", "id": f"s{i}", "label": f"Choice {i}", "options": ["alpha", "beta"], "value": "beta"},
            {"type": "input", "id": f"i{i}", "label": f"Field {i}", "value": f"value {i}"}]})
    fields.append({"type": "row", "children": [
        {"type": "select", "id": "addr", "label": "Share on", "options": ["192.168.1.20"]},
        {"type": "input", "id": "port", "label": "Port", "value": "8790", "size": "short"}]})
    return {"type": "column", "children": [
        {"type": "row", "children": [{"type": "select", "id": "term", "label": "Terminal", "options": [
            "Bash", "Ask me before letting someone watch from the internet"]},
                                     {"type": "button", "id": "refresh", "label": "Refresh list"}]},
        *fields,
        {"type": "input", "id": "link", "label": "Link to send to a friend (works only while you share)", "value": "",
         "readonly": True, "copy": True},
        {"type": "divider"},
        {"type": "checklist", "id": "people", "label": "People", "items": []},
        {"type": "row", "children": [{"type": "button", "id": f"b{i}", "label": label} for i, label in enumerate(
            ["Let in", "Allow typing", "Watch only", "Stop all typing", "Remove"])]},
        {"type": "status", "id": "state", "level": "warning",
         "text": "On the internet. Anyone with this link can ask to watch; you let each person in. It stops when "
                 "you stop sharing or at the time limit."},
    ]}


@pytest.fixture(params=[None, 15], ids=["app-font", "big-font"])
def app_font(request):
    app = QApplication.instance()
    old = app.font()
    if request.param:
        big = QFont(old)
        big.setPointSize(request.param)
        app.setFont(big)
    yield
    app.setFont(old)


def test_long_panel_scrolls_and_keeps_fields_readable(qtbot, app_font):
    view = DeclarativeView()
    qtbot.addWidget(view)
    view.render(ui_protocol.validate_spec(_spec()))
    view.resize(900, 400)                       # far shorter than the panel
    view.show()
    qtbot.waitExposed(view)
    assert view.findChild(QScrollArea) is not None
    for w in view.findChildren(QLineEdit) + view.findChildren(QComboBox):
        # the whole line of text fits: font height plus the theme's padding, never a fixed pixel number
        assert w.height() >= w.fontMetrics().height() + FIELD_PAD, w
        assert w.height() >= w.sizeHint().height(), w
    people = view.findChild(QListWidget)
    row = max(people.fontMetrics().height(), 17) + 14
    assert people.height() >= 4 * row          # room for several people, not one half-cut row
    # a button beside a field keeps its own width instead of taking half the row
    refresh = next(b for b in view.findChildren(QPushButton) if b.text() == "Refresh list")
    assert refresh.width() < view.elements["term"][1].width()
    # a short field (a port) stays narrow and the other field in its row gets the rest
    port = view.elements["port"][1]
    assert port.width() < view.elements["addr"][1].width() / 2
    assert port.findChild(QLineEdit).width() >= port.fontMetrics().horizontalAdvance("88790")


def test_read_only_link_with_copy(qtbot):
    view = DeclarativeView()
    qtbot.addWidget(view)
    view.render(ui_protocol.validate_spec(_spec()))
    edit = view.elements["link"][1].findChild(QLineEdit)
    copy = next(b for b in view.elements["link"][1].findChildren(QPushButton) if b.text() == "Copy")
    assert edit.isReadOnly() and not copy.isEnabled()
    view.update_element("link", {"value": "https://demo.trycloudflare.com/s/abc/"})
    assert copy.isEnabled() and view.values()["link"] == "https://demo.trycloudflare.com/s/abc/"
    copy.click()
    assert QApplication.clipboard().text() == "https://demo.trycloudflare.com/s/abc/"
    assert copy.text() == "Copied"
    events = []
    view.event.connect(lambda *a: events.append(a))
    copy.click()
    assert not events                          # copying never reaches the plugin


def test_unknown_options_are_dropped_and_flags_are_booleans():
    spec = ui_protocol.validate_spec({"type": "input", "id": "x", "readonly": "yes", "copy": 0, "evil": 1,
                                      "size": "huge"})
    assert spec == {"type": "input", "id": "x", "readonly": True, "copy": False}
    assert ui_protocol.validate_spec({"type": "input", "id": "p", "size": "short"})["size"] == "short"


def _row_of(view, element_id):
    w = view.elements[element_id][1]
    while not isinstance(w, _WrapRow):
        w = w.parentWidget()
    return w


@pytest.mark.parametrize("width", [1200, 700, 420, 340, 180])
def test_panel_fits_the_window_at_any_width(qtbot, width):
    view = DeclarativeView()
    qtbot.addWidget(view)
    view.render(ui_protocol.validate_spec(_spec()))
    view.resize(width, 700)
    view.show()
    qtbot.waitExposed(view)
    qtbot.wait(50)
    scroll = view.findChild(QScrollArea)
    viewport = scroll.viewport().width()
    # nothing is pushed off the right edge, so no sideways scrolling
    assert not scroll.horizontalScrollBar().isVisible()
    for w in view.findChildren(QLineEdit) + view.findChildren(QComboBox) + view.findChildren(QPushButton):
        if w.isVisible():
            assert w.mapTo(scroll.widget(), w.rect().topRight()).x() <= viewport, (w, width)
    fields, buttons = _row_of(view, "term"), _row_of(view, "b0")
    if width >= 1200:
        assert fields.columns() == 2 and buttons.columns() == 5        # wide: everything side by side
    if width <= 420:
        assert buttons.columns() < 5                                    # narrow: buttons wrap onto more lines
    for box in view.findChildren(QComboBox):                            # fields stay wide enough to read
        assert box.width() >= box.fontMetrics().horizontalAdvance("0" * 12), (box, width)
    if width <= 180:
        assert _row_of(view, "addr").columns() == 1                     # very narrow: fields stack


def test_row_goes_back_side_by_side_when_the_window_widens(qtbot):
    view = DeclarativeView()
    qtbot.addWidget(view)
    view.render(ui_protocol.validate_spec(_spec()))
    view.resize(340, 600)
    view.show()
    qtbot.waitExposed(view)
    buttons = _row_of(view, "b0")
    narrow = buttons.columns()
    view.resize(1200, 600)
    qtbot.waitUntil(lambda: buttons.columns() == 5)
    assert narrow < 5
