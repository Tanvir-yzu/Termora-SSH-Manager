"""Compact, sortable SSH profile rows and server filters."""
from __future__ import annotations

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
)

from app.ui.components import icons
from app.ui.components.dashboard_widgets import Chip
from app.ui.themes import theme

COLS = ("Status", "Server", "Host", "Port", "User", "Auth", "Group", "Last connected")
TARGET = Qt.UserRole + 1
FAVORITE = Qt.UserRole + 2
STATE = Qt.UserRole + 3
STATES = {"online": ("Online", "success"), "offline": ("Offline", "danger"),
          "unknown": ("Unchecked", "muted")}


class ServerFilter(QPushButton):
    def __init__(self, title, glyph, color):
        super().__init__()
        self.setObjectName("ServerFilter")
        self.setAccessibleName(title)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(64)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(8)
        self.icon_chip = Chip(glyph, color, 30, 16)
        row.addWidget(self.icon_chip)
        self.title = QLabel(title)
        self.title.setObjectName("FilterTitle")
        row.addWidget(self.title, 1)
        self.value = QLabel("0")
        self.value.setObjectName("FilterCount")
        row.addWidget(self.value)
        for child in (self.icon_chip, self.title, self.value):
            child.setAttribute(Qt.WA_TransparentForMouseEvents)

    def set_count(self, count):
        self.value.setText(str(count))
        self.setAccessibleDescription(str(count))
        self._fit_icon()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_icon()

    def _fit_icon(self):
        required = self.title.sizeHint().width() + self.value.sizeHint().width() + 24 + 16 + 30
        self.icon_chip.setVisible(self.width() >= required)


class _ProfileDelegate(QStyledItemDelegate):
    def __init__(self, parent):
        super().__init__(parent)
        self._images = {}

    def _glyph(self, name, color, size):
        key = (name, color, size)
        if key not in self._images:
            self._images[key] = icons.pixmap(*key)
        return self._images[key]

    def paint(self, p, option, index):
        pal = theme.current()
        r = option.rect
        cy = r.center().y()
        x = r.left() + 10
        text = str(index.data() or "")
        selected = bool(option.state & QStyle.State_Selected)
        p.save()
        p.setClipRect(r)
        p.setRenderHint(QPainter.Antialiasing)
        if selected:
            # Start from an opaque surface so Qt's selection color doesn't tint the badges.
            p.fillRect(r, QColor(pal.surface))
            fill = QColor(pal.accent)
            fill.setAlpha(39 if pal.name == "dark" else 24)
            p.fillRect(r, fill)
        elif option.state & QStyle.State_MouseOver:
            p.fillRect(r, QColor(pal.hover))
        p.setPen(QColor(pal.border))
        p.drawLine(r.bottomLeft(), r.bottomRight())

        def draw(value, rect, color, *, bold=False, small=False):
            font = QFont(option.font)
            if bold:
                font.setWeight(QFont.DemiBold)
            if small:
                font.setPointSizeF(9)
            p.setFont(font)
            p.setPen(QColor(color))
            value = QFontMetrics(font).elidedText(value, Qt.ElideRight, max(0, rect.width()))
            p.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, value)

        if index.column() == 1:
            if selected:
                p.fillRect(QRect(r.left(), cy - 20, 3, 40), QColor(pal.accent))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(pal.surface if selected else pal.surface2))
            p.drawRoundedRect(QRect(x, cy - 18, 36, 36), 10, 10)
            p.drawPixmap(x + 9, cy - 9, self._glyph("server", pal.accent if selected else pal.muted, 18))
            x += 47
            available = r.right() - x - 6
            if index.data(FAVORITE):
                p.drawPixmap(x, cy - 16, self._glyph("star", pal.warning, 14))
                draw(text, QRect(x + 19, cy - 20, available - 19, 21), pal.text, bold=True)
            else:
                draw(text, QRect(x, cy - 20, available, 21), pal.text, bold=True)
            draw(index.data(TARGET) or "", QRect(x, cy + 1, available, 20), pal.muted, small=True)
        elif index.column() == 0:
            name, role = STATES.get(index.data(STATE), STATES["unknown"])
            color = getattr(pal, role)
            tint = QColor(color)
            tint.setAlpha(32)
            p.setPen(Qt.NoPen)
            p.setBrush(tint)
            width = {"Online": 74, "Offline": 76, "Unchecked": 98}[name]
            p.drawRoundedRect(QRect(x, cy - 13, width, 26), 13, 13)
            p.setBrush(QColor(color))
            p.drawEllipse(QRect(x + 10, cy - 3, 7, 7))
            ink = QColor(color).lighter(135) if pal.name == "dark" else QColor(color).darker(135)
            draw(name, QRect(x + 23, cy - 13, width - 23, 26), ink, small=True, bold=True)
        else:
            if index.column() in (5, 6):
                glyph = "folder" if index.column() == 6 else "key"
                p.drawPixmap(x, cy - 7, self._glyph(glyph, pal.muted, 14))
                x += 20
            draw(text, QRect(x, r.top(), r.right() - x - 5, r.height()), pal.muted, small=True)
        p.restore()


class ServerTable(QTableWidget):
    def __init__(self):
        super().__init__(0, len(COLS))
        self.setObjectName("ServerTable")
        self.setAccessibleName("Saved SSH servers")
        self.setItemDelegate(_ProfileDelegate(self))
        self.setHorizontalHeaderLabels(COLS)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(66)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setShowGrid(False)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        head = self.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        head.setSectionResizeMode(QHeaderView.Fixed)
        head.setSectionResizeMode(1, QHeaderView.Stretch)
        head.moveSection(1, 0)
        head.moveSection(6, 5)
        # Address fields are drawn under the name. Keep their numeric/text sort keys.
        for col in (2, 3, 4):
            self.hideColumn(col)
        for col, size in ((0, 116), (5, 116), (6, 124), (7, 142)):
            head.resizeSection(col, size)
        self.sortItems(1, Qt.AscendingOrder)
        self.setSortingEnabled(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # The inspector always exposes these fields, even with a narrow list.
        for col, threshold in ((6, 460), (5, 585), (7, 745)):
            self.setColumnHidden(col, self.viewport().width() < threshold)
