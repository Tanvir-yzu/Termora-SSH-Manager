"""Endpoint and header validation (network security for provider requests).

Rules
-----
* Only ``http`` and ``https`` URLs; no credentials, fragments or whitespace in the URL.
* Remote (public) hosts must use HTTPS.
* Loopback hosts (``localhost``, ``127.0.0.0/8``, ``::1``) may use HTTP — e.g. a local Ollama.
* Private-network hosts (10/8, 172.16/12, 192.168/16, fc00::/7, CGNAT 100.64/10) are refused unless the
  configuration explicitly enables *Allow private network address* (the UI explains the risk).
* Link-local and cloud metadata addresses (169.254/16, fe80::/10, fd00:ec2::254) and unspecified/multicast
  addresses are always refused — they are classic SSRF targets.
* Host names are resolved and **every** resulting address is checked right before each request, so a
  public name that resolves to an internal address (DNS rebinding) is refused too.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.ai.errors import AIError, AIErrorKind

LOCAL_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
_ALWAYS_BLOCKED = [ipaddress.ip_network(n) for n in
                   ("169.254.0.0/16", "fe80::/10", "fd00:ec2::254/128", "0.0.0.0/8", "::/128", "224.0.0.0/4",
                    "ff00::/8", "255.255.255.255/32")]
_PRIVATE = [ipaddress.ip_network(n) for n in
            ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")]

_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$")
FORBIDDEN_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "upgrade", "te", "trailer",
                     "keep-alive", "proxy-connection", "expect", "cookie"}
MAX_HEADERS = 20
MAX_HEADER_VALUE = 4096


@dataclass(frozen=True)
class Endpoint:
    url: str           # normalized base URL without trailing slash
    scheme: str
    host: str
    port: int
    is_loopback: bool


def _addr_class(ip: ipaddress._BaseAddress) -> str:
    if ip.is_loopback:
        return "loopback"
    if any(ip in n for n in _ALWAYS_BLOCKED):
        return "blocked"
    if any(ip in n for n in _PRIVATE) or ip.is_private:
        return "private"
    return "public"


def parse_endpoint(url: str) -> Endpoint:
    """Syntactic validation of a base URL (no DNS). Raises AIError(INVALID_ENDPOINT)."""
    url = (url or "").strip()
    if not url:
        raise AIError("The API base URL is empty.", AIErrorKind.INVALID_CONFIG)
    if any(c.isspace() for c in url) or any(ord(c) < 32 for c in url):
        raise AIError("The API base URL contains spaces or control characters.", AIErrorKind.INVALID_ENDPOINT)
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise AIError("The API base URL must start with https:// (or http:// for a local server).",
                      AIErrorKind.INVALID_ENDPOINT)
    if parts.username or parts.password or "@" in parts.netloc:
        raise AIError("Do not put credentials in the URL; use the API key field.", AIErrorKind.INVALID_ENDPOINT)
    if parts.fragment:
        raise AIError("The API base URL must not contain a #fragment.", AIErrorKind.INVALID_ENDPOINT)
    if parts.query:
        raise AIError("The API base URL must not contain a ?query string.", AIErrorKind.INVALID_ENDPOINT)
    host = (parts.hostname or "").lower()
    if not host:
        raise AIError("The API base URL has no host name.", AIErrorKind.INVALID_ENDPOINT)
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise AIError("The API base URL has an invalid port.", AIErrorKind.INVALID_ENDPOINT) from None
    loopback = host in LOCAL_NAMES
    try:
        ip = ipaddress.ip_address(host)
        cls = _addr_class(ip)
        if cls == "blocked":
            raise AIError(f"Requests to {host} are not allowed (link-local / metadata address).",
                          AIErrorKind.INVALID_ENDPOINT)
        loopback = cls == "loopback"
    except ValueError:
        if not re.fullmatch(r"[a-z0-9.-]+", host) or ".." in host:
            raise AIError("The API base URL has an invalid host name.", AIErrorKind.INVALID_ENDPOINT) from None
    # http:// to non-loopback hosts is decided in check_resolved(), with the resolved addresses.
    base =f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/")
    return Endpoint(base, parts.scheme, host, port, loopback)


def check_resolved(ep: Endpoint, allow_private: bool,
                   resolver=socket.getaddrinfo) -> list[str]:
    """Resolve the host and apply the address rules. Returns the resolved addresses."""
    try:
        infos = resolver(ep.host, ep.port, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise AIError(f"Could not resolve {ep.host}. Check the URL and your internet connection.",
                      AIErrorKind.NETWORK) from None
    addrs = sorted({info[4][0].split("%")[0] for info in infos})
    if not addrs:
        raise AIError(f"Could not resolve {ep.host}.", AIErrorKind.NETWORK)
    classes = {_addr_class(ipaddress.ip_address(a)) for a in addrs}
    if "blocked" in classes:
        raise AIError(f"{ep.host} resolves to a link-local or metadata address; refusing to connect.",
                      AIErrorKind.INVALID_ENDPOINT)
    if "private" in classes and not allow_private:
        raise AIError(f"{ep.host} is a private network address. Enable \"Allow private network address\" "
                      "for this configuration only if you trust that server.", AIErrorKind.INVALID_ENDPOINT)
    remote = classes - {"loopback"}
    if ep.scheme == "http" and remote and not (classes <= {"loopback", "private"} and allow_private):
        raise AIError("Remote API endpoints must use https://. Plain http:// is only allowed for local servers.",
                      AIErrorKind.INVALID_ENDPOINT)
    return addrs


def validate_headers(headers: dict[str, str]) -> dict[str, str]:
    """Validate custom HTTP headers (header-injection safe). Returns a cleaned copy."""
    if len(headers) > MAX_HEADERS:
        raise AIError(f"At most {MAX_HEADERS} custom headers are allowed.", AIErrorKind.INVALID_CONFIG)
    clean: dict[str, str] = {}
    for name, value in headers.items():
        name = str(name).strip()
        value = str(value).strip()
        if not _HEADER_NAME.fullmatch(name):
            raise AIError(f"Invalid header name: {name[:40]!r}", AIErrorKind.INVALID_CONFIG)
        if name.lower() in FORBIDDEN_HEADERS:
            raise AIError(f"The header {name} cannot be overridden.", AIErrorKind.INVALID_CONFIG)
        if any(c in value for c in "\r\n\x00") or len(value) > MAX_HEADER_VALUE:
            raise AIError(f"Invalid value for header {name}.", AIErrorKind.INVALID_CONFIG)
        clean[name] = value
    return clean


def parse_headers_text(text: str) -> dict[str, str]:
    """``Name: value`` per line (blank lines and # comments ignored)."""
    headers: dict[str, str] = {}
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            raise AIError(f"Header line {n} must look like 'Name: value'.", AIErrorKind.INVALID_CONFIG)
        name, value = line.split(":", 1)
        headers[name.strip()] = value.strip()
    return validate_headers(headers)
