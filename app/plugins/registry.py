"""PluginRegistry (installed plugins), PluginPermissionManager and PluginLogger — SQLite (migration v10)."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.database.db import Database, now_iso
from app.plugins import manifest as mf

log = logging.getLogger("termora.plugins")

MAX_LOG_ROWS_PER_PLUGIN = 2000
MAX_SETTINGS_PER_PLUGIN = 200


@dataclass
class InstalledPlugin:
    id: str
    name: str
    version: str
    description: str
    author: str
    api_version: int
    path: str
    manifest: mf.Manifest
    source: str
    enabled: bool
    last_error: str
    installed_at: str
    updated_at: str


class PluginRegistry:
    def __init__(self, db: Database):
        self.db = db

    def upsert(self, m: mf.Manifest, path: str, source: str) -> None:
        ts = now_iso()
        self.db.execute(
            "INSERT INTO plugins (id, name, version, description, author, api_version, path, manifest, source, "
            "enabled, installed_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, version = excluded.version, "
            "description = excluded.description, author = excluded.author, api_version = excluded.api_version, "
            "path = excluded.path, manifest = excluded.manifest, source = excluded.source, last_error = '', "
            "updated_at = excluded.updated_at",
            (m.id, m.name, m.version, m.description, m.author, m.api_version, path, m.to_json(), source, ts, ts))

    def get(self, plugin_id: str) -> InstalledPlugin | None:
        row = self.db.query_one("SELECT * FROM plugins WHERE id = ?", (plugin_id,))
        return _row(row) if row else None

    def list(self) -> list[InstalledPlugin]:
        out = []
        for r in self.db.query("SELECT * FROM plugins ORDER BY name COLLATE NOCASE"):
            try:
                out.append(_row(r))
            except Exception as e:  # noqa: BLE001 - a damaged row must not hide the others
                log.warning("Skipping unreadable plugin record %s: %s", r["id"], e)
        return out

    def set_enabled(self, plugin_id: str, enabled: bool) -> None:
        self.db.execute("UPDATE plugins SET enabled = ?, updated_at = ? WHERE id = ?",
                        (int(enabled), now_iso(), plugin_id))

    def set_error(self, plugin_id: str, error: str) -> None:
        self.db.execute("UPDATE plugins SET last_error = ? WHERE id = ?", (error[:1000], plugin_id))

    def remove(self, plugin_id: str) -> None:
        with self.db.transaction():
            self.db.execute("DELETE FROM plugin_logs WHERE plugin_id = ?", (plugin_id,))
            self.db.execute("DELETE FROM plugins WHERE id = ?", (plugin_id,))   # permissions/settings cascade

    # -- plugin settings (values are JSON; only the plugin's own keys) -----------------------------------
    def settings(self, plugin_id: str) -> dict:
        out = {}
        for r in self.db.query("SELECT key, value FROM plugin_settings WHERE plugin_id = ?", (plugin_id,)):
            try:
                out[r["key"]] = json.loads(r["value"])
            except ValueError:
                continue
        return out

    def set_setting(self, plugin_id: str, key: str, value) -> None:
        data = json.dumps(value)
        from app.core.errors import ValidationError
        if len(data) > 64 * 1024:
            raise ValidationError("Setting value is too large.")
        row = self.db.query_one("SELECT COUNT(*) FROM plugin_settings WHERE plugin_id = ? AND key != ?",
                                (plugin_id, key))
        if row and row[0] >= MAX_SETTINGS_PER_PLUGIN:
            raise ValidationError(f"A plugin can store at most {MAX_SETTINGS_PER_PLUGIN} settings.")
        self.db.execute("INSERT INTO plugin_settings (plugin_id, key, value) VALUES (?, ?, ?) "
                        "ON CONFLICT(plugin_id, key) DO UPDATE SET value = excluded.value", (plugin_id, key, data))


def _row(r) -> InstalledPlugin:
    m = mf.validate(json.loads(r["manifest"]))
    return InstalledPlugin(r["id"], r["name"], r["version"], r["description"], r["author"], r["api_version"],
                           r["path"], m, r["source"], bool(r["enabled"]), r["last_error"], r["installed_at"],
                           r["updated_at"])


class PluginPermissionManager:
    """Which of its requested permissions the user granted to each plugin. Nothing is granted by default;
    a permission a plugin did not request in its manifest can never be granted."""

    def __init__(self, db: Database):
        self.db = db

    def sync_requested(self, m: mf.Manifest) -> None:
        """Add newly requested permissions (ungranted) and drop ones the plugin no longer requests."""
        with self.db.transaction():
            for p in m.permissions:
                self.db.execute("INSERT OR IGNORE INTO plugin_permissions (plugin_id, permission, granted) "
                                "VALUES (?, ?, 0)", (m.id, p))
            if m.permissions:
                marks = ",".join("?" * len(m.permissions))
                self.db.execute(f"DELETE FROM plugin_permissions WHERE plugin_id = ? AND permission NOT IN ({marks})",
                                (m.id, *m.permissions))
            else:
                self.db.execute("DELETE FROM plugin_permissions WHERE plugin_id = ?", (m.id,))

    def states(self, plugin_id: str) -> dict[str, bool]:
        return {r["permission"]: bool(r["granted"]) for r in
                self.db.query("SELECT permission, granted FROM plugin_permissions WHERE plugin_id = ?", (plugin_id,))}

    def granted(self, plugin_id: str) -> set[str]:
        return {p for p, g in self.states(plugin_id).items() if g}

    def set(self, plugin_id: str, permission: str, granted: bool) -> None:
        if permission not in mf.PERMISSIONS:
            raise ValueError(permission)
        cur = self.db.execute("UPDATE plugin_permissions SET granted = ?, decided_at = ? "
                              "WHERE plugin_id = ? AND permission = ?",
                              (int(granted), now_iso(), plugin_id, permission))
        if cur.rowcount == 0:
            from app.core.errors import ValidationError
            raise ValidationError(f"The plugin did not request the '{permission}' permission.")

    def set_all(self, plugin_id: str, granted: dict[str, bool]) -> None:
        with self.db.transaction():
            for p, g in granted.items():
                self.set(plugin_id, p, g)

    def pending(self, plugin_id: str) -> list[str]:
        """Requested permissions the user has not decided on yet."""
        return [r["permission"] for r in self.db.query(
            "SELECT permission FROM plugin_permissions WHERE plugin_id = ? AND decided_at IS NULL", (plugin_id,))]


class PluginLogger:
    """Per-plugin activity log (SQLite, capped) mirrored to Termora's log file. Messages are truncated and
    never include credentials (plugins never receive them)."""

    def __init__(self, db: Database):
        self.db = db

    def write(self, plugin_id: str, level: str, message: str) -> None:
        level = level if level in ("debug", "info", "warning", "error") else "info"
        message = str(message).replace("\x00", "")[:2000]
        log.log({"debug": 10, "info": 20, "warning": 30, "error": 40}[level], "[%s] %s", plugin_id, message)
        try:
            cur = self.db.execute("INSERT INTO plugin_logs (plugin_id, level, message, created_at) VALUES (?, ?, ?, ?)",
                                  (plugin_id, level, message, now_iso()))
            if cur.lastrowid and cur.lastrowid % 200 == 0:
                self.db.execute("DELETE FROM plugin_logs WHERE plugin_id = ? AND id <= ?",
                                (plugin_id, cur.lastrowid - MAX_LOG_ROWS_PER_PLUGIN * 4))
        except Exception as e:  # noqa: BLE001 - logging must never break the plugin system
            log.debug("Plugin log not stored: %s", e)

    def entries(self, plugin_id: str, limit: int = 500) -> list[dict]:
        rows = self.db.query("SELECT level, message, created_at FROM plugin_logs WHERE plugin_id = ? "
                             "ORDER BY id DESC LIMIT ?", (plugin_id, limit))
        return [{"level": r["level"], "message": r["message"], "created_at": r["created_at"]} for r in rows]

    def clear(self, plugin_id: str) -> None:
        self.db.execute("DELETE FROM plugin_logs WHERE plugin_id = ?", (plugin_id,))

    def prune(self, days: int) -> None:
        cutoff = (datetime.now() - timedelta(days=max(1, days))).isoformat(timespec="seconds")
        self.db.execute("DELETE FROM plugin_logs WHERE created_at < ?", (cutoff,))
