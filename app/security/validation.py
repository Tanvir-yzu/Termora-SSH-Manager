"""Input validation for everything that ends up on an OpenSSH command line.

Even though no shell is ever involved, these values become ssh arguments,
sftp batch commands and askpass prompts, so they are restricted to safe
character sets and may never start with ``-`` (option injection).
"""
from __future__ import annotations

import ipaddress
import re

from app.core.errors import ValidationError

_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._\-]{0,252})$")
_USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._@\\\-]{0,63}$")
_OPT_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,40}$")

# Options that execute local commands or weaken verification are refused.
BLOCKED_OPTIONS = {
    "proxycommand": "ProxyCommand runs a local command; use ProxyJump instead.",
    "localcommand": "LocalCommand runs local commands and is not allowed.",
    "permitlocalcommand": "PermitLocalCommand is not allowed.",
    "knownhostscommand": "KnownHostsCommand runs a local command and is not allowed.",
    "match": "Match blocks are not supported in per-server options.",
    "include": "Include is not supported in per-server options.",
    "userknownhostsfile": "Configure the known_hosts file in Settings instead.",
    "globalknownhostsfile": "Configure the known_hosts file in Settings instead.",
    "batchmode": "BatchMode is managed by Termora.",
    "identityfile": "Use the SSH key field of the server instead.",
    "port": "Use the Port field instead.",
    "user": "Use the Username field instead.",
    "hostname": "Use the Host field instead.",
}
_WEAK_HOSTKEY_VALUES = {"no", "off", "false"}
_PERMS_RE = re.compile(r"^[0-7]{3,4}$")


def validate_host(host: str) -> str:
    host = (host or "").strip()
    if not host:
        raise ValidationError("Hostname or IP address is required.")
    if host.startswith("-"):
        raise ValidationError("Hostname may not start with '-'.")
    candidate = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        ipaddress.ip_address(candidate.split("%", 1)[0])
        return candidate
    except ValueError:
        pass
    if not _HOST_RE.match(host) or ".." in host:
        raise ValidationError(f"'{host}' is not a valid hostname or IP address.")
    return host


def validate_username(user: str) -> str:
    user = (user or "").strip()
    if not user:
        raise ValidationError("Username is required.")
    if not _USER_RE.match(user):
        raise ValidationError("Username contains unsupported characters.")
    return user


def validate_port(port: int | str) -> int:
    try:
        p = int(port)
    except (TypeError, ValueError):
        raise ValidationError("Port must be a number.") from None
    if not 1 <= p <= 65535:
        raise ValidationError("Port must be between 1 and 65535.")
    return p


def validate_name(name: str, what: str = "Name", max_len: int = 100) -> str:
    name = (name or "").strip()
    if not name:
        raise ValidationError(f"{what} is required.")
    if len(name) > max_len:
        raise ValidationError(f"{what} is too long (max {max_len} characters).")
    if any(ord(c) < 32 for c in name):
        raise ValidationError(f"{what} contains control characters.")
    return name


def parse_extra_options(text: str) -> list[tuple[str, str]]:
    """Parse per-server custom ssh options (``Key=Value`` or ``Key Value`` per line).

    Raises ValidationError for unknown syntax or blocked options.
    """
    result: list[tuple[str, str]] = []
    for lineno, raw in enumerate((text or "").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, value = line.partition("=")
        else:
            key, _, value = line.partition(" ")
        key, value = key.strip(), value.strip()
        if not _OPT_KEY_RE.match(key):
            raise ValidationError(f"Line {lineno}: invalid option name '{key}'.")
        if not value:
            raise ValidationError(f"Line {lineno}: option '{key}' needs a value.")
        if any(ord(c) < 32 for c in value):
            raise ValidationError(f"Line {lineno}: option value contains control characters.")
        lk = key.lower()
        if lk in BLOCKED_OPTIONS:
            raise ValidationError(f"Line {lineno}: {BLOCKED_OPTIONS[lk]}")
        if lk == "stricthostkeychecking" and value.lower() in _WEAK_HOSTKEY_VALUES:
            raise ValidationError(f"Line {lineno}: disabling host key verification is not allowed.")
        result.append((key, value))
    return result


def validate_remote_path(path: str) -> str:
    if not path:
        raise ValidationError("Remote path is empty.")
    if any(c in path for c in "\x00\r\n"):
        raise ValidationError("Remote path contains invalid characters.")
    return path


def validate_permissions(mode: str) -> str:
    mode = (mode or "").strip()
    if not _PERMS_RE.match(mode):
        raise ValidationError("Permissions must be an octal value such as 644 or 0755.")
    return mode
