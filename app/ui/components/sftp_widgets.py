"""Presentation helpers for the two SFTP file panes."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget

from app.ui.components import icons
from app.ui.themes import theme


class FileColumns(QObject):
    """Keep the name readable as the file pane or navigation sidebar resizes."""

    def __init__(self, view, thresholds):
        super().__init__(view)
        self.view = view
        self.thresholds = thresholds
        self.show_all = False
        view.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self.fit()
        return False

    def fit(self):
        width = self.view.viewport().width()
        for col, threshold in self.thresholds.items():
            self.view.setColumnHidden(col, not self.show_all and width < threshold)

    def add_option(self, menu):
        action = menu.addAction("Always show all columns")
        action.setCheckable(True)
        action.setChecked(self.show_all)
        action.toggled.connect(self._toggle)

    def _toggle(self, checked):
        self.show_all = checked
        self.fit()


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


class ConnectionArt(QWidget):
    """An idle SFTP connection, drawn at the display's native scale."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(264, 116)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        pal = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(pal.border_strong), 2, Qt.DotLine, Qt.RoundCap))
        p.drawLine(46, 58, 218, 58)
        for x, glyph, color in ((46, "monitor", pal.accent), (218, "server", pal.cyan)):
            tint = QColor(color)
            tint.setAlpha(22)
            p.setPen(Qt.NoPen)
            p.setBrush(tint)
            p.drawEllipse(QRectF(x - 46, 12, 92, 92))
            p.setPen(QPen(QColor(pal.border_strong), 1))
            p.setBrush(QColor(pal.surface2))
            p.drawRoundedRect(QRectF(x - 34, 24, 68, 68), 20, 20)
            p.drawPixmap(x - 17, 41, icons.pixmap(glyph, color, 34))
        gradient = QLinearGradient(112, 38, 152, 78)
        gradient.setColorAt(0, QColor("#579bff"))
        gradient.setColorAt(1, QColor("#4946db"))
        p.setPen(Qt.NoPen)
        p.setBrush(gradient)
        p.drawEllipse(QRectF(112, 38, 40, 40))
        p.drawPixmap(122, 48, icons.pixmap("lock", "#ffffff", 20))
        p.end()
