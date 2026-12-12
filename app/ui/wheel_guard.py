"""Stop the mouse wheel from changing drop-downs, number boxes and sliders the pointer merely passes over.

Qt gives combo boxes, spin boxes and sliders the wheel even when they are not focused, so scrolling a
page changes whatever value happens to slide under the pointer (for example the app theme in
Settings). With this filter a value only reacts to the wheel after the user clicks or tabs into it;
otherwise the wheel scrolls the surrounding page as expected.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QScrollBar,
    QWidget,
)

_GUARDED = (QComboBox, QAbstractSpinBox, QAbstractSlider)


def _guarded_widget(obj: QObject) -> QWidget | None:
    """The combo / spin box / slider the event is for (also when it lands on a spin box's inner line edit)."""
    w = obj if isinstance(obj, QWidget) else None
    for _ in range(2):
        if w is None:
            return None
        if isinstance(w, _GUARDED) and not isinstance(w, QScrollBar):
            return w
        w = w.parentWidget()
    return None


class WheelGuard(QObject):
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        t = event.type()
        if t == QEvent.Polish:
            w = _guarded_widget(obj)
            if w is obj and w.focusPolicy() == Qt.WheelFocus:
                w.setFocusPolicy(Qt.StrongFocus)     # the wheel alone must not focus it
        elif t == QEvent.Wheel:
            w = _guarded_widget(obj)
            if w is not None and not w.hasFocus():
                area = w.parentWidget()
                while area is not None and not isinstance(area, QAbstractScrollArea):
                    area = area.parentWidget()
                if area is not None:
                    vertical = abs(event.angleDelta().y()) >= abs(event.angleDelta().x())
                    bar = area.verticalScrollBar() if vertical else area.horizontalScrollBar()
                    QApplication.sendEvent(bar, event)
                return True
        return False


_guard: WheelGuard | None = None


def install(app: QApplication | None = None) -> WheelGuard:
    """Install the filter on the application once (safe to call repeatedly)."""
    global _guard
    app = app or QApplication.instance()
    if _guard is None:
        _guard = WheelGuard(app)
        app.installEventFilter(_guard)
    return _guard
