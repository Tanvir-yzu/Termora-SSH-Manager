"""Session launcher shown while the terminal workspace has no tabs."""
from __future__ import annotations

import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.terminal.profiles import available_local_profiles
from app.ui.components.dashboard_widgets import Chip, Hero, ResponsiveGrid, hero_button
from app.ui.components.terminal_pane import ElidedLabel
from app.ui.components.widgets import Card, IconLabel, StatusDot, button, label


class _PromptArt(QWidget):
    """Small vector terminal illustration for the launch banner."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(206, 120)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(174, 209, 255, 110), 1))
        p.setBrush(QColor(107, 158, 255, 80))
        p.drawRoundedRect(QRectF(34, 5, 160, 96), 13, 13)
        p.setBrush(QColor(7, 21, 54, 242))
        p.drawRoundedRect(QRectF(12, 19, 161, 96), 13, 13)
        p.setPen(QPen(QColor(134, 184, 255, 68), 1))
        p.drawLine(12, 45, 173, 45)
        p.setPen(Qt.NoPen)
        for i, color in enumerate(("#ff9099", "#ffce72", "#47e9bd")):
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(29 + 12 * i, 32), 3.2, 3.2)
        p.setPen(QPen(QColor("#61efda"), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline([QPointF(34, 66), QPointF(49, 80), QPointF(34, 94)])
        p.drawLine(60, 94, 82, 94)
        p.end()


def _keycap(text: str) -> QLabel:
    key = QLabel(text.replace("+", " + "))
    key.setObjectName("TerminalKey")
    return key


class TerminalStart(QScrollArea):
    def __init__(self, page, shortcuts):
        super().__init__()
        self.page = page
        self.setMinimumWidth(392)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("ScrollContent")
        self.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 4, 4, 10)
        layout.setSpacing(16)

        banner = Hero()
        row = QHBoxLayout(banner)
        row.setContentsMargins(26, 18, 32, 18)
        col = QVBoxLayout()
        col.setSpacing(5)
        title = QLabel("Start a session")
        title.setObjectName("HeroTitle")
        col.addWidget(title)
        sub = label("Open a local shell or connect to a saved server.", wrap=True)
        sub.setObjectName("HeroText")
        col.addWidget(sub)
        col.addSpacing(10)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.ssh = hero_button("Connect via SSH", "plug", True, self._connect)
        actions.addWidget(self.ssh)
        actions.addWidget(hero_button("Open folder", "folder", False, self._folder))
        actions.addStretch()
        col.addLayout(actions)
        row.addLayout(col, 1)
        self.art = _PromptArt()
        row.addWidget(self.art)
        layout.addWidget(banner)

        layout.addWidget(label("Local shells", "h2"))
        profiles = ResponsiveGrid(min_width=181, spacing=12, balanced=True)
        kinds = {"powershell": ("terminal", "accent"), "cmd": ("monitor", "teal"),
                 "pwsh": ("terminal", "sky"), "bash": ("braces", "orange"),
                 "termora": ("zap", "violet")}
        self.cards = []
        for profile in available_local_profiles():
            kind = profile.kind
            name = "Command Prompt" if kind == "cmd" and sys.platform == "win32" else profile.title
            card = QPushButton()
            card.setObjectName("StartCard")
            card.setAccessibleName(name)
            card.setCursor(Qt.PointingHandCursor)
            card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            card.setFixedHeight(108)
            tile = QVBoxLayout(card)
            tile.setContentsMargins(16, 14, 16, 14)
            top = QHBoxLayout()
            top.addWidget(Chip(*kinds.get(kind, ("terminal", "sky")), 36, 18))
            top.addStretch()
            key = shortcuts.get("new_" + kind)
            if key:
                top.addWidget(_keycap(key), 0, Qt.AlignVCenter)
            tile.addLayout(top)
            tile.addStretch()
            bottom = QHBoxLayout()
            heading = label(name)
            heading.setObjectName("StartCardTitle")
            bottom.addWidget(heading, 1)
            bottom.addWidget(IconLabel("arrow-right", "muted", 16))
            tile.addLayout(bottom)
            for child in card.findChildren(QWidget):
                child.setAttribute(Qt.WA_TransparentForMouseEvents)
            card.clicked.connect(lambda checked=False, k=kind: page.open_local(k))
            self.cards.append(card)
        profiles.set_widgets(self.cards)
        layout.addWidget(profiles)

        panels = ResponsiveGrid(min_width=360, spacing=14)
        saved = Card(margins=18, spacing=8)
        head = QHBoxLayout()
        head.addWidget(IconLabel("server", "accent", 18))
        head.addWidget(label("Saved servers", "h2"), 1)
        head.addWidget(button("View all", "arrow-right", "ghost",
                              on_click=lambda: page.ctx.bus.navigate.emit("servers")))
        saved.lay.addLayout(head)
        self.servers = QVBoxLayout()
        self.servers.setSpacing(5)
        saved.lay.addLayout(self.servers)
        saved.lay.addStretch()

        keys = Card(margins=18, spacing=10)
        title_row = QHBoxLayout()
        title_row.addWidget(IconLabel("braces", "accent", 18))
        title_row.addWidget(label("Keyboard shortcuts", "h2"), 1)
        keys.lay.addLayout(title_row)
        keys.lay.addSpacing(4)
        for text, seq in (("New or duplicate tab", shortcuts["new_tab"]), ("Split pane", shortcuts["split_auto"]),
                          ("Next tab", shortcuts["next_tab"]), ("Close pane", shortcuts["close_pane"]),
                          ("Snippets", "Ctrl+Shift+S"), ("AI assistant", "Ctrl+Shift+A")):
            shortcut = QHBoxLayout()
            shortcut.addWidget(label(text, "muted"), 1)
            shortcut.addWidget(_keycap(seq))
            keys.lay.addLayout(shortcut)
        keys.lay.addStretch()
        panels.set_widgets([saved, keys])
        layout.addWidget(panels)
        layout.addStretch()
        self._dots = {}
        page.ctx.bus.servers_changed.connect(self.refresh)
        page.ctx.bus.server_status.connect(self._status)
        self.refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.art.setVisible(self.viewport().width() >= 680)

    def _folder(self):
        path = QFileDialog.getExistingDirectory(self, "Open terminal in folder")
        if path:
            self.page.shell.open_local_terminal(None, path)

    def _connect(self):
        servers = self.page.ctx.servers.list()
        if not servers:
            self.page.shell.pages["servers"].add_server()
            return
        menu = QMenu(self)
        for server in sorted(servers, key=lambda s: (not s.favorite, s.name.casefold())):
            title = f"{server.name}   ·   {server.target}".replace("&", "&&")
            menu.addAction(title, lambda checked=False, sid=server.id: self.page.open_server(sid))
        menu.exec(self.ssh.mapToGlobal(self.ssh.rect().bottomLeft()))
        menu.deleteLater()

    def _status(self, server_id, result):
        if server_id in self._dots:
            self._dots[server_id].set_state("online" if result.online else "offline")

    def refresh(self):
        self._saved = self.page.ctx.servers.list()
        self._saved.sort(key=lambda s: s.last_connected_at or "", reverse=True)
        self._saved.sort(key=lambda s: not s.favorite)
        self.filter_servers(self.page.search.text() if not self.page.tabs.count() else "")

    def filter_servers(self, query):
        while self.servers.count():
            widget = self.servers.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self._dots.clear()
        query = query.strip().casefold()
        matches = [s for s in self._saved if query in f"{s.name} {s.target}".casefold()]
        if not self._saved:
            self.servers.addWidget(label("Save a server to connect here with one click.", "muted", wrap=True))
            self.servers.addWidget(button("Add server", "plus", on_click=self.page.shell.pages["servers"].add_server),
                                   0, Qt.AlignLeft)
        elif not matches:
            self.servers.addWidget(label("No matching servers", "muted"))
        for server in matches[:12 if query else 4]:
            item = QPushButton()
            item.setObjectName("TerminalServer")
            item.setFixedHeight(54)
            item.setAccessibleName(f"Connect to {server.name}")
            item.setToolTip(f"SSH · {server.target}")
            item.setCursor(Qt.PointingHandCursor)
            row = QHBoxLayout(item)
            row.setContentsMargins(12, 5, 12, 5)
            row.setSpacing(10)
            dot = StatusDot(self.page.shell.status.state(server.id), 8)
            self._dots[server.id] = dot
            row.addWidget(dot)
            info = QVBoxLayout()
            info.setSpacing(0)
            for text, role in ((server.name, None), (server.target, "muted")):
                field = ElidedLabel("", role)
                field.setTextFormat(Qt.PlainText)
                field.setText(text)
                info.addWidget(field)
            row.addLayout(info, 1)
            if server.favorite:
                row.addWidget(IconLabel("star", "warning", 14))
            row.addWidget(IconLabel("chevron-right", "muted", 15))
            for child in item.findChildren(QWidget):
                child.setAttribute(Qt.WA_TransparentForMouseEvents)
            item.clicked.connect(lambda checked=False, sid=server.id: self.page.open_server(sid))
            self.servers.addWidget(item)
        if query and len(matches) > 12:
            self.servers.addWidget(label(f"Showing 12 of {len(matches)} matches. Refine your search.", "muted"))
