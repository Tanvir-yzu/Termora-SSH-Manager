"""Anthropic Messages API (not OpenAI-compatible).

Request:  POST {base}/v1/messages  headers x-api-key, anthropic-version
          body {model, max_tokens (required), system (top-level), messages:[{role:user|assistant, content}]}
Response: {content:[{type:"text", text}], usage:{input_tokens, output_tokens}, stop_reason, model}
Stream:   SSE events message_start, content_block_delta (text_delta), message_delta (usage), message_stop, error
Models:   GET {base}/v1/models (paginated: has_more / last_id → after_id)
"""
from __future__ import annotations

import json
import time
from collections.abc import Iterator

from app.ai.errors import AIError, AIErrorKind
from app.ai.http import CancelToken, default_error_mapper, iter_sse, monotonic_ms
from app.ai.models import AIRequest, AIResponse, ModelInfo, StreamEvent, Usage
from app.ai.providers.base import BaseProvider, ProviderSpec

ANTHROPIC_VERSION = "2023-06-01"


class AnthropicProvider(BaseProvider):
    spec = ProviderSpec(
        "anthropic", "Anthropic Claude", "https://api.anthropic.com", model_placeholder="e.g. a Claude model ID",
        help="Create a key in the Claude Console → API keys.", docs_url="https://docs.anthropic.com/en/api",
        key_prefix_hint="sk-ant-")

    def auth_headers(self) -> dict[str, str]:
        h = {"anthropic-version": ANTHROPIC_VERSION}
        if self.api_key:
            h["x-api-key"] = self.api_key
        return h

    def _path(self, path: str) -> str:
        # Accept both https://api.anthropic.com and https://api.anthropic.com/v1 as base URL.
        return path if not self.base_url.rstrip("/").endswith("/v1") else path.removeprefix("/v1")

    def map_error(self, status: int, body: dict, text: str, headers: dict[str, str]) -> AIError:
        err = body.get("error") if isinstance(body, dict) else None
        etype = err.get("type", "") if isinstance(err, dict) else ""
        msg = (err.get("message") if isinstance(err, dict) else "") or text or f"HTTP {status}"
        msg = str(msg)[:300]
        if etype == "authentication_error" or status == 401:
            return AIError(f"Authentication failed: {msg}", AIErrorKind.AUTH, status=status)
        if etype == "permission_error" or status == 403:
            return AIError(f"Permission denied: {msg}", AIErrorKind.PERMISSION, status=status)
        if etype == "not_found_error" or status == 404:
            if "model" in msg.lower():
                return AIError(f"The model “{self.model}” is not available: {msg}", AIErrorKind.INVALID_MODEL,
                               status=status)
            return AIError(f"Endpoint not found (check the base URL): {msg}", AIErrorKind.INVALID_ENDPOINT,
                           status=status)
        if etype == "invalid_request_error" and "model" in msg.lower():
            return AIError(f"Invalid model: {msg}", AIErrorKind.INVALID_MODEL, status=status)
        if "credit balance" in msg.lower() or "billing" in msg.lower():
            return AIError(f"Quota or credit exhausted: {msg}", AIErrorKind.QUOTA, status=status)
        if etype == "overloaded_error" or status == 529:
            return AIError(f"Anthropic is overloaded: {msg}", AIErrorKind.UNAVAILABLE, status=status)
        return default_error_mapper(status, body, text, headers)

    def build_body(self, request: AIRequest, stream: bool) -> dict:
        system, msgs = self.split_system(request.messages)
        body: dict = {"model": self.model, "max_tokens": self._max_tokens(request),
                      "messages": [{"role": "assistant" if m.role == "assistant" else "user", "content": m.content}
                                   for m in msgs]}
        if system:
            body["system"] = system
        temp = self._temperature(request)
        if temp is not None:
            body["temperature"] = temp
        if stream:
            body["stream"] = True
        return body

    def generate(self, request: AIRequest, cancel: CancelToken | None = None) -> AIResponse:
        token = self._token(cancel)
        start = time.perf_counter()
        data = self.http().request_json("POST", self._path("/v1/messages"), self.build_body(request, False),
                                        cancel=token)
        if data.get("type") == "error":
            raise self.map_error(500, data, "", {})
        text = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")
        u = data.get("usage") or {}
        return AIResponse(text=text, model=data.get("model") or self.model, provider_type=self.spec.type_id,
                          usage=Usage(u.get("input_tokens"), u.get("output_tokens")).normalized(),
                          finish_reason=data.get("stop_reason") or "", latency_ms=monotonic_ms(start))

    def stream(self, request: AIRequest, cancel: CancelToken | None = None) -> Iterator[StreamEvent]:
        token = self._token(cancel)
        lines = self.http().stream_lines("POST", self._path("/v1/messages"), self.build_body(request, True),
                                         cancel=token, headers={"Accept": "text/event-stream"})
        inp = out = None
        finish, model = "", self.model
        for event, data in iter_sse(lines):
            try:
                payload = json.loads(data)
            except ValueError:
                continue
            kind = payload.get("type") or event
            if kind == "error":
                raise self.map_error(500, payload, "", {})
            if kind == "message_start":
                msg = payload.get("message") or {}
                model = msg.get("model") or model
                inp = (msg.get("usage") or {}).get("input_tokens", inp)
            elif kind == "content_block_delta":
                delta = payload.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    yield StreamEvent(text=delta["text"])
            elif kind == "message_delta":
                finish = (payload.get("delta") or {}).get("stop_reason") or finish
                out = (payload.get("usage") or {}).get("output_tokens", out)
            elif kind == "message_stop":
                break
        yield StreamEvent(done=True, usage=Usage(inp, out).normalized(), finish_reason=finish, model=model)

    def list_models(self, cancel: CancelToken | None = None) -> list[ModelInfo]:
        token = self._token(cancel)
        out, after = [], None
        for _ in range(20):   # pagination guard
            path = self._path("/v1/models") + "?limit=1000" + (f"&after_id={after}" if after else "")
            data = self.http().request_json("GET", path, cancel=token)
            for m in data.get("data") or []:
                out.append(ModelInfo(m["id"], m.get("display_name") or ""))
            if not data.get("has_more"):
                break
            after = data.get("last_id")
        return out
