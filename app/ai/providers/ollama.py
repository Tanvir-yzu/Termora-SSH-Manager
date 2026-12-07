"""Ollama native API (local or self-hosted).

Request:  POST {base}/api/chat  {model, messages, stream, options:{num_predict, temperature}}
Response: {message:{content}, done, prompt_eval_count, eval_count, done_reason}
Stream:   NDJSON — one JSON object per line, the last one has done=true and the token counts
Models:   GET {base}/api/tags → {models:[{name, details}]}
Auth:     none by default; an optional key is sent as Bearer for servers behind an auth proxy.
"""
from __future__ import annotations

import json
import time
from collections.abc import Iterator

from app.ai.errors import AIError, AIErrorKind
from app.ai.http import CancelToken, default_error_mapper, monotonic_ms
from app.ai.models import (
    AIRequest,
    AIResponse,
    ConnectionResult,
    ModelInfo,
    StreamEvent,
    Usage,
)
from app.ai.providers.base import BaseProvider, ProviderSpec


class OllamaProvider(BaseProvider):
    spec = ProviderSpec(
        "ollama", "Ollama", "http://localhost:11434", requires_api_key=False, api_key_optional=True,
        base_url_label="Server URL", model_placeholder="e.g. llama3.2 (see “ollama list”)",
        help="Runs models on your own machine. Install Ollama, run “ollama pull <model>”, then discover models here.",
        docs_url="https://github.com/ollama/ollama/blob/main/docs/api.md",
        notes=("http:// is allowed for localhost. A remote Ollama server should be put behind HTTPS.",))

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def map_error(self, status: int, body: dict, text: str, headers: dict[str, str]) -> AIError:
        msg = str(body.get("error") if isinstance(body, dict) and body.get("error") else text or f"HTTP {status}")[:300]
        if status == 404 or ("model" in msg.lower() and "not found" in msg.lower()):
            return AIError(f"The model “{self.model}” is not installed on this Ollama server "
                           f"(run: ollama pull {self.model}). {msg}", AIErrorKind.INVALID_MODEL, status=status)
        return default_error_mapper(status, body, text, headers)

    def build_body(self, request: AIRequest, stream: bool) -> dict:
        options: dict = {"num_predict": self._max_tokens(request)}
        temp = self._temperature(request)
        if temp is not None:
            options["temperature"] = temp
        return {"model": self.model, "stream": stream, "options": options,
                "messages": [{"role": m.role, "content": m.content} for m in request.messages]}

    @staticmethod
    def _usage(d: dict) -> Usage:
        return Usage(d.get("prompt_eval_count"), d.get("eval_count")).normalized()

    def generate(self, request: AIRequest, cancel: CancelToken | None = None) -> AIResponse:
        token = self._token(cancel)
        start = time.perf_counter()
        data = self.http().request_json("POST", "/api/chat", self.build_body(request, False), cancel=token)
        if data.get("error"):
            raise self.map_error(500, data, "", {})
        return AIResponse(text=(data.get("message") or {}).get("content", ""), model=data.get("model") or self.model,
                          provider_type=self.spec.type_id, usage=self._usage(data),
                          finish_reason=data.get("done_reason") or "", latency_ms=monotonic_ms(start))

    def stream(self, request: AIRequest, cancel: CancelToken | None = None) -> Iterator[StreamEvent]:
        token = self._token(cancel)
        lines = self.http().stream_lines("POST", "/api/chat", self.build_body(request, True), cancel=token,
                                         headers={"Accept": "application/x-ndjson"})
        for line in lines:
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("error"):
                raise self.map_error(500, d, "", {})
            piece = (d.get("message") or {}).get("content", "")
            if piece:
                yield StreamEvent(text=piece)
            if d.get("done"):
                yield StreamEvent(done=True, usage=self._usage(d), finish_reason=d.get("done_reason") or "",
                                  model=d.get("model") or self.model)
                return
        yield StreamEvent(done=True, model=self.model)

    def list_models(self, cancel: CancelToken | None = None) -> list[ModelInfo]:
        data = self.http().request_json("GET", "/api/tags", cancel=self._token(cancel))
        out = []
        for m in data.get("models") or []:
            details = m.get("details") or {}
            label = " · ".join(x for x in (details.get("parameter_size"), details.get("quantization_level")) if x)
            out.append(ModelInfo(m.get("name") or m.get("model"), label))
        return sorted(out, key=lambda m: m.id)

    def test_connection(self, cancel: CancelToken | None = None) -> ConnectionResult:
        """Check the server and that the model is installed before a tiny generation."""
        from app.ai.errors import STATUS_LABELS
        from app.database.db import now_iso
        start = time.perf_counter()
        try:
            self.validate_config()
            installed = {m.id for m in self.list_models(cancel)}
        except AIError as e:
            return ConnectionResult(False, e.kind, e.label, e.user_message, monotonic_ms(start), model=self.model,
                                    config_name=self.config.name, provider_type=self.spec.type_id, tested_at=now_iso())
        names = installed | {n.split(":")[0] for n in installed if n.endswith(":latest")}
        if self.model not in names:
            msg = (f"Ollama is running, but the model “{self.model}” is not installed. Run: ollama pull {self.model}"
                   + (f"  (installed: {', '.join(sorted(installed)[:8])})" if installed else ""))
            return ConnectionResult(False, AIErrorKind.INVALID_MODEL, STATUS_LABELS[AIErrorKind.INVALID_MODEL], msg,
                                    monotonic_ms(start), model=self.model, config_name=self.config.name,
                                    provider_type=self.spec.type_id, tested_at=now_iso())
        return super().test_connection(cancel)
