"""The mouse wheel scrolls pages instead of changing values that merely pass under the pointer."""
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.ui import wheel_guard


def _wheel(widget, dy=-120):
    pos = QPointF(widget.rect().center())
    ev = QWheelEvent(pos, QPointF(widget.mapToGlobal(pos.toPoint())), QPoint(0, 0), QPoint(0, dy),
                     Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, ev)


def _page(qtbot):
    wheel_guard.install()
    area = QScrollArea()
    area.setWidgetResizable(True)
    body = QWidget()
    lay = QVBoxLayout(body)
    combo = QComboBox()
    combo.addItems(["dark", "light", "auto"])
    spin = QSpinBox()
    spin.setRange(0, 100)
    spin.setValue(50)
    slider = QSlider(Qt.Horizontal)
    slider.setRange(0, 100)
    slider.setValue(50)
    for w in (combo, spin, slider):
        lay.addWidget(w)
    lay.addSpacing(3000)                     # tall page so it can scroll
    area.setWidget(body)
    area.resize(300, 300)
    qtbot.addWidget(area)
    area.show()
    qtbot.waitExposed(area)
    return area, combo, spin, slider


def test_unfocused_inputs_ignore_wheel_and_page_scrolls(qtbot):
    area, combo, spin, slider = _page(qtbot)
    for w in (combo, spin, slider):
        assert w.focusPolicy() == Qt.StrongFocus
    bar = area.verticalScrollBar()
    assert bar.value() == 0
    _wheel(combo)
    _wheel(spin.lineEdit())                  # the spin box's inner editor gets the event in practice
    _wheel(slider)
    assert combo.currentIndex() == 0
    assert spin.value() == 50
    assert slider.value() == 50
    assert bar.value() > 0                   # the wheel went to the page instead


def test_focused_input_still_reacts_to_wheel(qtbot):
    _area, combo, spin, _slider = _page(qtbot)
    combo.setFocus()
    qtbot.waitUntil(combo.hasFocus)
    _wheel(combo)
    assert combo.currentIndex() == 1
    spin.setFocus()
    qtbot.waitUntil(spin.hasFocus)
    _wheel(spin)
    assert spin.value() != 50
