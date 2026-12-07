"""OpenAI Chat Completions API and providers that implement it: OpenAI, DeepSeek, OpenRouter, custom.

Request:  POST {base}/chat/completions  {model, messages, stream, max_(completion_)tokens, ...}
Stream:   Server-Sent Events, ``data: {choices:[{delta:{content}}]}`` … ``data: [DONE]``
Models:   GET {base}/models  → {data:[{id, ...}]}
Auth:     ``Authorization: Bearer <key>``
"""
from __future__ import annotations

import json
from collections.abc import Iterator

from app.ai.errors import AIError, AIErrorKind
from app.ai.http import CancelToken, default_error_mapper, iter_sse, monotonic_ms
from app.ai.models import AIRequest, AIResponse, ModelInfo, StreamEvent, Usage
from app.ai.providers.base import BaseProvider, ProviderSpec

_MODEL_HINTS = ("model_not_found", "does not exist", "not a valid model", "invalid model", "unknown model",
                "model not found", "no such model", "is not supported")
_QUOTA_HINTS = ("insufficient_quota", "insufficient balance", "insufficient credits", "quota", "billing",
                "credit")


class OpenAICompatibleProvider(BaseProvider):
    max_tokens_field = "max_tokens"
    send_stream_usage = False         # stream_options.include_usage (not every server accepts it)

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def map_error(self, status: int, body: dict, text: str, headers: dict[str, str]) -> AIError:
        err = body.get("error") if isinstance(body, dict) else None
        code = str(err.get("code") or err.get("type") or "") if isinstance(err, dict) else ""
        msg = (str(err.get("message")) if isinstance(err, dict) and err.get("message") else
               err if isinstance(err, str) else text or f"HTTP {status}")[:300]
        low = f"{code} {msg}".lower()
        if status in (402,) or (status in (403, 429) and any(h in low for h in _QUOTA_HINTS)):
            return AIError(f"Quota or credit exhausted: {msg}", AIErrorKind.QUOTA, status=status)
        if status in (400, 404, 422) and any(h in low for h in _MODEL_HINTS) and "model" in low:
            return AIError(f"The model “{self.model}” is not available: {msg}", AIErrorKind.INVALID_MODEL,
                           status=status)
        if status == 404:
            return AIError(f"Endpoint not found (check the base URL): {msg}", AIErrorKind.INVALID_ENDPOINT,
                           status=status)
        return default_error_mapper(status, body, text, headers)

    # -- request building -----------------------------------------------------------------------------
    def build_body(self, request: AIRequest, stream: bool) -> dict:
        body: dict = {"model": self.model,
                      "messages": [{"role": m.role, "content": m.content} for m in request.messages],
                      self.max_tokens_field: self._max_tokens(request),
                      "stream": stream}
        temp = self._temperature(request)
        if temp is not None:
            body["temperature"] = temp
        if stream and self.send_stream_usage:
            body["stream_options"] = {"include_usage": True}
        return body

    @staticmethod
    def parse_usage(data: dict | None) -> Usage:
        if not isinstance(data, dict):
            return Usage()
        cost = data.get("cost")
        return Usage(data.get("prompt_tokens"), data.get("completion_tokens"), data.get("total_tokens"),
                     float(cost) if isinstance(cost, (int, float)) else None).normalized()

    @staticmethod
    def _content(value) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, list):   # content parts
            return "".join(p.get("text", "") for p in value if isinstance(p, dict))
        return ""

    # -- operations -------------------------------------------------------------------------------------
    def generate(self, request: AIRequest, cancel: CancelToken | None = None) -> AIResponse:
        import time
        token = self._token(cancel)
        start = time.perf_counter()
        data = self.http().request_json("POST", "/chat/completions", self.build_body(request, False), cancel=token)
        self._raise_inline_error(data)
        choices = data.get("choices") or []
        if not choices:
            raise AIError("The provider returned no choices.", AIErrorKind.UNKNOWN)
        first = choices[0]
        text = self._content((first.get("message") or {}).get("content"))
        return AIResponse(text=text, model=data.get("model") or self.model, provider_type=self.spec.type_id,
                          usage=self.parse_usage(data.get("usage")), finish_reason=first.get("finish_reason") or "",
                          latency_ms=monotonic_ms(start))

    def stream(self, request: AIRequest, cancel: CancelToken | None = None) -> Iterator[StreamEvent]:
        token = self._token(cancel)
        lines = self.http().stream_lines("POST", "/chat/completions", self.build_body(request, True), cancel=token,
                                         headers={"Accept": "text/event-stream"})
        usage, finish, model = Usage(), "", self.model
        for _event, data in iter_sse(lines):
            if data.strip() == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            self._raise_inline_error(chunk)
            model = chunk.get("model") or model
            if chunk.get("usage"):
                usage = self.parse_usage(chunk["usage"])
            for choice in chunk.get("choices") or []:
                piece = self._content((choice.get("delta") or {}).get("content"))
                if piece:
                    yield StreamEvent(text=piece)
                if choice.get("finish_reason"):
                    finish = choice["finish_reason"]
        yield StreamEvent(done=True, usage=usage, finish_reason=finish, model=model)

    def _raise_inline_error(self, data: dict) -> None:
        if isinstance(data, dict) and isinstance(data.get("error"), (dict, str)):
            err = data["error"]
            status = int(err.get("code")) if isinstance(err, dict) and str(err.get("code", "")).isdigit() else 500
            raise self.map_error(status, data, "", {})

    def list_models(self, cancel: CancelToken | None = None) -> list[ModelInfo]:
        data = self.http().request_json("GET", "/models", cancel=self._token(cancel))
        items = data.get("data") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise AIError("This endpoint does not list models; enter the model ID manually.",
                          AIErrorKind.NOT_SUPPORTED)
        out = []
        for m in items:
            if isinstance(m, dict) and m.get("id"):
                out.append(self._model_info(m))
        return sorted(out, key=lambda m: m.id)

    def _model_info(self, m: dict) -> ModelInfo:
        return ModelInfo(str(m["id"]), str(m.get("name") or ""), m.get("context_length") or m.get("context_window"))


class OpenAIProvider(OpenAICompatibleProvider):
    # Current OpenAI models (incl. reasoning models) take max_completion_tokens; max_tokens is deprecated.
    max_tokens_field = "max_completion_tokens"
    send_stream_usage = True
    spec = ProviderSpec(
        "openai", "OpenAI", "https://api.openai.com/v1", model_placeholder="e.g. a model ID from your OpenAI account",
        help="Create a key at platform.openai.com → API keys.", docs_url="https://platform.openai.com/docs/api-reference",
        key_prefix_hint="sk-", supports_custom_headers=True)


class DeepSeekProvider(OpenAICompatibleProvider):
    send_stream_usage = True
    spec = ProviderSpec(
        "deepseek", "DeepSeek", "https://api.deepseek.com", model_placeholder="e.g. deepseek-chat",
        help="Create a key at platform.deepseek.com → API keys.", docs_url="https://api-docs.deepseek.com/",
        key_prefix_hint="sk-")


class OpenRouterProvider(OpenAICompatibleProvider):
    spec = ProviderSpec(
        "openrouter", "OpenRouter", "https://openrouter.ai/api/v1", model_placeholder="e.g. vendor/model-name",
        help="Create a key at openrouter.ai → Keys. Model IDs look like vendor/model.",
        docs_url="https://openrouter.ai/docs", key_prefix_hint="sk-or-")

    def auth_headers(self) -> dict[str, str]:
        # Optional attribution header documented by OpenRouter (no user data).
        return {**super().auth_headers(), "X-Title": "Termora"}

    def build_body(self, request: AIRequest, stream: bool) -> dict:
        body = super().build_body(request, stream)
        body["usage"] = {"include": True}     # OpenRouter usage accounting: tokens + cost in the response
        return body

    def _model_info(self, m: dict) -> ModelInfo:
        info = super()._model_info(m)
        pricing = m.get("pricing") or {}
        try:   # published per-token USD prices → per 1M tokens
            info.input_price_per_mtok = float(pricing["prompt"]) * 1_000_000
            info.output_price_per_mtok = float(pricing["completion"]) * 1_000_000
        except (KeyError, TypeError, ValueError):
            pass
        return info


class CustomOpenAIProvider(OpenAICompatibleProvider):
    spec = ProviderSpec(
        "custom", "Custom (OpenAI-compatible)", "", requires_api_key=True, api_key_optional=True,
        supports_custom_headers=True, model_placeholder="model ID expected by your server",
        help="Any server implementing POST /chat/completions (LiteLLM, vLLM, LM Studio, Azure-style gateways…). "
             "Compatibility depends on the server: streaming, model listing and usage may not be supported.",
        notes=("Base URL should end where /chat/completions is appended, e.g. https://host/v1",))
