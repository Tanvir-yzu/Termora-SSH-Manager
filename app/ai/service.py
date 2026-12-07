"""Unified AI service: the only entry point AI Chat, AI Debugger and AI Agent use.

Responsibilities: resolve the provider (default or explicit), run the request on a worker thread,
stream deltas back to the GUI thread, apply timeouts, retry *temporary* failures with backoff, honour
cancellation (no duplicate output after cancel), optionally fall back to the configured fallback
provider (announced, never silent), and record usage metadata (never prompt or response text).
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Signal

from app.ai.errors import FALLBACK_ON, AIError, AIErrorKind
from app.ai.http import CancelToken
from app.ai.manager import ProviderManager
from app.ai.models import AIRequest, AIResponse, ChatMessage, ProviderConfig, Usage
from app.ai.repository import AIProviderRepository

log = logging.getLogger(__name__)

MAX_RETRIES = 5
MAX_BACKOFF = 30.0


@dataclass
class ServiceOptions:
    retries: int = 2
    fallback_enabled: bool = False


@dataclass
class _Outcome:
    response: AIResponse | None = None
    error: AIError | None = None
    attempts: int = 0
    notices: list[str] = field(default_factory=list)


class AIRequestHandle:
    """Returned by :meth:`AIService.submit`. ``cancel()`` stops the request and suppresses callbacks."""

    def __init__(self, request_id: str, token: CancelToken, on_cancel: Callable[[str], None] | None = None):
        self.request_id = request_id
        self.token = token
        self.task = None
        self._on_cancel = on_cancel

    def cancel(self) -> None:
        if self.token.cancelled:
            return
        self.token.cancel()          # closes the HTTP connection, stops streaming
        if self.task is not None:
            self.task.cancel()       # suppresses any late callback → no duplicate output
        if self._on_cancel:
            self._on_cancel(self.request_id)

    @property
    def active(self) -> bool:
        return self.task is not None and self.task.active and not self.token.cancelled


class AIService(QObject):
    request_started = Signal(str, str, str)     # request_id, task, config name
    request_finished = Signal(str, str)         # request_id, status ("ok" or error kind)
    usage_changed = Signal()

    def __init__(self, manager: ProviderManager, repo: AIProviderRepository,
                 options: Callable[[], ServiceOptions] | None = None, parent: QObject | None = None):
        super().__init__(parent)
        self.manager = manager
        self.repo = repo
        self._options = options or ServiceOptions
        self._sleep = lambda token, seconds: token.event.wait(seconds)
        self._active: dict[str, AIRequestHandle] = {}
        self._lock = threading.Lock()

    # -- synchronous core (runs on a worker thread; also used directly by tests) ---------------------
    def execute(self, request: AIRequest, *, config_id: int | None = None, stream: bool = True,
                on_chunk: Callable[[str], None] | None = None, on_notice: Callable[[str], None] | None = None,
                token: CancelToken | None = None, request_id: str | None = None) -> AIResponse:
        token = token or CancelToken()
        request_id = request_id or uuid.uuid4().hex[:12]
        opts = self._options()
        retries = max(0, min(int(opts.retries), MAX_RETRIES))
        primary = self.manager.resolve(config_id)
        plan: list[ProviderConfig] = [primary]
        fallback = self.repo.fallback() if opts.fallback_enabled else None
        if fallback and fallback.id != primary.id and fallback.is_enabled:
            plan.append(fallback)
        notice = on_notice or (lambda _m: None)
        last: AIError | None = None
        for index, cfg in enumerate(plan):
            if index:
                assert last is not None
                if last.kind not in FALLBACK_ON:
                    break
                notice(f"“{plan[0].name}” failed ({last.label}). Using the fallback provider “{cfg.name}” "
                       "as configured in Settings → AI Providers.")
                log.warning("AI request %s: falling back from %r to %r after %s", request_id, plan[0].name,
                            cfg.name, last.kind)
            outcome = self._run_one(cfg, request, stream, on_chunk, notice, token, request_id, retries)
            fallback_from = plan[0].name if index else ""
            if outcome.response is not None:
                resp = outcome.response
                resp.fallback_from = fallback_from
                resp.request_id = request_id
                self._log(request_id, cfg, request.task, "ok", "", resp.usage, resp.latency_ms, fallback_from,
                          outcome.attempts, resp.model)
                return resp
            last = outcome.error
            assert last is not None
            self._log(request_id, cfg, request.task, "error", last.kind, None, None, fallback_from, outcome.attempts,
                      cfg.model_id)
            if last.kind == AIErrorKind.CANCELLED or getattr(last, "partial_output", False):
                break
        assert last is not None
        raise last

    def _run_one(self, cfg: ProviderConfig, request: AIRequest, stream: bool, on_chunk, notice,
                 token: CancelToken, request_id: str, retries: int) -> _Outcome:
        out = _Outcome()
        try:
            adapter = self.manager.adapter(cfg)
            adapter.validate_config()
        except AIError as e:
            out.error = e
            return out
        log.info("AI request %s: task=%s provider=%r type=%s model=%s stream=%s", request_id, request.task, cfg.name,
                 cfg.provider_type, cfg.model_id, stream)
        for attempt in range(retries + 1):
            out.attempts = attempt + 1
            delivered = False
            try:
                token.check()
                start = time.perf_counter()
                if stream and adapter.spec.supports_streaming:
                    parts: list[str] = []
                    usage, finish, model = Usage(), "", adapter.model
                    for ev in adapter.stream(request, token):
                        if ev.text:
                            token.check()
                            parts.append(ev.text)
                            delivered = True
                            if on_chunk:
                                on_chunk(ev.text)
                        if ev.done:
                            usage = ev.usage or Usage()
                            finish, model = ev.finish_reason, ev.model or model
                    token.check()
                    resp = AIResponse("".join(parts), model, cfg.provider_type, usage.normalized(), finish,
                                      round((time.perf_counter() - start) * 1000, 1))
                else:
                    resp = adapter.generate(request, token)
                    token.check()
                    if on_chunk and resp.text:
                        on_chunk(resp.text)
                resp.config_id, resp.config_name = cfg.id, cfg.name
                log.info("AI request %s completed in %.0f ms (attempt %d)", request_id, resp.latency_ms, attempt + 1)
                out.response = resp
                return out
            except AIError as e:
                if token.cancelled or e.kind == AIErrorKind.CANCELLED:
                    out.error = AIError("The request was cancelled.", AIErrorKind.CANCELLED)
                    log.info("AI request %s cancelled", request_id)
                    return out
                if delivered:
                    # Part of the answer is already on screen; retrying or falling back would duplicate it.
                    e.partial_output = True   # type: ignore[attr-defined]
                    out.error = e
                    log.warning("AI request %s failed mid-stream: %s", request_id, e.kind)
                    return out
                out.error = e
                if not e.retryable or attempt >= retries:
                    log.warning("AI request %s failed: %s (attempt %d)", request_id, e.kind, attempt + 1)
                    return out
                delay = min(MAX_BACKOFF, e.retry_after if e.retry_after is not None else 1.5 * (2 ** attempt))
                notice(f"{cfg.name}: {e.label.lower()} — retrying in {delay:.0f} s (attempt {attempt + 2} of "
                       f"{retries + 1})…")
                log.info("AI request %s: %s, retrying in %.1f s", request_id, e.kind, delay)
                if self._sleep(token, delay):
                    out.error = AIError("The request was cancelled.", AIErrorKind.CANCELLED)
                    return out
        return out

    def _log(self, request_id, cfg, task, status, error_kind, usage: Usage | None, latency, fallback_from, attempts,
             model) -> None:
        if task == "test":
            return
        usage = usage or Usage()
        est = self.estimate_cost(cfg, model, usage)
        try:
            self.repo.log_request(request_id=request_id, config_id=cfg.id, config_name=cfg.name,
                                  provider_type=cfg.provider_type, model_id=model, task=task, status=status,
                                  error_kind=error_kind, input_tokens=usage.input_tokens,
                                  output_tokens=usage.output_tokens, total_tokens=usage.total_tokens,
                                  reported_cost=usage.reported_cost, estimated_cost=est, latency_ms=latency,
                                  fallback_from=fallback_from, attempts=attempts)
        except Exception as e:  # noqa: BLE001 - statistics must never break a request
            log.warning("Could not record AI usage: %s", e)

    def estimate_cost(self, cfg: ProviderConfig, model: str, usage: Usage) -> float | None:
        """Estimate from user-entered prices, else published model prices (OpenRouter). None if unknown."""
        if usage.input_tokens is None or usage.output_tokens is None:
            return None
        pin, pout = cfg.input_price_per_mtok, cfg.output_price_per_mtok
        if (pin is None or pout is None) and cfg.id is not None:
            cached = self.repo.cached_model(cfg.id, model) or self.repo.cached_model(cfg.id, cfg.model_id)
            if cached:
                pin = pin if pin is not None else cached.input_price_per_mtok
                pout = pout if pout is not None else cached.output_price_per_mtok
        if pin is None or pout is None:
            return None
        return round(usage.input_tokens * pin / 1e6 + usage.output_tokens * pout / 1e6, 6)

    # -- asynchronous API for the GUI ----------------------------------------------------------------
    def submit(self, messages: list[ChatMessage], *, task: str = "chat", config_id: int | None = None,
               stream: bool = True, max_output_tokens: int | None = None, temperature: float | None = None,
               on_chunk: Callable[[str], None] | None = None, on_done: Callable[[AIResponse], None] | None = None,
               on_error: Callable[[AIError], None] | None = None, on_notice: Callable[[str], None] | None = None,
               context: QObject | None = None) -> AIRequestHandle:
        """Start a request on the thread pool; callbacks run on the GUI thread."""
        from app.workers.tasks import run_task

        request_id = uuid.uuid4().hex[:12]
        token = CancelToken()
        handle = AIRequestHandle(request_id, token, lambda rid: self._finish(rid, AIErrorKind.CANCELLED))
        req = AIRequest(list(messages), max_output_tokens, temperature, task)
        try:
            name = self.manager.resolve(config_id).name
        except AIError:
            name = ""

        def work(progress):
            return self.execute(req, config_id=config_id, stream=stream, token=token, request_id=request_id,
                                on_chunk=lambda t: progress(("chunk", t)),
                                on_notice=lambda m: progress(("notice", m)))

        def on_progress(item):
            kind, value = item
            if token.cancelled:
                return
            if kind == "chunk" and on_chunk:
                on_chunk(value)
            elif kind == "notice" and on_notice:
                on_notice(value)

        def done(resp: AIResponse):
            self._finish(request_id, "ok")
            if on_done and not token.cancelled:
                on_done(resp)

        def failed(err: BaseException):
            if not isinstance(err, AIError):
                log.error("Unexpected AI failure: %s", type(err).__name__)
                err = AIError("An unexpected error occurred; details are in the log file.", AIErrorKind.UNKNOWN)
            self._finish(request_id, err.kind)
            if on_error and not token.cancelled:
                on_error(err)

        with self._lock:
            self._active[request_id] = handle
        self.request_started.emit(request_id, task, name)
        handle.task = run_task(work, on_done=done, on_error=failed, on_progress=on_progress, context=context)
        return handle

    def _finish(self, request_id: str, status: str) -> None:
        with self._lock:
            known = self._active.pop(request_id, None) is not None
        if known:
            self.request_finished.emit(request_id, status)
            self.usage_changed.emit()

    def active_requests(self) -> int:
        with self._lock:
            return sum(1 for h in self._active.values() if h.active)

    def cancel_all(self) -> None:
        with self._lock:
            handles = list(self._active.values())
        for h in handles:
            h.cancel()

    # -- convenience --------------------------------------------------------------------------------
    def is_configured(self) -> bool:
        try:
            self.manager.resolve(None)
            return True
        except AIError:
            return False
