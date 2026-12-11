"""Application-wide signal hub used to decouple pages from each other."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class EventBus(QObject):
    servers_changed = Signal()
    keys_changed = Signal()
    snippets_changed = Signal()
    ai_providers_changed = Signal()
    ask_ai = Signal(str, str)                 # mode (chat/debugger/agent), text
    history_changed = Signal()
    activity_logged = Signal(object)          # ActivityEntry
    settings_changed = Signal(str)            # key
    theme_changed = Signal(str)
    sessions_changed = Signal(int)            # active terminal count
    server_status = Signal(int, object)       # server_id, ProbeResult
    snapshot = Signal(int, object)            # server_id, MonitoringSnapshot
    monitoring_changed = Signal()             # set of monitored servers changed
    toast = Signal(str, str)                  # message, level (info/success/warning/error)
    navigate = Signal(str)                    # page key
    open_terminal = Signal(int)               # server_id
    open_sftp = Signal(int)
    open_monitor = Signal(int)
    # plugin hooks (emitted by the UI; app/plugins/hooks.py forwards sanitized copies to permitted plugins)
    server_connected = Signal(object)          # Server — an SSH terminal session started
    server_disconnected = Signal(object)       # Server — that session ended
    terminal_opened = Signal(object)           # dict: kind, title, server (Server | None)
    command_run = Signal(object)               # dict: command, kind, title, server (Server | None)
    server_selected = Signal(object)           # Server selected in the Server Manager
