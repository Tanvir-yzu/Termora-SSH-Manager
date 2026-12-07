"""Terminal colour-theme picker: a list of cards with a live-colour preview of each scheme."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from app.terminal.color_schemes import SCHEMES, ColorScheme, get_scheme
from app.ui.components.widgets import label, repolish


class SchemePreview(QWidget):
    """Miniature terminal drawn in the scheme's colours."""

    def __init__(self, scheme: ColorScheme | None, parent: QWidget | None = None, split: ColorScheme | None = None):
        super().__init__(parent)
        self.scheme = scheme
        self.split = split          # "auto": left half dark, right half light
        self.setFixedSize(84, 54)

    def _draw(self, p: QPainter, s: ColorScheme, rect: QRectF) -> None:
        def bar(x, y, w, color, h=4.0):
            path = QPainterPath()
            path.addRoundedRect(QRectF(rect.x() + x, rect.y() + y, w, h), 2, 2)
            p.fillPath(path, QColor(color))
        fg, n = s.foreground, s.normal
        bar(8, 9, rect.width() - 16, fg)
        bar(8, 18, rect.width() - 30, n[7] if s.dark else n[0])
        bar(rect.width() - 18, 18, 8, n[1])
        bar(8, 29, 14, n[2])
        bar(26, 29, 16, fg)
        bar(46, 29, 12, n[4])
        bar(8, 38, 22, n[3])
        bar(34, 38, 10, n[5])
        p.fillRect(QRectF(rect.x() + 48, rect.y() + 36.5, 4, 7), QColor(s.cursor))

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(outer, 7, 7)
        p.setClipPath(clip)
        if self.split is not None and self.scheme is not None:
            left = QRectF(outer.x(), outer.y(), outer.width() / 2, outer.height())
            right = QRectF(outer.center().x(), outer.y(), outer.width() / 2, outer.height())
            p.fillRect(left, QColor(self.scheme.background))
            p.fillRect(right, QColor(self.split.background))
            p.save()
            p.setClipRect(left)
            self._draw(p, self.scheme, outer)
            p.restore()
            p.setClipRect(right)
            self._draw(p, self.split, outer)
        elif self.scheme is not None:
            p.fillRect(outer, QColor(self.scheme.background))
            self._draw(p, self.scheme, outer)
        p.setClipping(False)
        p.setPen(QColor(128, 128, 128, 90))
        p.drawPath(clip)
        p.end()


class SchemeCard(QFrame):
    clicked = Signal(str)

    def __init__(self, scheme_id: str, title: str, subtitle: str, preview: SchemePreview):
        super().__init__()
        self.scheme_id = scheme_id
        self.setObjectName("SchemeCard")
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 7, 10, 7)
        lay.setSpacing(12)
        lay.addWidget(preview)
        col = QVBoxLayout()
        col.setSpacing(2)
        self._name = title
        self.title = label(title)
        self.title.setObjectName("SchemeTitle")
        col.addWidget(self.title)
        col.addWidget(label(subtitle, "subtle", wrap=True))
        lay.addLayout(col, 1)
        self.setToolTip(f"Use the {title} colour theme in all terminals")

    def set_selected(self, on: bool) -> None:
        self.title.setText(f"{self._name}   ✓" if on else self._name)
        self.setProperty("selected", "true" if on else "false")
        repolish(self)
        repolish(self.title)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self.scheme_id)


class ThemePicker(QWidget):
    """``on_pick(scheme_id)`` is called with "auto" or a scheme id."""

    def __init__(self, current: Callable[[], str], on_pick: Callable[[str], None], parent: QWidget | None = None):
        super().__init__(parent)
        self._current = current
        self._on_pick = on_pick
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(8)
        v.addWidget(label("Terminal colour theme", "h2"))
        v.addWidget(label("Applies to every terminal immediately.", "subtle", wrap=True))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("ScrollContent")
        self._list = QVBoxLayout(body)
        self._list.setContentsMargins(0, 0, 4, 0)
        self._list.setSpacing(6)
        scroll.setWidget(body)
        self.scroll = scroll
        v.addWidget(scroll, 1)
        self.cards: dict[str, SchemeCard] = {}
        self._add("auto", "Auto", "Follows the app theme (OpenSSH Dark / Light)",
                  SchemePreview(get_scheme("openssh-dark"), split=get_scheme("openssh-light")))
        for s in SCHEMES.values():
            sub = ("Dark" if s.dark else "Light") + (f" · {s.credit}" if s.credit else "")
            self._add(s.id, s.name, sub, SchemePreview(s))
        self._list.addStretch(1)
        self.refresh()

    def _add(self, sid: str, title: str, subtitle: str, preview: SchemePreview) -> None:
        card = SchemeCard(sid, title, subtitle, preview)
        card.clicked.connect(self._pick)
        self.cards[sid] = card
        self._list.addWidget(card)

    def _pick(self, sid: str) -> None:
        self._on_pick(sid)
        self.refresh()

    def refresh(self) -> None:
        cur = self._current() or "auto"
        for sid, card in self.cards.items():
            card.set_selected(sid == cur)
        if cur in self.cards:   # keep the active theme in view
            self.scroll.ensureWidgetVisible(self.cards[cur], 0, 40)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.refresh()
