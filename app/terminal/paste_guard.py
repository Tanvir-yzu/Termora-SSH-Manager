"""Control characters in text that is pasted or typed into a terminal on the user's behalf.

A pasted ESC can end bracketed paste early (``ESC[201~``) and turn the rest of the paste into typed
input; readline keys such as Ctrl-O (``\\x0f``) or Ctrl-J run the current line. Text from the clipboard,
AI answers, snippets and suggestions must therefore never carry control characters into the terminal.
"""
from __future__ import annotations

import re

# C0 controls except TAB (0x09) and LF (0x0a), DEL, and C1 controls (0x80-0x9f; 0x9b is a one-byte CSI).
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _newlines(text: str) -> str:
    """CRLF and lone CR are line breaks, not control characters."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def strip_controls(text: str) -> str:
    """``text`` with line breaks normalised to LF and every other control character (except TAB) removed.

    Removal happens in one pass over the whole string, so pieces of a removed sequence can never join
    up into a new one (``ESC[20 ESC[201~ 1~`` loses both ESCs; no ``ESC[201~`` can re-form).
    """
    return _CONTROLS.sub("", _newlines(text))


def has_controls(text: str) -> bool:
    """True when ``text`` contains a control character other than TAB, LF or CR."""
    return bool(_CONTROLS.search(_newlines(text)))
