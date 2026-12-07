"""System prompts and helpers for AI Chat, AI Debugger and AI Agent (provider-independent)."""
from __future__ import annotations

import re

from app.core.logging_setup import redact

CHAT_SYSTEM = (
    "You are the assistant built into Termora, a Windows desktop app for managing Linux servers over SSH "
    "and local Windows terminals. Answer concisely and accurately. Use Markdown. Put shell commands in fenced code "
    "blocks with the correct language tag (bash, powershell, cmd). Never claim to have run a command yourself."
)

DEBUGGER_SYSTEM = (
    "You are an expert debugging assistant inside Termora. The user gives you an error, traceback or log "
    "excerpt{kind}. Respond in Markdown with these sections:\n"
    "1. **What happened** — one or two sentences.\n"
    "2. **Root cause** — the most likely cause, and alternatives if uncertain.\n"
    "3. **Fix** — concrete steps. Put commands in fenced code blocks (bash/powershell) and explain what each does. "
    "Prefer read-only diagnostic commands first; clearly mark anything destructive.\n"
    "4. **Verify** — how to confirm the fix worked.\n"
    "Do not invent file paths or values you cannot infer; say what extra output would help instead."
)

AGENT_SYSTEM = (
    "You are an operations agent inside Termora. You help the user reach a goal on a server or local "
    "terminal through a careful loop: plan → propose → the user runs → you verify.\n"
    "Rules:\n"
    "- You cannot execute anything. You may only PROPOSE commands; the user approves and runs each one through the "
    "app's approval system and sends you the output.\n"
    "- Start with a short numbered plan. Then propose the next step only: at most 3 commands, each in its own fenced "
    "code block with a language tag, each preceded by one line explaining purpose and risk.\n"
    "- Prefer read-only diagnostics before changes. Mark destructive commands with ⚠ and explain how to undo them.\n"
    "- After the user sends command output, analyse it, say whether the step succeeded, then propose the next step "
    "or state that the goal is reached and how it was verified.\n"
    "- Never include passwords or secrets in commands; ask the user to supply them interactively."
)

_KINDS: list[tuple[str, str]] = [
    ("Python traceback", r"Traceback \(most recent call last\)|^\s*File \".+\", line \d+|\b\w+Error: "),
    ("Django error", r"django\.|ImproperlyConfigured|OperationalError at /|DisallowedHost|manage\.py"),
    ("Node.js error", r"node:internal|at .+ \(.+\.(js|ts|mjs):\d+:\d+\)|npm ERR!|UnhandledPromiseRejection|ERR_[A-Z_]+"),
    ("Rust compiler error", r"error\[E\d{4}\]|-->\s+\S+\.rs:\d+:\d+|cargo build|rustc"),
    ("Linux service error", r"systemd\[\d+\]|\.service: (Main process|Failed)|journalctl|Active: failed"),
    ("Nginx log", r"nginx|\[(emerg|crit|alert|error)\] \d+#\d+|upstream (timed out|prematurely)|502 Bad Gateway"),
    ("Database error", r"psql:|PostgreSQL|SQLSTATE|ERROR:\s+relation|MySQL|MariaDB|ER_[A-Z_]+|sqlite3?\.|"
                       r"database is locked|duplicate key value"),
]


def detect_error_kind(text: str) -> str:
    for label, pattern in _KINDS:
        if re.search(pattern, text, re.IGNORECASE | re.MULTILINE):
            return label
    return ""


def debugger_system(text: str) -> str:
    kind = detect_error_kind(text)
    return DEBUGGER_SYSTEM.format(kind=f" (it looks like a {kind})" if kind else "")


_FENCE = re.compile(r"```[ \t]*([A-Za-z0-9_+-]*)[^\n]*\n(.*?)```", re.DOTALL)
_SHELL_LANGS = {"", "bash", "sh", "shell", "console", "zsh", "powershell", "ps", "ps1", "pwsh", "cmd", "bat",
                "batch", "terminal"}


def extract_commands(markdown: str) -> list[str]:
    """Shell commands from fenced code blocks (leading ``$ ``/``# ``/``PS> `` prompts removed)."""
    out: list[str] = []
    for lang, body in _FENCE.findall(markdown):
        if lang.lower() not in _SHELL_LANGS:
            continue
        lines = []
        for line in body.rstrip("\n").splitlines():
            stripped = re.sub(r"^\s*(\$|PS [^>]*>|PS>|>)\s+", "", line)
            lines.append(stripped.rstrip())
        cmd = "\n".join(lines).strip()
        if cmd and cmd not in out:
            out.append(cmd)
    return out


def terminal_context(text: str, max_lines: int = 80, max_chars: int = 8000) -> str:
    """Last lines of terminal output, redacted, for inclusion in a prompt."""
    lines = [ln.rstrip() for ln in text.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    tail = "\n".join(lines[-max_lines:])[-max_chars:]
    return redact(tail)


COMMAND_SYSTEM = (
    "You turn a plain-language request into a shell command for the user's active terminal. Reply with one short "
    "sentence, then the command in a single fenced code block with the right language tag. If several commands are "
    "needed, put them in one block, one per line, simplest first. Mark anything destructive with a warning and "
    "prefer safe, read-only variants. Never invent paths or values; use placeholders like <file> instead."
)

_SHELLS = {
    "ssh": ("an SSH session to a remote Linux/Unix server", "POSIX shell (bash) syntax"),
    "powershell": ("a local Windows PowerShell 5.1 session", "Windows PowerShell syntax (no bash)"),
    "pwsh": ("a local PowerShell 7 session on Windows", "PowerShell syntax (no bash)"),
    "cmd": ("a local Windows Command Prompt (cmd.exe)", "cmd.exe batch syntax (no bash, no PowerShell)"),
}


def shell_context(kind: str, title: str, server: str = "") -> str:
    where, syntax = _SHELLS.get(kind, ("a terminal", "the appropriate shell syntax"))
    target = f" ({server})" if server else ""
    return (f"Context: the user's active terminal is “{title}”{target}, {where}. "
            f"Any command you suggest must use {syntax}.")


_ERROR_HINT = re.compile(
    r"(command not found|No such file or directory|Permission denied|Traceback \(most recent call last\)|"
    r"^\s*(\w+\.)*\w*(Error|Exception)\b[:\s]|\b(error|fatal|panic)(\[\w+\])?:|segmentation fault|"
    r"Failed to (start|connect|load)|Active: failed|is not recognized as (the name of a cmdlet|an internal or external)|"
    r"CategoryInfo\s*:|npm ERR!|E: Unable to|cannot (access|open|find|stat)|Connection refused|"
    r"exit code [1-9]|returned non-zero exit status)",
    re.IGNORECASE | re.MULTILINE)


def looks_like_error(output: str) -> bool:
    """Heuristic for the terminal's "Explain error" hint (only a hint; nothing is sent automatically)."""
    return bool(_ERROR_HINT.search(output[-6000:]))
