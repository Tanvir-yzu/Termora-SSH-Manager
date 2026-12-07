"""Base class and shared helpers for pages."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QVBoxLayout, QWidget

from app.ui.themes import theme

if TYPE_CHECKING:  # pragma: no cover
    from app.ui.main_window import MainWindow


class Page(QWidget):
    key = ""
    title = ""

    def __init__(self, shell: "MainWindow"):
        super().__init__()
        self.shell = shell
        self.ctx = shell.ctx
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(30, 26, 30, 22)
        self.root.setSpacing(18)

    def on_show(self) -> None:
        """Called whenever the page becomes visible."""

    def on_theme_changed(self) -> None:
        """Re-apply palette-dependent styling."""

    def shutdown(self) -> None:
        """Release resources before the application exits."""

    def toast(self, msg: str, level: str = "info") -> None:
        self.ctx.bus.toast.emit(msg, level)


_dot_cache: dict[tuple[str, int], QIcon] = {}


def dot_icon(state: str, size: int = 10) -> QIcon:
    role = {"online": "success", "offline": "danger", "connecting": "warning", "connected": "success",
            "error": "danger"}.get(state, "subtle")
    color = getattr(theme.current(), role)
    key = (color, size)
    if key not in _dot_cache:
        px = QPixmap(size * 2, size * 2)
        px.fill(Qt.transparent)
        p = QPainter(px)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(size // 2, size // 2, size, size)
        p.end()
        _dot_cache[key] = QIcon(px)
    return _dot_cache[key]
