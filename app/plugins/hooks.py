"""PluginHookDispatcher: forwards Termora events to plugins that declared the hook AND were granted the
permission it needs (manifest.HOOKS). Payloads are sanitized copies — never Qt objects, never credentials."""
from __future__ import annotations

import logging
import re

from app.plugins import manifest as mf
from app.plugins.api import server_view

log = logging.getLogger("termora.plugins")

# Extra masking for typed commands, on top of Termora's log redaction (best effort: a command typed into a
# terminal can contain secrets in many forms, which is why on_command_run needs read_terminal_output).
_COMMAND_SECRETS = [
    (re.compile(r"(?i)([A-Z0-9_]*(?:PASSWORD|PASSWD|PWD|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)[A-Z0-9_]*)"
                r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"), r"\1\2[REDACTED]"),
    (re.compile(r"(?i)(\b(?:mysql|mariadb|mysqldump|mysqladmin)\b[^|;&]*?\s-p)(\S+)"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(\bsshpass\s+-p\s*)(\S+)"), r"\1[REDACTED]"),
    (re.compile(r"([a-z][a-z0-9+.-]*://[^:/\s@]+:)([^@\s]+)(@)", re.IGNORECASE), r"\1[REDACTED]\3"),
]


def redact_command(command: str) -> str:
    from app.core.logging_setup import redact
    for pattern, repl in _COMMAND_SECRETS:
        command = pattern.sub(repl, command)
    return redact(command)


def _session(info: dict) -> dict:
    server = info.get("server")
    return {"kind": str(info.get("kind", "")), "title": str(info.get("title", ""))[:200],
            "server": server_view(server) if server is not None else None}


class PluginHookDispatcher:
    def __init__(self, manager, bus):
        self.m = manager
        bus.server_connected.connect(lambda s: self.dispatch("on_server_connect", {"server": server_view(s)}))
        bus.server_disconnected.connect(lambda s: self.dispatch("on_server_disconnect", {"server": server_view(s)}))
        bus.terminal_opened.connect(lambda info: self.dispatch("on_terminal_open", {"session": _session(info)}))
        bus.command_run.connect(self._command)
        bus.server_selected.connect(lambda s: self.dispatch("on_server_select", {"server": server_view(s)}))

    def _command(self, info: dict) -> None:
        command = redact_command(str(info.get("command", "")))[:4000]
        self.dispatch("on_command_run", {"command": command, "session": _session(info)})

    def dispatch(self, hook: str, payload: dict) -> int:
        """Send to every eligible running plugin. Returns how many received it."""
        need = mf.HOOKS[hook]
        sent = 0
        for rt in self.m.runtimes.running():
            plugin = self.m.registry_cache.get(rt.plugin_id)
            if plugin is None or hook not in plugin.manifest.hooks:
                continue
            if need and need not in self.m.granted(rt.plugin_id):
                continue
            rt.notify("hook", {"name": hook, "payload": payload})
            sent += 1
        return sent
