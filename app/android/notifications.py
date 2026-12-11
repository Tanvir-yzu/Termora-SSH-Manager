"""Notifications Center: stored, categorised device events (connected, transfer failed, …).

Every notification is written to the ``notifications`` table (migration v9), emitted as a Qt signal
(the sidebar bell shows the unread count) and — when the category is enabled — shown as a toast.
Messages never contain secrets: no pairing codes, no file contents, no shell output.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from app.database.db import Database, now_iso

log = logging.getLogger(__name__)

CATEGORIES = {
    "device_connected": ("Device connected", "success"),
    "device_disconnected": ("Device disconnected", "warning"),
    "usb_authorization": ("USB authorization required", "warning"),
    "pairing_failed": ("Wi-Fi pairing failed", "error"),
    "transfer_done": ("File transfer completed", "success"),
    "transfer_failed": ("File transfer failed", "error"),
    "apk_installed": ("APK installation", "success"),
    "automation_done": ("Automation finished", "info"),
    "recording": ("Screen recording", "info"),
    "plugin": ("Plugin", "info"),
}


@dataclass
class Notification:
    id: int
    category: str
    title: str
    message: str
    level: str
    serial: str
    read: bool
    created_at: str


class NotificationCenter(QObject):
    added = Signal(object)        # Notification
    changed = Signal()            # read state / clear

    def __init__(self, db: Database, settings, bus=None, parent: QObject | None = None):
        super().__init__(parent)
        self.db = db
        self.settings = settings
        self.bus = bus

    def notify(self, category: str, message: str, level: str | None = None, serial: str = "",
               title: str | None = None) -> Notification | None:
        default_title, default_level = CATEGORIES.get(category, (category.replace("_", " ").title(), "info"))
        title = title or default_title
        level = level or default_level
        try:
            cur = self.db.execute(
                "INSERT INTO notifications (category, title, message, level, serial, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)", (category, title[:120], message[:500], level, serial, now_iso()))
        except Exception as e:  # noqa: BLE001 - notifications must never break the action (db closing)
            log.debug("Notification not stored: %s", e)
            return None
        n = Notification(int(cur.lastrowid or 0), category, title, message, level, serial, False, now_iso())
        self.added.emit(n)
        muted = self.settings.get("notify_muted_categories") or []
        if self.bus is not None and category not in muted and self.settings.get("notify_toasts"):
            self.bus.toast.emit(f"{title}: {message}" if message else title,
                                {"success": "success", "warning": "warning", "error": "error"}.get(level, "info"))
        return n

    def list(self, limit: int = 300, unread_only: bool = False, category: str | None = None) -> list[Notification]:
        sql, args = "SELECT * FROM notifications WHERE 1=1", []
        if unread_only:
            sql += " AND read = 0"
        if category:
            sql += " AND category = ?"
            args.append(category)
        rows = self.db.query(sql + " ORDER BY id DESC LIMIT ?", (*args, limit))
        return [Notification(r["id"], r["category"], r["title"], r["message"], r["level"], r["serial"],
                             bool(r["read"]), r["created_at"]) for r in rows]

    def unread_count(self) -> int:
        try:
            row = self.db.query_one("SELECT COUNT(*) FROM notifications WHERE read = 0")
        except Exception:  # noqa: BLE001
            return 0
        return int(row[0]) if row else 0

    def mark_all_read(self) -> None:
        self.db.execute("UPDATE notifications SET read = 1 WHERE read = 0")
        self.changed.emit()

    def mark_read(self, notification_id: int) -> None:
        self.db.execute("UPDATE notifications SET read = 1 WHERE id = ?", (notification_id,))
        self.changed.emit()

    def clear(self) -> None:
        self.db.execute("DELETE FROM notifications")
        self.changed.emit()
