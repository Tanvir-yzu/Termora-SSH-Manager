"""Google Gemini API (Generative Language API).

Request:  POST {base}/models/{model}:generateContent   header x-goog-api-key (never in the URL)
          body {contents:[{role:user|model, parts:[{text}]}], systemInstruction:{parts:[{text}]},
                generationConfig:{maxOutputTokens, temperature}}
Response: {candidates:[{content:{parts:[{text}]}, finishReason}], usageMetadata:{promptTokenCount, ...}}
Stream:   POST {base}/models/{model}:streamGenerateContent?alt=sse  (SSE, each data = partial response)
Models:   GET {base}/models (paginated via pageToken), filtered to generateContent-capable models
"""
from __future__ import annotations

import json
import time
from collections.abc import Iterator
from urllib.parse import quote

from app.ai.errors import AIError, AIErrorKind
from app.ai.http import CancelToken, default_error_mapper, iter_sse, monotonic_ms
from app.ai.models import AIRequest, AIResponse, ModelInfo, StreamEvent, Usage
from app.ai.providers.base import BaseProvider, ProviderSpec


class GeminiProvider(BaseProvider):
    spec = ProviderSpec(
        "gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta",
        model_placeholder="e.g. a Gemini model ID", key_prefix_hint="AIza",
        help="Create a key in Google AI Studio → Get API key.", docs_url="https://ai.google.dev/api")

    def auth_headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self.api_key} if self.api_key else {}

    @property
    def model(self) -> str:
        return self.config.model_id.strip().removeprefix("models/")

    def map_error(self, status: int, body: dict, text: str, headers: dict[str, str]) -> AIError:
        err = body.get("error") if isinstance(body, dict) else None
        msg = str((err or {}).get("message") or text or f"HTTP {status}")[:300] if isinstance(err, dict) else \
            (text or f"HTTP {status}")[:300]
        gstatus = (err or {}).get("status", "") if isinstance(err, dict) else ""
        details = json.dumps((err or {}).get("details", "")) if isinstance(err, dict) else ""
        if "API_KEY_INVALID" in details or "api key not valid" in msg.lower() or status == 401 \
                or gstatus == "UNAUTHENTICATED":
            return AIError(f"Authentication failed: {msg}", AIErrorKind.AUTH, status=status)
        if status == 403 or gstatus == "PERMISSION_DENIED":
            return AIError(f"Permission denied: {msg}", AIErrorKind.PERMISSION, status=status)
        if status == 404 or gstatus == "NOT_FOUND":
            return AIError(f"The model “{self.model}” is not available: {msg}", AIErrorKind.INVALID_MODEL,
                           status=status)
        if status == 429 or gstatus == "RESOURCE_EXHAUSTED":
            kind = AIErrorKind.QUOTA if "quota" in msg.lower() and "per minute" not in msg.lower() \
                else AIErrorKind.RATE_LIMITED
            return AIError(f"Rate limit or quota reached: {msg}", kind, status=status)
        return default_error_mapper(status, body, text, headers)

    def build_body(self, request: AIRequest) -> dict:
        system, msgs = self.split_system(request.messages)
        body: dict = {"contents": [{"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
                                   for m in msgs]}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        cfg: dict = {"maxOutputTokens": self._max_tokens(request)}
        temp = self._temperature(request)
        if temp is not None:
            cfg["temperature"] = temp
        body["generationConfig"] = cfg
        return body

    @staticmethod
    def _usage(meta: dict | None) -> Usage:
        meta = meta or {}
        return Usage(meta.get("promptTokenCount"), meta.get("candidatesTokenCount"), meta.get("totalTokenCount")).normalized()

    @staticmethod
    def _text(data: dict) -> tuple[str, str]:
        cands = data.get("candidates") or []
        if not cands:
            block = (data.get("promptFeedback") or {}).get("blockReason")
            if block:
                raise AIError(f"Gemini blocked the prompt ({block}).", AIErrorKind.INVALID_REQUEST)
            return "", ""
        c = cands[0]
        parts = (c.get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts if not p.get("thought")), c.get("finishReason") or ""

    def _model_path(self, action: str) -> str:
        return f"/models/{quote(self.model, safe='.-_')}:{action}"

    def generate(self, request: AIRequest, cancel: CancelToken | None = None) -> AIResponse:
        token = self._token(cancel)
        start = time.perf_counter()
        data = self.http().request_json("POST", self._model_path("generateContent"), self.build_body(request),
                                        cancel=token)
        text, finish = self._text(data)
        return AIResponse(text=text, model=data.get("modelVersion") or self.model, provider_type=self.spec.type_id,
                          usage=self._usage(data.get("usageMetadata")), finish_reason=finish,
                          latency_ms=monotonic_ms(start))

    def stream(self, request: AIRequest, cancel: CancelToken | None = None) -> Iterator[StreamEvent]:
        token = self._token(cancel)
        lines = self.http().stream_lines("POST", self._model_path("streamGenerateContent") + "?alt=sse",
                                         self.build_body(request), cancel=token, headers={"Accept": "text/event-stream"})
        usage, finish, model = Usage(), "", self.model
        for _event, data in iter_sse(lines):
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if isinstance(chunk, dict) and chunk.get("error"):
                raise self.map_error(int(chunk["error"].get("code") or 500), chunk, "", {})
            text, f = self._text(chunk)
            if text:
                yield StreamEvent(text=text)
            finish = f or finish
            model = chunk.get("modelVersion") or model
            if chunk.get("usageMetadata"):
                usage = self._usage(chunk["usageMetadata"])
        yield StreamEvent(done=True, usage=usage, finish_reason=finish, model=model)

    def list_models(self, cancel: CancelToken | None = None) -> list[ModelInfo]:
        token = self._token(cancel)
        out, page = [], ""
        for _ in range(20):
            path = "/models?pageSize=1000" + (f"&pageToken={quote(page)}" if page else "")
            data = self.http().request_json("GET", path, cancel=token)
            for m in data.get("models") or []:
                if "generateContent" in (m.get("supportedGenerationMethods") or []):
                    out.append(ModelInfo(str(m.get("name", "")).removeprefix("models/"), m.get("displayName") or "",
                                         m.get("inputTokenLimit")))
            page = data.get("nextPageToken") or ""
            if not page:
                break
        return sorted(out, key=lambda m: m.id)
