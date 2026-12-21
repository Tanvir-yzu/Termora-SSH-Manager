"""Reusable UI building blocks."""
from __future__ import annotations

from typing import Callable, Iterable

from PySide6.QtCore import (QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRectF, QSize, Qt, QTimer,
                            QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout,
                               QLabel, QLineEdit, QProgressBar, QPushButton, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from app.ui.components import icons
from app.ui.themes import theme

# ---------------------------------------------------------------------------------- formatting


def fmt_bytes(n: float | int | None, suffix: str = "") -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}{suffix}" if unit == "B" else f"{n:.1f} {unit}{suffix}"
        n /= 1024
    return f"{n:.1f} TB{suffix}"


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    s = int(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def fmt_pct(v: float | None) -> str:
    return "—" if v is None else f"{v:.0f}%"


def level_for(pct: float | None) -> str:
    if pct is None:
        return "ok"
    return "crit" if pct >= 90 else "warn" if pct >= 75 else "ok"


def repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()

# ---------------------------------------------------------------------------------- icons on widgets


def set_icon(w: QAbstractButton, name: str, role: str = "muted", size: int = 16) -> None:
    """Attach a theme-aware icon; ``retint`` re-renders it when the theme changes."""
    w.setProperty("osmIconName", name)
    w.setProperty("osmIconRole", role)
    w.setProperty("osmIconSize", size)
    color = getattr(theme.current(), role, theme.current().muted)
    w.setIcon(icons.icon(name, color, size))
    w.setIconSize(QSize(size, size))


def retint(root: QWidget) -> None:
    for w in root.findChildren(QAbstractButton):
        name = w.property("osmIconName")
        if name:
            set_icon(w, name, w.property("osmIconRole") or "muted", int(w.property("osmIconSize") or 16))
    for w in root.findChildren(IconLabel):
        w.refresh()


def button(text: str = "", icon_name: str | None = None, variant: str | None = None,
           tooltip: str | None = None, on_click: Callable[[], None] | None = None,
           icon_role: str | None = None) -> QPushButton:
    b = QPushButton(text)
    b.setCursor(Qt.PointingHandCursor)
    if variant:
        b.setProperty("variant", variant)
    if icon_name:
        role = icon_role or ("accent_text" if variant == "primary" else "danger" if variant == "danger" else "muted")
        set_icon(b, icon_name, role)
    if tooltip:
        b.setToolTip(tooltip)
    if on_click:
        b.clicked.connect(lambda _=False: on_click())
    return b


def tool_button(icon_name: str, tooltip: str, on_click: Callable[[], None] | None = None,
                role: str = "muted") -> QToolButton:
    b = QToolButton()
    b.setProperty("variant", "ghost")
    b.setCursor(Qt.PointingHandCursor)
    b.setToolTip(tooltip)
    b.setAutoRaise(True)
    set_icon(b, icon_name, role)
    if on_click:
        b.clicked.connect(lambda _=False: on_click())
    return b


class IconLabel(QLabel):
    def __init__(self, name: str, role: str = "muted", size: int = 18, parent: QWidget | None = None):
        super().__init__(parent)
        self._name, self._role, self._size = name, role, size
        self.setFixedSize(size, size)
        self.refresh()

    def set_role(self, role: str) -> None:
        self._role = role
        self.refresh()

    def set_icon(self, name: str, role: str | None = None) -> None:
        self._name = name
        if role:
            self._role = role
        self.refresh()

    def refresh(self) -> None:
        color = getattr(theme.current(), self._role, self._role if self._role.startswith("#") else theme.current().muted)
        self.setPixmap(icons.pixmap(self._name, color, self._size))

# ---------------------------------------------------------------------------------- containers


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None, flat: bool = False, margins: int = 16, spacing: int = 10):
        super().__init__(parent)
        self.setObjectName("CardFlat" if flat else "Card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(margins, margins, margins, margins)
        self.lay.setSpacing(spacing)


def label(text: str = "", role: str | None = None, wrap: bool = False, selectable: bool = False) -> QLabel:
    lb = QLabel(text)
    if role:
        lb.setProperty("role", role)
    if wrap:
        lb.setWordWrap(True)
    if selectable:
        lb.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    return lb


def hbox(*widgets: QWidget | int | None, spacing: int = 8, margins: int = 0) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(margins, margins, margins, margins)
    for w in widgets:
        if w is None:
            lay.addStretch(1)
        elif isinstance(w, int):
            lay.addSpacing(w)
        else:
            lay.addWidget(w)
    return lay


class ShortLabel(QLabel):
    """Keep long paths, transfer names and errors available on hover."""

    def __init__(self, text="", role="muted"):
        super().__init__()
        self.setProperty("role", role)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text):
        self._full_text = text
        self.setToolTip(text)
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        super().setText(self.fontMetrics().elidedText(self._full_text, Qt.ElideMiddle, self.contentsRect().width()))


class PageHeader(QWidget):
    def __init__(self, title: str, subtitle: str = "", actions: Iterable[QWidget] = ()):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 4)
        self.text_layout = col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("PageTitle")
        col.addWidget(t)
        self.subtitle = QLabel(subtitle)
        self.subtitle.setObjectName("PageSubtitle")
        self.subtitle.setVisible(bool(subtitle))
        col.addWidget(self.subtitle)
        lay.addLayout(col, 1)
        self.actions_layout = QHBoxLayout()
        self.actions_layout.setSpacing(8)
        for a in actions:
            self.actions_layout.addWidget(a)
        lay.addLayout(self.actions_layout)


class StatCard(Card):
    def __init__(self, icon_name: str, title: str, value: str = "—", role: str = "accent",
                 on_click: Callable[[], None] | None = None, *, compact: bool = False):
        super().__init__(margins=16, spacing=6)
        self._role = role
        self._on_click = on_click
        self.installEventFilter(self)
        if on_click:
            self.setCursor(Qt.PointingHandCursor)
        self._count = QVariantAnimation(self)
        self._count.setDuration(380)
        self._count.setEasingCurve(QEasingCurve.OutCubic)
        self._count.valueChanged.connect(lambda x: self.value.setText(str(int(x))))
        top = QHBoxLayout()
        top.setSpacing(8)
        self.icon = IconLabel(icon_name, role, 18)
        badge = QFrame()
        badge.setFixedSize(36, 36)
        bl = QHBoxLayout(badge)
        bl.setContentsMargins(9, 9, 9, 9)
        bl.addWidget(self.icon)
        self._badge = badge
        self.refresh_theme()
        top.addWidget(badge)
        self.lay.addLayout(top)
        self.value = QLabel(value)
        self.value.setObjectName("StatValue")
        self.title = QLabel(title)
        self.title.setObjectName("StatLabel")
        if compact:
            self.setProperty("compact", True)
            self.lay.setContentsMargins(14, 10, 14, 10)
            top.setSpacing(12)
            text = QVBoxLayout()
            text.setSpacing(0)
            text.addWidget(self.value)
            text.addWidget(self.title)
            top.addLayout(text, 1)
        else:
            top.addStretch(1)
            self.lay.addWidget(self.value)
            self.lay.addWidget(self.title)
            self.setMinimumWidth(170)

    def set_value(self, v: str) -> None:
        if v == self.value.text():
            return
        self._count.stop()
        try:
            start, end = int(self.value.text()), int(v)
        except ValueError:
            self.value.setText(v)
            return
        self._count.setStartValue(start)
        self._count.setEndValue(end)
        self._count.start()

    def eventFilter(self, obj, ev):
        if obj is self and ev.type() in (QEvent.Enter, QEvent.Leave):
            self.setProperty("hover", ev.type() == QEvent.Enter)
            repolish(self)
        return super().eventFilter(obj, ev)

    def mouseReleaseEvent(self, ev) -> None:
        if self._on_click and ev.button() == Qt.LeftButton and self.rect().contains(ev.position().toPoint()):
            self._on_click()
        super().mouseReleaseEvent(ev)

    def refresh_theme(self) -> None:
        p = theme.current()
        if self._role == "accent":
            bg = p.accent_soft
        elif self._role == "danger":
            bg = p.danger_soft
        else:
            c = QColor(getattr(p, self._role, p.muted))
            bg = f"rgba({c.red()},{c.green()},{c.blue()},0.14)"
        self._badge.setStyleSheet(f"QFrame {{background: {bg}; border-radius: 10px;}} QLabel {{background: transparent;}}")


class StatusDot(QWidget):
    COLORS = {"online": "success", "offline": "danger", "connecting": "warning", "unknown": "subtle",
              "connected": "success", "disconnected": "subtle", "error": "danger"}

    def __init__(self, state: str = "unknown", size: int = 10, parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self.setFixedSize(size + 4, size + 4)
        self._size = size

    def set_state(self, state: str) -> None:
        self._state = state
        self.setToolTip(state.capitalize())
        self.update()

    @property
    def state(self) -> str:
        return self._state

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QColor(getattr(theme.current(), self.COLORS.get(self._state, "subtle")))
        halo = QColor(c)
        halo.setAlpha(60)
        p.setPen(Qt.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QRectF(0, 0, self._size + 4, self._size + 4))
        p.setBrush(c)
        p.drawEllipse(QRectF(2, 2, self._size, self._size))
        p.end()


class Spinner(QWidget):
    """Small indeterminate loading indicator."""

    def __init__(self, size: int = 16, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._timer = QTimer(self, interval=40, timeout=self._tick)
        self.hide()

    def _tick(self) -> None:
        self._angle = (self._angle + 30) % 360
        self.update()

    def start(self) -> None:
        self.show()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(theme.current().accent), 2.2)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        r = QRectF(2, 2, self.width() - 4, self.height() - 4)
        p.drawArc(r, -self._angle * 16, 270 * 16)
        p.end()


class MetricBar(QWidget):
    """Label + value + coloured progress bar."""

    def __init__(self, title: str, icon_name: str | None = None):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        row = QHBoxLayout()
        row.setSpacing(6)
        if icon_name:
            row.addWidget(IconLabel(icon_name, "muted", 14))
        self.title = label(title, "muted")
        row.addWidget(self.title)
        row.addStretch(1)
        self.value = QLabel("—")
        self.value.setStyleSheet("font-weight: 600;")
        row.addWidget(self.value)
        lay.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setFixedHeight(7)
        self.bar.setTextVisible(False)
        lay.addWidget(self.bar)

    def set(self, pct: float | None, text: str | None = None) -> None:
        self.value.setText(text if text is not None else fmt_pct(pct))
        self.bar.setValue(int((pct or 0) * 10))
        lv = level_for(pct)
        if self.bar.property("level") != lv:
            self.bar.setProperty("level", lv)
            repolish(self.bar)


class EmptyState(QWidget):
    def __init__(self, icon_name: str, title: str, text: str = "", action: QWidget | None = None):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        lay.setSpacing(8)
        ic = IconLabel(icon_name, "subtle", 40)
        lay.addWidget(ic, 0, Qt.AlignHCenter)
        t = label(title, "h2")
        t.setAlignment(Qt.AlignCenter)
        lay.addWidget(t)
        if text:
            d = label(text, "muted", wrap=True)
            d.setAlignment(Qt.AlignCenter)
            d.setMinimumWidth(320)
            d.setMaximumWidth(460)
            lay.addWidget(d, 0, Qt.AlignHCenter)
        if action:
            lay.addSpacing(6)
            lay.addWidget(action, 0, Qt.AlignHCenter)


class SearchEdit(QLineEdit):
    def __init__(self, placeholder: str = "Search…"):
        super().__init__()
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)
        self._act = self.addAction(icons.icon("search", theme.current().subtle, 16), QLineEdit.LeadingPosition)


# ---------------------------------------------------------------------------------- toasts

class Toast(QFrame):
    closed = Signal()
    LEVEL_ICON = {"info": ("info", "accent"), "success": ("check", "success"),
                  "warning": ("alert", "warning"), "error": ("alert", "danger")}

    def __init__(self, parent: QWidget, message: str, level: str = "info", timeout: int = 3800):
        super().__init__(parent)
        self.setObjectName("Toast")
        self.setAttribute(Qt.WA_StyledBackground)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 11, 10, 11)
        lay.setSpacing(10)
        name, role = self.LEVEL_ICON.get(level, self.LEVEL_ICON["info"])
        lay.addWidget(IconLabel(name, role, 18), 0, Qt.AlignTop)
        text = QLabel(message)
        text.setWordWrap(True)
        text.setMaximumWidth(360)
        text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        lay.addWidget(text, 1)
        close = tool_button("x", "Dismiss", self.dismiss)
        lay.addWidget(close, 0, Qt.AlignTop)
        bar = QFrame(self)
        bar.setStyleSheet(f"background: {getattr(theme.current(), role)}; border-radius: 2px;")
        bar.setGeometry(0, 10, 3, 24)
        self._fx = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._fx)
        self._anim = QPropertyAnimation(self._fx, b"opacity", self)
        self._anim.setDuration(180)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.start()
        QTimer.singleShot(timeout, self.dismiss)
        self._closing = False

    def dismiss(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._anim.stop()
        self._anim.setStartValue(self._fx.opacity())
        self._anim.setEndValue(0.0)
        self._anim.finished.connect(self._done)
        self._anim.start()

    def _done(self) -> None:
        self.hide()
        self.closed.emit()
        self.deleteLater()


class ToastManager:
    def __init__(self, host: QWidget):
        self.host = host
        self.toasts: list[Toast] = []

    def show(self, message: str, level: str = "info") -> None:
        t = Toast(self.host, message, level, timeout=6000 if level in ("error", "warning") else 3600)
        t.closed.connect(lambda: self._remove(t))
        t.adjustSize()
        t.show()
        t.raise_()
        self.toasts.append(t)
        if len(self.toasts) > 4:
            self.toasts[0].dismiss()
        self.layout()

    def _remove(self, t: Toast) -> None:
        if t in self.toasts:
            self.toasts.remove(t)
        self.layout()

    def layout(self) -> None:
        y = self.host.height() - 46
        for t in reversed(self.toasts):
            t.adjustSize()
            y -= t.height()
            t.move(QPoint(self.host.width() - t.width() - 22, y))
            y -= 10

# ---------------------------------------------------------------------------------- dialogs


class ConfirmDialog(QDialog):
    def __init__(self, parent: QWidget | None, title: str, text: str, confirm_text: str = "Confirm",
                 danger: bool = False, detail: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(440)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconLabel("alert" if danger else "info", "danger" if danger else "accent", 24), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(label(title, "h2"))
        body = label(text, wrap=True, selectable=True)
        col.addWidget(body)
        if detail:
            d = label(detail, "muted", wrap=True, selectable=True)
            col.addWidget(d)
        head.addLayout(col, 1)
        lay.addLayout(head)
        cancel = button("Cancel", on_click=self.reject)
        ok = button(confirm_text, variant="danger" if danger else "primary", on_click=self.accept)
        ok.setDefault(not danger)
        cancel.setDefault(danger)
        lay.addLayout(hbox(None, cancel, ok))


def confirm(parent: QWidget | None, title: str, text: str, confirm_text: str = "Confirm",
            danger: bool = False, detail: str = "") -> bool:
    return ConfirmDialog(parent, title, text, confirm_text, danger, detail).exec() == QDialog.Accepted


def error_text(e: BaseException) -> str:
    return getattr(e, "user_message", None) or str(e) or e.__class__.__name__


def show_error(parent: QWidget | None, title: str, e: BaseException | str) -> None:
    msg = e if isinstance(e, str) else error_text(e)
    detail = "" if isinstance(e, str) else (getattr(e, "detail", "") or "")
    d = ConfirmDialog(parent, title, msg, "OK", danger=True, detail=detail[:1500])
    for b in d.findChildren(QPushButton):
        if b.text() == "Cancel":
            b.hide()
    d.exec()


def expanding() -> QWidget:
    w = QWidget()
    w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    return w
