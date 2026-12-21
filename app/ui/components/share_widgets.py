"""Illustrations and compact file and activity rows for LAN Share."""
from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QWidget

from app.ui.components import icons
from app.ui.themes import theme

DETAIL = Qt.UserRole + 2
TRAILING = Qt.UserRole + 3
KIND = Qt.UserRole + 4

_SYMBOLS = {
    "folder": ("folder", "warning"), "image": ("image", "purple"), "video": ("play", "danger"),
    "audio": ("volume-up", "cyan"), "archive": ("package", "warning"), "pdf": ("file", "danger"),
    "code": ("braces", "cyan"), "sheet": ("chart", "success"), "app": ("package", "purple"),
    "upload": ("download", "success"), "download": ("eye", "cyan"), "session": ("wifi", "accent"),
    "internet": ("globe", "purple"),
}


class ShareRows(QStyledItemDelegate):
    """A two-line file row or a single activity entry with the time aligned right."""

    def __init__(self, parent, *, compact=False):
        super().__init__(parent)
        self.compact = compact
        self._images = {}

    def sizeHint(self, option, index):
        return QSize(0, 40 if self.compact else 62)

    def paint(self, painter, option, index):
        pal = theme.current()
        r = option.rect.adjusted(0, 2, 0, -2)
        selected = option.state & QStyle.State_Selected
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        if selected or option.state & QStyle.State_MouseOver:
            fill = QColor(pal.accent if selected else pal.hover)
            if selected:
                fill.setAlpha(48)
            painter.setBrush(fill)
            painter.drawRoundedRect(r, 10, 10)
        symbol, role = _SYMBOLS.get(index.data(KIND), ("file", "accent"))
        color = getattr(pal, role)
        size, side = (15, 28) if self.compact else (19, 38)
        key = (symbol, color, size)
        if key not in self._images:
            self._images[key] = icons.pixmap(*key)
        x, cy = r.x() + 7, r.center().y()
        tint = QColor(color)
        tint.setAlpha(38)
        painter.setBrush(tint)
        painter.drawRoundedRect(QRect(x, cy - side // 2, side, side), 9, 9)
        painter.drawPixmap(x + (side - size) // 2, cy - size // 2, self._images[key])
        x += side + 11
        small = QFont(option.font)
        small.setPointSizeF(9)
        title = QFont(option.font)
        if not self.compact:
            title.setWeight(QFont.DemiBold)
        trailing = index.data(TRAILING) or ""
        width = QFontMetrics(small).horizontalAdvance(trailing) + 4
        right = r.right() - width - 10
        room = max(0, right - x - 12)
        painter.setFont(small)
        painter.setPen(QColor(pal.muted))
        painter.drawText(QRect(right, cy - 11, width, 22), Qt.AlignRight | Qt.AlignVCenter, trailing)
        if not self.compact:
            detail = QFontMetrics(small).elidedText(index.data(DETAIL) or "", Qt.ElideMiddle, room)
            painter.drawText(QRect(x, cy + 1, room, 21), Qt.AlignLeft | Qt.AlignVCenter, detail)
        painter.setFont(title)
        painter.setPen(QColor(pal.text))
        name = QFontMetrics(title).elidedText(index.data() or "", Qt.ElideRight, room)
        painter.drawText(QRect(x, cy - (11 if self.compact else 21), room, 22), Qt.AlignLeft | Qt.AlignVCenter, name)
        painter.restore()


class ShareArt(QWidget):
    """Small scalable illustrations for the drop target and inactive QR panel."""

    def __init__(self, *, phone=False):
        super().__init__()
        self.phone = phone
        self.setFixedSize(204, 134 if phone else 108)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(self.width() / 2, self.height() / 2)
        ink = QColor("#9bd8ff" if self.phone else theme.current().accent)
        for radius in (50, 68, 86):
            ink.setAlpha(42)
            p.setPen(QPen(ink, 1))
            p.drawEllipse(QRectF(-radius, -radius * .6, radius * 2, radius * 1.2))
        if self.phone:
            p.setPen(QPen(QColor("#bbd8ff"), 2))
            p.setBrush(QColor("#091833"))
            p.drawRoundedRect(QRectF(-31, -55, 62, 110), 13, 13)
            glass = QLinearGradient(-26, -50, 26, 50)
            glass.setColorAt(0, QColor("#2654bf"))
            glass.setColorAt(1, QColor("#4d35a3"))
            p.setPen(Qt.NoPen)
            p.setBrush(glass)
            p.drawRoundedRect(QRectF(-26, -50, 52, 100), 9, 9)
            p.setBrush(QColor("#091833"))
            p.drawRoundedRect(QRectF(-9, -47, 18, 4), 2, 2)
            p.setBrush(QColor("#bcd9ff"))
            p.drawRoundedRect(QRectF(-10, 43, 20, 2), 1, 1)
            p.drawPixmap(-16, -16, icons.pixmap("wifi", "#ffffff", 32))
            for x, y, glyph, color in ((-53, 17, "image", "#1182b3"), (51, -18, "file", "#7156ed")):
                p.setBrush(QColor(color))
                p.setPen(QPen(QColor("#94c9ff"), 1))
                p.drawRoundedRect(QRectF(x - 16, y - 16, 32, 32), 9, 9)
                p.drawPixmap(x - 9, y - 9, icons.pixmap(glyph, "#ffffff", 18))
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#2854bc"))
            p.drawRoundedRect(QRectF(-44, -29, 43, 23), 7, 7)
            p.drawRoundedRect(QRectF(-44, -21, 88, 56), 8, 8)
            for angle, color in ((-10, "#9ac6ff"), (9, "#e1eeff")):
                p.save()
                p.rotate(angle)
                p.setBrush(QColor(color))
                p.drawRoundedRect(QRectF(-32, -34, 64, 48), 6, 6)
                p.restore()
            front = QLinearGradient(0, -14, 0, 36)
            front.setColorAt(0, QColor("#68baff"))
            front.setColorAt(1, QColor("#3169ef"))
            p.setBrush(front)
            p.drawRoundedRect(QRectF(-47, -14, 94, 51), 9, 9)
            p.drawPixmap(-12, -1, icons.pixmap("upload", "#ffffff", 24))
        p.end()
