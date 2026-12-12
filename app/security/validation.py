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

# Per-server options are an ALLOWLIST: anything not listed here is refused (ssh has many options that run
# local commands, read local files or weaken verification). Lower-case key -> canonical spelling.
ALLOWED_OPTIONS = {k.lower(): k for k in (
    "Compression", "Ciphers", "MACs", "KexAlgorithms", "HostKeyAlgorithms", "PubkeyAcceptedAlgorithms",
    "ServerAliveInterval", "ServerAliveCountMax", "ConnectTimeout", "TCPKeepAlive", "ProxyJump", "SetEnv",
    "LogLevel", "AddressFamily", "IPQoS")}

# Clearer messages for some refused options (everything outside ALLOWED_OPTIONS is refused anyway).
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
    "sendenv": "SendEnv can leak Termora's environment; use SetEnv with a fixed value instead.",
}
# SetEnv values are sent as-is; refuse anything that looks like a variable or command reference.
_SETENV_BAD_CHARS = ("$", "`", "\n", "\r")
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
        if lk not in ALLOWED_OPTIONS:
            raise ValidationError(f"Line {lineno}: option '{key}' is not supported. Allowed options: "
                                  + ", ".join(sorted(ALLOWED_OPTIONS.values(), key=str.lower)) + ".")
        if lk == "setenv" and any(c in value for c in _SETENV_BAD_CHARS):
            raise ValidationError(f"Line {lineno}: SetEnv needs a fixed value (no $, backticks or line breaks).")
        if lk == "proxyjump":
            try:
                validate_proxy_jump(value)
            except ValidationError as e:
                raise ValidationError(f"Line {lineno}: ProxyJump: {e.user_message}") from None
        result.append((ALLOWED_OPTIONS[lk], value))
    return result


def drop_legacy_send_env(text: str) -> tuple[str, bool]:
    """Remove ``SendEnv`` lines that older versions allowed. Returns (remaining text, whether any were removed).

    Used when a command is built for a server saved before SendEnv was refused, so the row keeps working
    without sending Termora's environment to the server.
    """
    kept, dropped = [], False
    for raw in (text or "").splitlines():
        key = re.split(r"[=\s]", raw.strip(), maxsplit=1)[0]
        if key.lower() == "sendenv":
            dropped = True
            continue
        kept.append(raw)
    return "\n".join(kept), dropped


def validate_proxy_jump(value: str) -> str:
    """``ProxyJump`` as a comma-separated list of ``[user@]host[:port]`` (or ``none``)."""
    value = (value or "").strip()
    if value.lower() == "none":
        return value
    if not value:
        raise ValidationError("a jump host is required.")
    for item in value.split(","):
        item = item.strip()
        if not item or item.startswith("-"):
            raise ValidationError("each jump host must be [user@]host[:port] and may not start with '-'.")
        if "://" in item:
            raise ValidationError("use [user@]host[:port], not a URL.")
        user, at, hostport = item.rpartition("@")
        if at:
            if user.startswith("-"):
                raise ValidationError("the user name may not start with '-'.")
            validate_username(user)
        if hostport.startswith("["):                       # [IPv6]:port
            end = hostport.find("]")
            if end < 0:
                raise ValidationError(f"'{item}' is not a valid jump host.")
            host, rest = hostport[1:end], hostport[end + 1:]
            if rest:
                if not rest.startswith(":"):
                    raise ValidationError(f"'{item}' is not a valid jump host.")
                validate_port(rest[1:])
        elif hostport.count(":") == 1:
            host, _, port = hostport.partition(":")
            validate_port(port)
        else:
            host = hostport
        if host.startswith("-"):
            raise ValidationError("the host may not start with '-'.")
        validate_host(host)
    return value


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
