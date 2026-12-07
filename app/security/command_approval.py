"""Independent execution-approval policy for commands that did not come from the user's keyboard.

AI-suggested commands are *never* executed because a model asked for it. They reach a terminal only
through :class:`CommandApprovalPolicy`, which (a) can be disabled entirely, (b) always requires an
explicit per-command confirmation by the user, and (c) flags risky commands and requires an extra
acknowledgement for them. The policy lives outside the AI package on purpose: no provider setting,
model output or AI configuration can change it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

MODES = ("ask", "disabled")

_DANGEROUS: list[tuple[str, str]] = [
    (r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+(/|~|\*|\$HOME)(\s|$)", "recursively deletes a top-level or home directory"),
    (r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r", "force-deletes files recursively"),
    (r"\bmkfs(\.\w+)?\b|\bwipefs\b|\bshred\b", "formats or wipes a disk"),
    (r"\bdd\s+.*\bof=/dev/", "writes raw data to a device"),
    (r">\s*/dev/(sd|nvme|vd|xvd|hd)", "overwrites a block device"),
    (r":\(\)\s*\{\s*:\|:&\s*\};:", "fork bomb"),
    (r"\b(shutdown|poweroff|halt|reboot|init\s+[06])\b", "shuts down or restarts the machine"),
    (r"\bchmod\s+(-R\s+)?[0-7]*777\b", "makes files writable by everyone"),
    (r"\bchown\s+-R\b.*\s/(\s|$)", "changes ownership of the whole filesystem"),
    (r"(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", "downloads and runs a script"),
    (r"\b(iptables\s+-F|ufw\s+disable|nft\s+flush)\b", "removes firewall protection"),
    (r"\bDROP\s+(DATABASE|TABLE|SCHEMA)\b|\bTRUNCATE\s+TABLE\b", "deletes database data"),
    (r"\bDELETE\s+FROM\s+\w+\s*;?\s*$", "deletes all rows of a table"),
    (r"\bgit\s+(push\s+.*--force|reset\s+--hard|clean\s+-[a-z]*f)", "discards or overwrites git history/files"),
    (r"\b(userdel|passwd|usermod)\b", "changes user accounts"),
    (r"\bsystemctl\s+(stop|disable|mask)\s+(ssh|sshd)\b", "can lock you out of SSH"),
    (r"\bFormat-Volume\b|\bRemove-Item\b.*-Recurse.*-Force|\bRemove-Item\b.*-Force.*-Recurse", "deletes data (PowerShell)"),
    (r"\brd\s+/s\b|\brmdir\s+/s\b|\bdel\s+/[a-z]*[sq]", "deletes directories (cmd)"),
]
_ELEVATED: list[tuple[str, str]] = [
    (r"\bsudo\b|\bsu\s+-?\b|\brunas\b", "runs with administrator rights"),
    (r"\b(apt|apt-get|yum|dnf|pacman|zypper|apk)\s+(install|remove|purge|upgrade|dist-upgrade)\b", "changes installed packages"),
    (r"\bsystemctl\s+(restart|stop|start|reload|enable|disable)\b|\bservice\s+\S+\s+(restart|stop)\b", "changes running services"),
    (r"\b(mv|cp)\b.*\s/etc/|>\s*/etc/|\btee\b.*\s/etc/", "modifies system configuration"),
    (r"\bkill(all)?\b|\bpkill\b", "terminates processes"),
    (r"\bcrontab\s+-r\b", "removes scheduled jobs"),
]


@dataclass
class CommandAssessment:
    command: str
    risk: str = "normal"          # normal | elevated | dangerous
    reasons: list[str] = field(default_factory=list)

    @property
    def dangerous(self) -> bool:
        return self.risk == "dangerous"


def assess(command: str) -> CommandAssessment:
    a = CommandAssessment(command)
    for pattern, why in _DANGEROUS:
        if re.search(pattern, command, re.IGNORECASE):
            a.risk = "dangerous"
            a.reasons.append(why)
    if a.risk != "dangerous":
        for pattern, why in _ELEVATED:
            if re.search(pattern, command, re.IGNORECASE):
                a.risk = "elevated"
                a.reasons.append(why)
    if "\n" in command.strip():
        a.reasons.append("contains several lines; each line will run")
    return a


class CommandApprovalPolicy:
    """Decides whether a non-typed command may be sent to a terminal. UI-agnostic."""

    def __init__(self, settings):
        self.settings = settings

    @property
    def mode(self) -> str:
        m = self.settings.get("ai_command_execution")
        return m if m in MODES else "ask"

    @property
    def execution_allowed(self) -> bool:
        return self.mode == "ask"

    @staticmethod
    def assess(command: str) -> CommandAssessment:
        return assess(command)
