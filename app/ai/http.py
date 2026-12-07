"""Secure HTTP transport for provider adapters (standard library only).

* Every request re-validates the endpoint (scheme, resolved addresses — see endpoint.py).
* TLS certificates are always verified (system trust store); there is no option to disable it.
* Redirects are refused, so credentials are never forwarded to another host.
* Timeouts on connect/read; response bodies are size-limited.
* Streaming (SSE and NDJSON) can be cancelled from another thread: the socket is closed.
* HTTP errors are mapped to normalized AIError kinds by the adapter-supplied ``error_mapper``.
* Header values are never logged; secrets are registered for redaction.
"""
from __future__ import annotations

import json
import logging
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

from app.ai.endpoint import check_resolved, parse_endpoint
from app.ai.errors import AIError, AIErrorKind
from app.ai.redaction import redact_secrets

log = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_STREAM_BYTES = 32 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
USER_AGENT = "Termora/1.0"

ErrorMapper = Callable[[int, dict, str, dict[str, str]], AIError]


class CancelToken:
    """Cooperative cancellation shared between the GUI and a worker thread."""

    def __init__(self, event: threading.Event | None = None):
        self.event = event or threading.Event()
        self._lock = threading.Lock()
        self._response = None

    @property
    def cancelled(self) -> bool:
        return self.event.is_set()

    def cancel(self) -> None:
        self.event.set()
        with self._lock:
            resp, self._response = self._response, None
        if resp is not None:
            _hard_close(resp)

    def bind(self, response) -> None:
        with self._lock:
            self._response = response
        if self.event.is_set():
            _hard_close(response)

    def unbind(self) -> None:
        with self._lock:
            self._response = None

    def check(self) -> None:
        if self.event.is_set():
            raise AIError("The request was cancelled.", AIErrorKind.CANCELLED)


def _hard_close(resp) -> None:
    try:
        sock = resp.fp.raw._sock if hasattr(resp.fp, "raw") else None   # type: ignore[union-attr]
        if sock is not None:
            sock.shutdown(socket.SHUT_RDWR)
    except Exception:  # noqa: BLE001 - best effort
        pass
    try:
        resp.close()
    except Exception:  # noqa: BLE001
        pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AIError("The server tried to redirect the request to another address; refused for safety. "
                      "Check the API base URL.", AIErrorKind.INVALID_ENDPOINT, status=code)


def _opener(loopback: bool) -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()          # verifies certificates and host names
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    handlers: list = [urllib.request.HTTPSHandler(context=ctx), _NoRedirect()]
    if loopback:                                 # never send local traffic through a system proxy
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def default_error_mapper(status: int, body: dict, text: str, headers: dict[str, str]) -> AIError:
    msg = ""
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        msg = str(err.get("message") or "")
    elif isinstance(err, str):
        msg = err
    msg = (msg or text or f"HTTP {status}")[:300]
    retry_after = _retry_after(headers)
    if status in (401,):
        return AIError(f"Authentication failed: {msg}", AIErrorKind.AUTH, status=status)
    if status == 403:
        return AIError(f"Permission denied: {msg}", AIErrorKind.PERMISSION, status=status)
    if status == 404:
        return AIError(f"Not found (check the model ID and base URL): {msg}", AIErrorKind.INVALID_MODEL, status=status)
    if status == 408:
        return AIError("The provider timed out.", AIErrorKind.TIMEOUT, status=status)
    if status == 429:
        return AIError(f"Rate limited: {msg}", AIErrorKind.RATE_LIMITED, status=status, retry_after=retry_after)
    if status >= 500:
        return AIError(f"The provider is unavailable (HTTP {status}): {msg}", AIErrorKind.UNAVAILABLE,
                       status=status, retry_after=retry_after)
    return AIError(f"The provider rejected the request (HTTP {status}): {msg}", AIErrorKind.INVALID_REQUEST,
                   status=status)


def _retry_after(headers: dict[str, str]) -> float | None:
    value = {k.lower(): v for k, v in headers.items()}.get("retry-after")
    try:
        return max(0.0, min(float(value), 120.0)) if value is not None else None
    except ValueError:
        return None


class SecureHttpClient:
    def __init__(self, base_url: str, *, timeout: float = 60, allow_private: bool = False,
                 headers: dict[str, str] | None = None, error_mapper: ErrorMapper = default_error_mapper,
                 resolver=socket.getaddrinfo):
        self.endpoint = parse_endpoint(base_url)
        self.timeout = max(1.0, float(timeout))
        self.allow_private = allow_private
        self.headers = dict(headers or {})
        self.error_mapper = error_mapper
        self._resolver = resolver
        self._opener = _opener(self.endpoint.is_loopback)

    def url(self, path: str) -> str:
        return self.endpoint.url + ("" if path.startswith("/") else "/") + path

    # -- core ----------------------------------------------------------------------------------------
    def _open(self, method: str, path: str, body: dict | None, extra_headers: dict[str, str] | None,
              cancel: CancelToken | None):
        if cancel:
            cancel.check()
        check_resolved(self.endpoint, self.allow_private, self._resolver)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **self.headers, **(extra_headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.url(path), data=data, method=method, headers=headers)
        log.debug("AI HTTP %s %s", method, redact_secrets(req.full_url))
        try:
            resp = self._opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            raise self._http_error(e) from None
        except AIError:
            raise
        except TimeoutError:
            raise AIError(f"No response within {int(self.timeout)} s.", AIErrorKind.TIMEOUT) from None
        except ssl.SSLCertVerificationError as e:
            raise AIError(f"TLS certificate verification failed for {self.endpoint.host}: {e.verify_message}",
                          AIErrorKind.INVALID_ENDPOINT) from None
        except urllib.error.URLError as e:
            if cancel and cancel.cancelled:
                raise AIError("The request was cancelled.", AIErrorKind.CANCELLED) from None
            reason = e.reason
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise AIError(f"No response within {int(self.timeout)} s.", AIErrorKind.TIMEOUT) from None
            if isinstance(reason, ssl.SSLError):
                raise AIError(f"TLS error talking to {self.endpoint.host}: {reason}", AIErrorKind.NETWORK) from None
            if isinstance(reason, ConnectionRefusedError):
                raise AIError(f"Connection refused by {self.endpoint.host}:{self.endpoint.port}. "
                              "Is the server running?", AIErrorKind.NETWORK) from None
            raise AIError(f"Network error: {reason}", AIErrorKind.NETWORK) from None
        except (ConnectionError, OSError) as e:
            if cancel and cancel.cancelled:
                raise AIError("The request was cancelled.", AIErrorKind.CANCELLED) from None
            raise AIError(f"Network error: {e}", AIErrorKind.NETWORK) from None
        if cancel:
            cancel.bind(resp)
        return resp

    def _http_error(self, e: urllib.error.HTTPError) -> AIError:
        try:
            raw = e.read(64 * 1024).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            raw = ""
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        if isinstance(body, list) and body and isinstance(body[0], dict):   # Gemini sometimes wraps in a list
            body = body[0]
        headers = dict(e.headers.items()) if e.headers else {}
        err = self.error_mapper(e.code, body if isinstance(body, dict) else {}, raw[:300], headers)
        log.info("AI HTTP error %s (%s) from %s", e.code, err.kind, self.endpoint.host)
        return err

    def _read_all(self, resp, cancel: CancelToken | None) -> bytes:
        chunks, size = [], 0
        try:
            while True:
                block = resp.read(65536)
                if not block:
                    break
                size += len(block)
                if size > MAX_RESPONSE_BYTES:
                    raise AIError("The provider response is too large.", AIErrorKind.INVALID_REQUEST)
                chunks.append(block)
        except AIError:
            raise
        except TimeoutError:
            raise AIError(f"No response within {int(self.timeout)} s.", AIErrorKind.TIMEOUT) from None
        except (OSError, ValueError, AttributeError) as e:
            if cancel and cancel.cancelled:
                raise AIError("The request was cancelled.", AIErrorKind.CANCELLED) from None
            raise AIError(f"Network error while reading the response: {e}", AIErrorKind.NETWORK) from None
        finally:
            if cancel:
                cancel.unbind()
            resp.close()
        return b"".join(chunks)

    # -- public ------------------------------------------------------------------------------------
    def request_json(self, method: str, path: str, body: dict | None = None, *,
                     headers: dict[str, str] | None = None, cancel: CancelToken | None = None) -> Any:
        resp = self._open(method, path, body, headers, cancel)
        raw = self._read_all(resp, cancel)
        if cancel:
            cancel.check()
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise AIError("The provider returned a response that is not JSON. Check the base URL.",
                          AIErrorKind.INVALID_ENDPOINT) from None

    def stream_lines(self, method: str, path: str, body: dict | None = None, *,
                     headers: dict[str, str] | None = None, cancel: CancelToken | None = None) -> Iterator[str]:
        """Yield decoded lines of a streaming response (SSE or NDJSON)."""
        resp = self._open(method, path, body, headers, cancel)
        total = 0
        try:
            while True:
                if cancel:
                    cancel.check()
                try:
                    line = resp.readline(MAX_LINE_BYTES)
                except TimeoutError:
                    raise AIError(f"The stream stalled for {int(self.timeout)} s.", AIErrorKind.TIMEOUT) from None
                except (OSError, ValueError, AttributeError) as e:
                    if cancel and cancel.cancelled:
                        raise AIError("The request was cancelled.", AIErrorKind.CANCELLED) from None
                    raise AIError(f"The stream was interrupted: {e}", AIErrorKind.NETWORK) from None
                if not line:
                    if cancel:
                        cancel.check()
                    return
                total += len(line)
                if total > MAX_STREAM_BYTES:
                    raise AIError("The streamed response is too large.", AIErrorKind.INVALID_REQUEST)
                yield line.decode("utf-8", "replace").rstrip("\r\n")
        finally:
            if cancel:
                cancel.unbind()
            _hard_close(resp)


def iter_sse(lines: Iterator[str]) -> Iterator[tuple[str, str]]:
    """Parse Server-Sent Events into (event, data) pairs. Multi-line data fields are joined."""
    event, data = "", []
    for line in lines:
        if not line:
            if data:
                yield event or "message", "\n".join(data)
            event, data = "", []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if data:
        yield event or "message", "\n".join(data)


def monotonic_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)
