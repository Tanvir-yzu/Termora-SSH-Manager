"""Building blocks for the modern home dashboard (all theme-aware: they read the palette when painting)."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

from app.ui.components.widgets import IconLabel, set_icon
from app.ui.themes import theme


def role_color(role: str) -> QColor:
    if role.startswith("#"):
        return QColor(role)
    p = theme.current()
    extra = {"violet": "#8b5cf6", "teal": "#14b8a6", "pink": "#ec4899", "sky": "#0ea5e9", "orange": "#f97316"}
    return QColor(extra.get(role) or getattr(p, role, p.accent))


class Chip(QWidget):
    """Rounded, softly tinted square holding an icon."""

    def __init__(self, icon: str, role: str = "accent", size: int = 40, icon_size: int = 20):
        super().__init__()
        self._role = role
        self.setFixedSize(size, size)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.icon = IconLabel(icon, role if hasattr(theme.current(), role) and not role.startswith("#")
                              else role_color(role).name(), icon_size)
        lay.addWidget(self.icon, 0, Qt.AlignCenter)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = role_color(self._role)
        c.setAlphaF(0.16)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(self.rect()), 12, 12)
        p.end()


class Ring(QWidget):
    """Donut chart: ``value`` of ``total`` (e.g. servers online), big number in the middle."""

    def __init__(self, size: int = 124):
        super().__init__()
        self.setFixedSize(size, size)
        self.value, self.total = 0, 0
        self.caption = "online"

    def set_values(self, value: int, total: int, caption: str = "online") -> None:
        self.value, self.total, self.caption = value, total, caption
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(9, 9, -9, -9)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(9, 21, 57, 195))
        p.drawEllipse(r)
        p.setBrush(Qt.NoBrush)
        pen = QPen(QColor(214, 232, 255, 75), 8)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawEllipse(r)
        if self.value and self.total:
            pen.setColor(QColor("#5ef2cf"))
            p.setPen(pen)
            span = int(-360 * 16 * self.value / self.total)
            p.drawArc(r, 90 * 16, span)
        p.setPen(QColor("#ffffff"))
        f = QFont(self.font())
        count = f"{self.value} / {self.total}" if self.total else "—"
        f.setPointSizeF(18 if len(count) <= 5 else 14 if len(count) <= 7 else 11)
        f.setWeight(QFont.Bold)
        p.setFont(f)
        p.drawText(r.adjusted(0, -11, 0, -11), Qt.AlignCenter, count)
        f.setPointSizeF(8.5)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(QColor(255, 255, 255, 200))
        p.drawText(r.adjusted(0, 26, 0, 26), Qt.AlignCenter, self.caption.upper())
        p.end()


class Hero(QFrame):
    """Gradient welcome banner."""

    def __init__(self, *, contour_opacity=1.0):
        super().__init__()
        self.contour_opacity = contour_opacity
        self.setObjectName("Hero")

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(rect, 20, 20)
        p.setClipPath(path)
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        g.setColorAt(0, QColor("#112445"))
        g.setColorAt(0.48, QColor("#163575"))
        g.setColorAt(1, QColor("#38328b"))
        p.fillPath(path, g)
        w, h = rect.width(), rect.height()
        glow = QRadialGradient(QPointF(w * .73, h * .55), w * .32)
        glow.setColorAt(0, QColor(16, 133, 255, 140))
        glow.setColorAt(1, QColor(16, 133, 255, 0))
        p.fillPath(path, glow)
        # Flowing contours fade out behind the controls and scale with the banner.
        ink = QLinearGradient(0, 0, w, 0)
        ink.setColorAt(max(.36, min(.58, 450 / max(1, w))), QColor(83, 188, 255, 0))
        ink.setColorAt(.67, QColor(111, 223, 255, 125))
        ink.setColorAt(.82, QColor(166, 172, 255, 100))
        ink.setColorAt(1, QColor(186, 146, 255, 65))
        p.setOpacity(self.contour_opacity)
        p.setPen(QPen(ink, 1))
        for i in range(24):
            t = i / 23
            curve = QPainterPath(QPointF(.32 * w, (1.1 - .5 * t) * h))
            curve.cubicTo(.55 * w, (1.28 - .5 * t) * h, .57 * w, (-.4 + 1.6 * t) * h,
                          .72 * w, (.38 + .26 * t) * h)
            curve.cubicTo(.84 * w, (1.04 - .8 * t) * h, .89 * w, (.3 - .8 * t) * h, w, (1 - t) * h)
            p.drawPath(curve)
        p.setOpacity(1.0)
        p.setPen(QPen(QColor(146, 195, 255, 62), 1))
        p.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), 20, 20)
        p.end()


def hero_button(text: str, icon: str, primary: bool = False, on_click: Callable[[], None] | None = None) -> QPushButton:
    b = QPushButton(text)
    b.setObjectName("HeroBtnPrimary" if primary else "HeroBtn")
    b.setCursor(Qt.PointingHandCursor)
    set_icon(b, icon, "accent_text", 16)
    if on_click:
        b.clicked.connect(lambda _=False: on_click())
    return b


class Tile(QFrame):
    """Clickable rounded card with a hover state."""

    clicked = Signal()

    def __init__(self, object_name: str = "DashTile"):
        super().__init__()
        self.setObjectName(object_name)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAttribute(Qt.WA_StyledBackground, True)
        if object_name == "DashTile":
            self.setFocusPolicy(Qt.StrongFocus)

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
            return
        super().keyPressEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(e)


class StatTile(Tile):
    def __init__(self, icon: str, label: str, role: str, on_click: Callable[[], None] | None = None):
        super().__init__()
        if on_click:
            self.setCursor(Qt.PointingHandCursor)
            self.clicked.connect(on_click)
        self.setAccessibleName(label)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(2)
        row = QHBoxLayout()
        row.setSpacing(9)
        row.addWidget(Chip(icon, role, 32, 17))
        self.value = QLabel("0")
        self.value.setObjectName("TileValue")
        self.label = QLabel(label)
        self.label.setObjectName("TileLabel")
        self.caption = QLabel("")
        self.caption.setObjectName("TileCaption")
        row.addWidget(self.label, 1)
        row.addWidget(self.value)
        lay.addLayout(row)
        lay.addWidget(self.caption)
        self.caption.setWordWrap(True)

    def set(self, value: str, caption: str = "") -> None:
        self.value.setText(value)
        self.caption.setText(caption)


class ActionTile(Tile):
    def __init__(self, icon: str, title: str, text: str, role: str, on_click: Callable[[], None]):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(on_click)
        self.setToolTip(text)
        self.setAccessibleName(title)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(9)
        lay.addWidget(Chip(icon, role, 32, 17))
        t = QLabel(title)
        t.setObjectName("ActionTitle")
        lay.addWidget(t, 1)


class Meter(QWidget):
    """Label · thin rounded bar · percent."""

    def __init__(self, name: str):
        super().__init__()
        self.name = name
        self.pct: float | None = None
        self.setFixedHeight(18)
        self.setMinimumWidth(120)

    def set_value(self, pct: float | None) -> None:
        self.pct = pct
        self.update()

    def paintEvent(self, _e) -> None:
        pal = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(QColor(pal.muted))
        p.drawText(QRectF(0, 0, 38, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.name)
        text = "—" if self.pct is None else f"{self.pct:.0f}%"
        p.drawText(QRectF(self.width() - 40, 0, 40, self.height()), Qt.AlignVCenter | Qt.AlignRight, text)
        bar = QRectF(42, self.height() / 2 - 3, max(10, self.width() - 88), 6)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal.surface2 if pal.name == "light" else pal.hover))
        p.drawRoundedRect(bar, 3, 3)
        if self.pct is not None:
            v = max(0.0, min(100.0, self.pct))
            color = QColor(pal.danger if v >= 90 else pal.warning if v >= 75 else pal.success)
            fill = QRectF(bar.x(), bar.y(), max(6.0, bar.width() * v / 100), bar.height())
            p.setBrush(color)
            p.drawRoundedRect(fill, 3, 3)
        p.end()


class Dot(QWidget):
    COLORS = {"online": "success", "offline": "danger", "connecting": "warning"}

    def __init__(self, state: str = "unknown"):
        super().__init__()
        self.state = state
        self.setFixedSize(12, 12)

    def paintEvent(self, _e) -> None:
        pal = theme.current()
        c = QColor(getattr(pal, self.COLORS.get(self.state, "subtle")))
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        halo = QColor(c)
        halo.setAlpha(70)
        p.setPen(Qt.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QRectF(0, 0, 12, 12))
        p.setBrush(c)
        p.drawEllipse(QRectF(3, 3, 6, 6))
        p.end()


class ServerCard(Tile):
    def __init__(self, name: str, target: str, state: str, favorite: bool, latency: str, os_hint: str,
                 cpu: float | None, ram: float | None, disk: float | None,
                 on_terminal: Callable[[], None], on_sftp: Callable[[], None]):
        super().__init__("ServerTile")
        self._on_terminal = on_terminal
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Double-click to open a terminal")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(Chip("server", "accent" if state == "online" else "subtle", 38, 18))
        col = QVBoxLayout()
        col.setSpacing(0)
        row = QHBoxLayout()
        row.setSpacing(6)
        n = QLabel(name)
        n.setObjectName("ServerName")
        row.addWidget(n)
        if favorite:
            row.addWidget(IconLabel("star", "warning", 13))
        row.addStretch(1)
        col.addLayout(row)
        t = QLabel(target)
        t.setObjectName("ServerTarget")
        col.addWidget(t)
        top.addLayout(col, 1)
        status = QHBoxLayout()
        status.setSpacing(6)
        self.dot = Dot(state)
        status.addWidget(self.dot)
        s = QLabel({"online": latency or "Online", "offline": "Offline", "connecting": "Checking…"}.get(state, "Unknown"))
        s.setObjectName("StatusPill")
        s.setProperty("state", state)
        status.addWidget(s)
        w = QWidget()
        w.setLayout(status)
        top.addWidget(w, 0, Qt.AlignTop)
        lay.addLayout(top)
        meters = QVBoxLayout()
        meters.setSpacing(4)
        for label_text, value in (("CPU", cpu), ("RAM", ram), ("Disk", disk)):
            m = Meter(label_text)
            m.set_value(value)
            meters.addWidget(m)
        lay.addLayout(meters)
        if os_hint:
            h = QLabel(os_hint)
            h.setObjectName("ServerTarget")
            lay.addWidget(h)
        acts = QHBoxLayout()
        acts.setSpacing(8)
        term = QPushButton("Terminal")
        term.setProperty("variant", "primary")
        set_icon(term, "terminal", "accent_text", 15)
        term.clicked.connect(lambda _=False: on_terminal())
        sftp = QPushButton("Files")
        set_icon(sftp, "folder", "muted", 15)
        sftp.clicked.connect(lambda _=False: on_sftp())
        for b in (term, sftp):
            b.setCursor(Qt.PointingHandCursor)
            acts.addWidget(b, 1)
        lay.addLayout(acts)
        self.setMinimumWidth(270)

    def mouseDoubleClickEvent(self, _e) -> None:
        self._on_terminal()


class ResponsiveGrid(QWidget):
    """Lays its widgets out in as many columns as fit (``min_width`` each)."""

    def __init__(self, min_width: int = 300, spacing: int = 14, *, balanced: bool = False):
        super().__init__()
        self.min_width = min_width
        self.balanced = balanced
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(spacing)
        self.items: list[QWidget] = []
        self._cols = 0
        self._excluded: set[QWidget] = set()

    def set_widgets(self, widgets: list[QWidget]) -> None:
        for w in self.items:
            self.grid.removeWidget(w)
            w.deleteLater()
        self.items = list(widgets)
        self._excluded.clear()
        self._cols = -1
        self._relayout()

    def set_item_visible(self, widget: QWidget, visible: bool) -> None:
        if visible == (widget not in self._excluded):
            return
        if visible:
            self._excluded.discard(widget)
        else:
            self._excluded.add(widget)
        widget.setVisible(visible)
        self._cols = -1
        self._relayout()

    def _relayout(self) -> None:
        items = [w for w in self.items if w not in self._excluded]
        cols = max(1, (self.width() + self.grid.spacing()) // (self.min_width + self.grid.spacing()))
        cols = min(cols, len(items))
        if self.balanced and cols:
            rows = (len(items) + cols - 1) // cols
            cols = (len(items) + rows - 1) // rows
        if cols == self._cols:
            return
        self._cols = cols
        for w in self.items:
            self.grid.removeWidget(w)
        for i, w in enumerate(items):
            self.grid.addWidget(w, i // cols, i % cols)
        for c in range(self.grid.columnCount()):
            self.grid.setColumnStretch(c, 1 if c < cols else 0)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._relayout()


class Sparkline(QWidget):
    """Filled line chart of recent values (0–100, or auto-scaled when ``auto`` is set)."""

    def __init__(self, color: str, second: str | None = None, auto: bool = False, points: int = 40):
        super().__init__()
        self.color, self.second, self.auto, self.points = color, second, auto, points
        self.a: list[float] = []
        self.b: list[float] = []
        self.setFixedHeight(48)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def push(self, a: float | None, b: float | None = None) -> None:
        self.a = (self.a + [a or 0.0])[-self.points:]
        if self.second is not None:
            self.b = (self.b + [b or 0.0])[-self.points:]
        self.update()

    def paintEvent(self, _e) -> None:
        pal = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 4, -4, -4)
        grid = QColor(pal.border)
        grid.setAlphaF(0.6)
        p.setPen(QPen(grid, 1, Qt.DashLine))
        for frac in (0.5,):
            y = r.top() + r.height() * frac
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        top = 100.0
        if self.auto:
            top = max([1.0] + self.a + self.b) * 1.15
        for series, color in ((self.b, self.second), (self.a, self.color)):
            if not series or color is None:
                continue
            step = r.width() / max(1, len(series) - 1)
            x0 = r.right() - step * (len(series) - 1)
            pts = [QPointF(x0 + i * step, r.bottom() - r.height() * min(1.0, v / top)) for i, v in enumerate(series)]
            line = QPainterPath(pts[0])
            for pt in pts[1:]:
                line.lineTo(pt)
            area = QPainterPath(line)
            area.lineTo(pts[-1].x(), r.bottom())
            area.lineTo(pts[0].x(), r.bottom())
            area.closeSubpath()
            g = QLinearGradient(0, r.top(), 0, r.bottom())
            c1, c2 = QColor(color), QColor(color)
            c1.setAlphaF(0.35)
            c2.setAlphaF(0.02)
            g.setColorAt(0, c1)
            g.setColorAt(1, c2)
            p.fillPath(area, g)
            p.setPen(QPen(QColor(color), 1.8))
            p.setBrush(Qt.NoBrush)
            p.drawPath(line)
            p.setBrush(QColor(color))
            p.setPen(Qt.NoPen)
            p.drawEllipse(pts[-1], 2.8, 2.8)
        p.end()


class PcTile(QFrame):
    """Task Manager-style tile: icon · title · big value · detail lines · sparkline."""

    def __init__(self, icon: str, title: str, color: str, second: str | None = None, auto: bool = False):
        super().__init__()
        self.setObjectName("PcTile")
        self.setAttribute(Qt.WA_StyledBackground, True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(7)
        head.addWidget(Chip(icon, color, 28, 16))
        t = QLabel(title)
        t.setObjectName("ActionTitle")
        head.addWidget(t)
        head.addStretch(1)
        self.badge = QLabel("")
        self.badge.setObjectName("TileCaption")
        head.addWidget(self.badge)
        lay.addLayout(head)
        self.value = QLabel("—")
        self.value.setObjectName("PcValue")
        lay.addWidget(self.value)
        self.chart = Sparkline(color, second, auto)
        lay.addWidget(self.chart)
        self.detail = QLabel("")
        self.detail.setObjectName("TileCaption")
        self.detail.setWordWrap(True)
        self.detail.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        lay.addWidget(self.detail, 1)

    def set(self, value: str, detail: str = "", badge: str = "") -> None:
        self.value.setText(value)
        self.detail.setText(detail)
        self.setToolTip(detail)
        self.badge.setText(badge)
