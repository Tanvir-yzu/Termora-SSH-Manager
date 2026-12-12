"""PluginCrashMonitor and PluginLogManager.

* ``PluginCrashMonitor`` records every lifecycle transition of plugin processes (started, stopped, crashed,
  failed, blocked by policy) in ``plugin_runtime_logs`` (migration v11), with the sandbox level that was in
  effect, and keeps crash counts for the UI. Restart/back-off itself stays in ``PluginRuntimeManager``.
* ``PluginLogManager`` is the read side for the UI: the plugin's own log (``plugin_logs``), runtime events,
  and a plain-text export.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from PySide6.QtCore import QObject

from app.database.db import Database, now_iso
from app.plugins.registry import PluginLogger

log = logging.getLogger("termora.plugins")

EVENTS = {"running": "started", "stopped": "stopped", "crashed": "crashed", "failed": "failed"}


class PluginCrashMonitor(QObject):
    def __init__(self, manager, db: Database, parent: QObject | None = None):
        super().__init__(parent)
        self.manager = manager
        self.db = db
        manager.state_changed.connect(self._state)

    def _state(self, plugin_id: str, state: str, message: str) -> None:
        event = EVENTS.get(state)
        if event is None:
            return
        rt = self.manager.runtimes.get(plugin_id)
        sandbox = ""
        if rt is not None and rt.process is not None:
            sandbox = "bubblewrap" if rt.process.sandboxed else ("job_object/rlimits" if rt.process.restricted
                                                                 else "none")
        self.record(plugin_id, event, message, sandbox)

    def record(self, plugin_id: str, event: str, detail: str = "", sandbox: str = "") -> None:
        try:
            self.db.execute("INSERT INTO plugin_runtime_logs (plugin_id, event, detail, sandbox, created_at) "
                            "VALUES (?, ?, ?, ?, ?)", (plugin_id, event, detail[:1000], sandbox, now_iso()))
        except Exception as e:  # noqa: BLE001 - monitoring must never break the plugin system
            log.debug("Runtime event not stored: %s", e)

    def crash_count(self, plugin_id: str, hours: int = 24) -> int:
        since = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        row = self.db.query_one("SELECT COUNT(*) FROM plugin_runtime_logs WHERE plugin_id = ? AND event IN "
                                "('crashed', 'failed') AND created_at >= ?", (plugin_id, since))
        return int(row[0]) if row else 0


class PluginLogManager:
    def __init__(self, db: Database, logger: PluginLogger):
        self.db = db
        self.logger = logger

    def messages(self, plugin_id: str, limit: int = 500) -> list[dict]:
        return self.logger.entries(plugin_id, limit)

    def runtime_events(self, plugin_id: str, limit: int = 200) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT event, detail, sandbox, created_at FROM plugin_runtime_logs "
                                               "WHERE plugin_id = ? ORDER BY id DESC LIMIT ?", (plugin_id, limit))]

    def export_text(self, plugin_id: str) -> str:
        lines = [f"# Plugin {plugin_id}", "", "## Runtime events"]
        lines += [f"{e['created_at']}  {e['event']:<8} {e['sandbox']:<18} {e['detail']}"
                  for e in reversed(self.runtime_events(plugin_id))]
        lines += ["", "## Plugin log"]
        lines += [f"{e['created_at']}  {e['level'].upper():<7} {e['message']}"
                  for e in reversed(self.messages(plugin_id))]
        return "\n".join(lines) + "\n"

    def clear(self, plugin_id: str) -> None:
        self.logger.clear(plugin_id)
        self.db.execute("DELETE FROM plugin_runtime_logs WHERE plugin_id = ?", (plugin_id,))
