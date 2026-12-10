"""Skeleton placeholders: soft shimmering blocks shown while real content loads.

One shared timer drives every visible skeleton (no per-widget timers); hidden skeletons do not
repaint, and the timer stops when none are visible.
"""
from __future__ import annotations

import weakref

from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from app.ui.themes import theme


class _Clock(QObject):
    def __init__(self):
        super().__init__()
        self.phase = 0.0
        self.widgets: "weakref.WeakSet[SkeletonBlock]" = weakref.WeakSet()
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self._tick)

    def add(self, w: "SkeletonBlock") -> None:
        self.widgets.add(w)
        if not self.timer.isActive():
            self.timer.start()

    def _tick(self) -> None:
        self.phase = (self.phase + 0.025) % 1.6
        visible = [w for w in list(self.widgets) if w.isVisible()]
        if not visible:
            self.timer.stop()
            return
        for w in visible:
            w.update()


_clock: _Clock | None = None


def clock() -> _Clock:
    global _clock
    if _clock is None:
        _clock = _Clock()
    return _clock


class SkeletonBlock(QWidget):
    def __init__(self, height: int = 12, width: int | None = None, radius: int = 6, parent: QWidget | None = None):
        super().__init__(parent)
        self.radius = radius
        self.setFixedHeight(height)
        if width:
            self.setFixedWidth(width)
        else:
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        clock().add(self)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = theme.current()
        base = QColor(pal.border)
        base.setAlpha(150 if pal.name == "dark" else 200)
        hi = QColor(pal.border_strong)
        hi.setAlpha(230)
        w = self.width()
        x = (clock().phase - 0.3) * w * 1.4
        g = QLinearGradient(x, 0, x + w * 0.35, 0)
        g.setColorAt(0, base)
        g.setColorAt(0.5, hi)
        g.setColorAt(1, base)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), self.radius, self.radius)
        p.fillPath(path, base)
        p.fillPath(path, g)
        p.end()


class SkeletonCard(QFrame):
    """Placeholder with the shape of a device card."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("GlassCard")
        self.setMinimumWidth(320)
        self.setFixedHeight(232)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(SkeletonBlock(46, 46, 12))
        col = QVBoxLayout()
        col.setSpacing(7)
        col.addWidget(SkeletonBlock(14, 170))
        col.addWidget(SkeletonBlock(10, 120))
        col.addWidget(SkeletonBlock(9, 90))
        top.addLayout(col, 1)
        v.addLayout(top)
        row = QHBoxLayout()
        row.addWidget(SkeletonBlock(20, 54, 9))
        row.addWidget(SkeletonBlock(20, 84, 9))
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(SkeletonBlock(10))
        v.addWidget(SkeletonBlock(10, 220))
        v.addStretch(1)
        btns = QHBoxLayout()
        for w in (86, 70, 60):
            btns.addWidget(SkeletonBlock(30, w, 8))
        btns.addStretch(1)
        v.addLayout(btns)


class SkeletonLines(QWidget):
    """A few placeholder text lines (e.g. inside a card while device info loads)."""

    def __init__(self, widths: tuple[int | None, ...] = (None, 200), height: int = 10, parent: QWidget | None = None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 2, 0, 2)
        v.setSpacing(8)
        for w in widths:
            v.addWidget(SkeletonBlock(height, w))
