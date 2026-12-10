"""Notifications Center: history of device events with filters, mark-as-read and clear."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QMenu, QTreeWidget, QTreeWidgetItem)

from app.android.notifications import CATEGORIES
from app.ui.components.android.device_card import ago
from app.ui.components.widgets import EmptyState, PageHeader, button, confirm, label
from app.ui.pages.base import Page
from app.ui.themes import theme


class NotificationsPage(Page):
    key = "notifications"
    title = "Notifications"

    def __init__(self, shell):
        super().__init__(shell)
        nc = self.ctx.notifications
        self.btn_read = button("Mark all read", "check", None, on_click=nc.mark_all_read)
        self.btn_clear = button("Clear", "trash", "ghost", on_click=self.clear)
        self.root.addWidget(PageHeader("Notifications", "Device connections, authorization, transfers, installs, "
                                       "recordings and automation results.", [self.btn_read, self.btn_clear]))
        row = QHBoxLayout()
        self.category = QComboBox()
        self.category.addItem("All categories", None)
        for key, (title, _lvl) in CATEGORIES.items():
            self.category.addItem(title, key)
        self.category.currentIndexChanged.connect(lambda _i: self.reload())
        row.addWidget(self.category)
        self.unread = QCheckBox("Unread only")
        self.unread.toggled.connect(lambda _on: self.reload())
        row.addWidget(self.unread)
        row.addStretch(1)
        self.toasts = QCheckBox("Show pop-ups")
        self.toasts.setChecked(bool(self.ctx.settings.get("notify_toasts")))
        self.toasts.toggled.connect(lambda on: self.ctx.settings.set("notify_toasts", bool(on)))
        row.addWidget(self.toasts)
        self.btn_mute = button("Pop-ups per category…", "settings", "ghost", on_click=self._mute_menu)
        row.addWidget(self.btn_mute)
        self.root.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["", "When", "Notification", "Details"])
        self.tree.setRootIsDecorated(False)
        self.tree.header().setSectionResizeMode(3, QHeaderView.Stretch)
        self.tree.setColumnWidth(0, 28)
        self.tree.itemClicked.connect(self._clicked)
        self.root.addWidget(self.tree, 1)
        self.empty = EmptyState("info", "No notifications", "Device events will appear here.")
        self.root.addWidget(self.empty, 1)
        nc.added.connect(lambda _n: self.isVisible() and self.reload())
        nc.changed.connect(lambda: self.isVisible() and self.reload())

    def on_show(self) -> None:
        self.reload()

    def reload(self) -> None:
        items = self.ctx.notifications.list(unread_only=self.unread.isChecked(), category=self.category.currentData())
        self.tree.clear()
        p = theme.current()
        colors = {"success": p.success, "warning": p.warning, "error": p.danger, "info": p.accent}
        for n in items:
            it = QTreeWidgetItem(["●" if not n.read else "", f"{n.created_at.replace('T', ' ')}  ({ago(n.created_at)})",
                                  n.title, n.message])
            it.setForeground(0, QBrush(QColor(colors.get(n.level, p.accent))))
            it.setForeground(2, QBrush(QColor(colors.get(n.level, p.text))))
            it.setToolTip(3, n.message)
            it.setData(0, Qt.UserRole, n)
            if not n.read:
                f = it.font(2)
                f.setBold(True)
                it.setFont(2, f)
            self.tree.addTopLevelItem(it)
        self.empty.setVisible(not items)
        self.tree.setVisible(bool(items))

    def _clicked(self, item: QTreeWidgetItem) -> None:
        n = item.data(0, Qt.UserRole)
        if n and not n.read:
            self.ctx.notifications.mark_read(n.id)

    def clear(self) -> None:
        if confirm(self, "Clear notifications", "Delete the whole notification history?", "Clear", danger=True):
            self.ctx.notifications.clear()

    def _mute_menu(self) -> None:
        muted = set(self.ctx.settings.get("notify_muted_categories") or [])
        m = QMenu(self)
        for key, (title, _lvl) in CATEGORIES.items():
            a = m.addAction(title)
            a.setCheckable(True)
            a.setChecked(key not in muted)
            a.toggled.connect(lambda on, k=key: self._set_muted(k, not on))
        m.exec(self.btn_mute.mapToGlobal(self.btn_mute.rect().bottomLeft()))

    def _set_muted(self, key: str, mute: bool) -> None:
        muted = set(self.ctx.settings.get("notify_muted_categories") or [])
        (muted.add if mute else muted.discard)(key)
        self.ctx.settings.set("notify_muted_categories", sorted(muted))


__all__ = ["NotificationsPage", "label"]
