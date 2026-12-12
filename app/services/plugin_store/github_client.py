"""Small HTTPS client for GitHub's public endpoints (standard library only).

Guarantees:
* HTTPS only, with certificate verification (system trust store). There is no switch to turn it off.
  ``RegistryConfig.require_https`` exists only so tests can point the client at a local HTTP server.
* Each request names an allow-list of hosts. The first URL **and every redirect hop** must be on it, at
  most 5 redirects. Credentials in URLs are refused.
* No credentials are ever sent: no token, no cookies.
* Connect/read timeout. Retries with exponential back-off and jitter on network errors and 5xx.
  ``Retry-After`` is honoured when it is short.
* GitHub rate limits (403/429 with ``X-RateLimit-Remaining: 0`` or ``Retry-After``) raise
  :class:`RateLimitedError` with the reset time.
* ``If-None-Match`` / ETag support: a 304 answer is returned as ``status == 304`` with an empty body.
* Response bodies and downloads have a hard size limit, checked against Content-Length and while reading.
* Cooperative cancellation through a ``threading.Event``, checked between chunks, attempts and back-off.
"""
from __future__ import annotations

import hashlib
import http.client
import logging
import random
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import config
from app.services.plugin_store.errors import (
    CancelledError,
    NetworkError,
    NotFoundError,
    RateLimitedError,
    StoreError,
    TooLargeError,
    UnsafeUrlError,
)
from app.services.plugin_store.registry_config import RegistryConfig

log = logging.getLogger("termora.plugin_store")

CHUNK = 64 * 1024
MAX_REDIRECTS = 5
MAX_SHORT_RETRY_AFTER = 5.0


@dataclass
class Response:
    status: int
    body: bytes
    headers: dict[str, str]
    url: str

    @property
    def etag(self) -> str:
        return self.headers.get("etag", "")

    def json(self):
        import json
        return json.loads(self.body.decode("utf-8-sig"))


def check_url(url: str, hosts: frozenset[str] | set[str], require_https: bool = True) -> None:
    parts = urlsplit(url)
    allowed_schemes = ("https",) if require_https else ("https", "http")
    if parts.scheme not in allowed_schemes:
        raise UnsafeUrlError(f"Refusing a non-HTTPS address: {url[:200]}")
    if parts.username or parts.password:
        raise UnsafeUrlError("Refusing an address with credentials in it.")
    host = (parts.hostname or "").lower()
    if host not in hosts:
        raise UnsafeUrlError(f"Refusing to contact {host or 'an unknown host'}: it is not an allowed GitHub host.")


class _RedirectChecker(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def __init__(self, hosts: frozenset[str], require_https: bool):
        super().__init__()
        self.hosts, self.require_https = hosts, require_https

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl, self.hosts, self.require_https)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            # Never carry conditional / content headers to another host.
            for h in ("If-none-match", "Authorization", "Cookie"):
                new.headers.pop(h, None)
                new.unredirected_hdrs.pop(h, None)
        return new


class GitHubClient:
    def __init__(self, registry: RegistryConfig, timeout: float = 20.0, retries: int = 2,
                 backoff: float = 0.6):
        self.registry = registry
        self.timeout = max(3.0, float(timeout))
        self.retries = max(0, int(retries))
        self.backoff = backoff
        self.user_agent = f"Termora/{config.APP_VERSION} (plugin-store)"
        self._ssl = ssl.create_default_context()

    # -- core ---------------------------------------------------------------------------------------------
    def _opener(self, hosts: frozenset[str]):
        return urllib.request.build_opener(_RedirectChecker(hosts, self.registry.require_https),
                                           urllib.request.HTTPSHandler(context=self._ssl))

    def _headers(self, accept: str, etag: str | None) -> dict[str, str]:
        h = {"User-Agent": self.user_agent, "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
        if etag:
            h["If-None-Match"] = etag
        return h

    def _sleep(self, seconds: float, cancel: threading.Event | None) -> None:
        if cancel is not None:
            if cancel.wait(seconds):
                raise CancelledError("Cancelled.")
        else:
            time.sleep(seconds)

    def _open(self, url: str, hosts: frozenset[str], accept: str, etag: str | None,
              cancel: threading.Event | None):
        """Open with retries. Returns (response or None for 304, headers dict, final url)."""
        check_url(url, hosts, self.registry.require_https)
        opener = self._opener(hosts)
        attempt = 0
        while True:
            if cancel is not None and cancel.is_set():
                raise CancelledError("Cancelled.")
            req = urllib.request.Request(url, headers=self._headers(accept, etag), method="GET")
            try:
                resp = opener.open(req, timeout=self.timeout)
                return resp, {k.lower(): v for k, v in resp.headers.items()}, resp.geturl()
            except urllib.error.HTTPError as e:
                headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
                e.close()
                if e.code == 304:
                    return None, headers, url
                if e.code in (403, 429) and (headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers):
                    retry_after = _float(headers.get("retry-after"))
                    if retry_after is not None and retry_after <= MAX_SHORT_RETRY_AFTER and attempt < self.retries:
                        attempt += 1
                        self._sleep(retry_after, cancel)
                        continue
                    reset = _float(headers.get("x-ratelimit-reset"))
                    when = time.strftime("%H:%M", time.localtime(reset)) if reset else "later"
                    raise RateLimitedError(f"GitHub's rate limit for anonymous requests is used up. Try again after "
                                           f"{when}.", reset_at=reset) from None
                if e.code == 404:
                    raise NotFoundError(f"Not found on GitHub: {_short(url)}") from None
                if e.code >= 500 and attempt < self.retries:
                    attempt += 1
                    self._sleep(self._delay(attempt), cancel)
                    continue
                raise StoreError(f"GitHub answered HTTP {e.code} for {_short(url)}.") from None
            except UnsafeUrlError:
                raise
            except urllib.error.URLError as e:
                if isinstance(e.reason, UnsafeUrlError):
                    raise e.reason from None
                if isinstance(e.reason, ssl.SSLCertVerificationError):
                    raise NetworkError(f"The TLS certificate of {urlsplit(url).hostname} could not be verified.") \
                        from None
                err = e
            except (TimeoutError, ConnectionError, http.client.HTTPException, OSError) as e:
                err = e
            if attempt >= self.retries:
                raise NetworkError(f"GitHub is not reachable ({_reason(err)}).") from None
            attempt += 1
            self._sleep(self._delay(attempt), cancel)

    def _delay(self, attempt: int) -> float:
        return self.backoff * (2 ** (attempt - 1)) * (1 + random.random() * 0.25)

    # -- public -------------------------------------------------------------------------------------------
    def get(self, url: str, *, hosts: frozenset[str], accept: str = "application/vnd.github+json",
            etag: str | None = None, max_bytes: int = 5 * 1024 * 1024,
            cancel: threading.Event | None = None) -> Response:
        resp, headers, final = self._open(url, hosts, accept, etag, cancel)
        if resp is None:
            return Response(304, b"", headers, final)
        with resp:
            _check_length(headers, max_bytes)
            chunks, total = [], 0
            while True:
                if cancel is not None and cancel.is_set():
                    raise CancelledError("Cancelled.")
                try:
                    chunk = resp.read(CHUNK)
                except (TimeoutError, OSError, http.client.HTTPException) as e:
                    raise NetworkError(f"The download from GitHub was interrupted ({_reason(e)}).") from None
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise TooLargeError(f"The response is larger than {max_bytes // 1024} KB.")
                chunks.append(chunk)
            return Response(resp.status, b"".join(chunks), headers, final)

    def get_json(self, url: str, *, hosts: frozenset[str], **kw):
        r = self.get(url, hosts=hosts, **kw)
        try:
            return r.json()
        except ValueError:
            from app.services.plugin_store.errors import InvalidDataError
            raise InvalidDataError(f"GitHub returned invalid JSON for {_short(url)}.") from None

    def download(self, url: str, dest: Path, *, hosts: frozenset[str], max_bytes: int,
                 accept: str = "application/octet-stream", cancel: threading.Event | None = None,
                 progress: Callable[[int, int], None] | None = None) -> tuple[int, str]:
        """Stream ``url`` into ``dest``. Returns (bytes, sha256 hex). ``dest`` is removed on any failure."""
        resp, headers, _final = self._open(url, hosts, accept, None, cancel)
        if resp is None:
            raise StoreError("Unexpected 'not modified' answer for a download.")
        dest = Path(dest)
        digest = hashlib.sha256()
        total = 0
        expected = _check_length(headers, max_bytes)
        last = 0.0
        try:
            with resp, open(dest, "wb") as out:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise CancelledError("Download cancelled.")
                    try:
                        chunk = resp.read(CHUNK)
                    except (TimeoutError, OSError, http.client.HTTPException) as e:
                        raise NetworkError(f"The download was interrupted ({_reason(e)}).") from None
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise TooLargeError(f"The plugin package is larger than {max_bytes // (1024 * 1024)} MB.")
                    digest.update(chunk)
                    out.write(chunk)
                    now = time.monotonic()
                    if progress and (now - last > 0.1):
                        last = now
                        progress(total, expected)
            if expected and total != expected:
                raise NetworkError("The download ended early (size does not match).")
            if progress:
                progress(total, expected or total)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return total, digest.hexdigest()


def _check_length(headers: dict[str, str], max_bytes: int) -> int:
    length = headers.get("content-length")
    if length and length.isdigit():
        n = int(length)
        if n > max_bytes:
            raise TooLargeError(f"The file is larger than the allowed {max_bytes // 1024} KB.")
        return n
    return 0


def _float(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _short(url: str) -> str:
    p = urlsplit(url)
    return f"{p.hostname}{p.path}"[:160]


def _reason(e: BaseException) -> str:
    r = getattr(e, "reason", None) or e
    return str(r)[:160] or type(e).__name__
