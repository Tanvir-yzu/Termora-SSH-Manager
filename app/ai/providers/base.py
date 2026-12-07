"""Common provider interface. Adapters translate between the normalized models and one provider API."""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field

from app.ai.endpoint import parse_endpoint, validate_headers
from app.ai.errors import AIError, AIErrorKind
from app.ai.http import (
    CancelToken,
    SecureHttpClient,
    default_error_mapper,
    monotonic_ms,
)
from app.ai.models import (
    AIRequest,
    AIResponse,
    ChatMessage,
    ConnectionResult,
    ModelInfo,
    ProviderConfig,
    StreamEvent,
)

TEST_PROMPT = "Reply with the single word OK."
TEST_MAX_TOKENS = 16


@dataclass(frozen=True)
class ProviderSpec:
    """Static description of a provider type, used by the registry and the settings UI."""
    type_id: str
    display_name: str
    default_base_url: str
    requires_api_key: bool = True
    api_key_optional: bool = False
    supports_streaming: bool = True
    supports_model_discovery: bool = True
    supports_custom_headers: bool = False
    base_url_label: str = "API base URL"
    base_url_editable: bool = True
    model_placeholder: str = ""
    help: str = ""
    docs_url: str = ""
    key_prefix_hint: str = ""
    notes: tuple[str, ...] = field(default_factory=tuple)


class BaseProvider(ABC):
    """One configured provider. Instances are cheap; create one per request or test."""

    spec: ProviderSpec

    def __init__(self, config: ProviderConfig, api_key: str | None = None,
                 custom_headers: dict[str, str] | None = None, *, resolver=None):
        self.config = config
        self.api_key = api_key or None
        self.custom_headers = validate_headers(custom_headers or {}) if custom_headers else {}
        self._resolver = resolver
        self._cancel: CancelToken | None = None

    # -- configuration ---------------------------------------------------------------------------------
    @property
    def base_url(self) -> str:
        return (self.config.base_url or self.spec.default_base_url).strip()

    @property
    def model(self) -> str:
        return self.config.model_id.strip()

    def validate_config(self, require_model: bool = True) -> None:
        """Raise AIError(INVALID_CONFIG/INVALID_ENDPOINT/CREDENTIAL) if the configuration cannot work."""
        if not self.config.name.strip():
            raise AIError("Give the configuration a name.", AIErrorKind.INVALID_CONFIG)
        parse_endpoint(self.base_url)
        if self.spec.requires_api_key and not self.spec.api_key_optional and not self.api_key:
            raise AIError(f"{self.spec.display_name} needs an API key. Add it in the configuration.",
                          AIErrorKind.CREDENTIAL)
        if require_model and not self.model:
            raise AIError("Enter a model ID (or pick one with “Discover models”).", AIErrorKind.INVALID_CONFIG)
        if not 1 <= int(self.config.timeout) <= 600:
            raise AIError("The timeout must be between 1 and 600 seconds.", AIErrorKind.INVALID_CONFIG)

    def http(self, timeout: float | None = None) -> SecureHttpClient:
        kwargs = {"resolver": self._resolver} if self._resolver else {}
        return SecureHttpClient(self.base_url, timeout=timeout or self.config.timeout,
                                allow_private=self.config.allow_private_network,
                                headers={**self.auth_headers(), **self.custom_headers},
                                error_mapper=self.map_error, **kwargs)

    def auth_headers(self) -> dict[str, str]:
        return {}

    def map_error(self, status: int, body: dict, text: str, headers: dict[str, str]) -> AIError:
        return default_error_mapper(status, body, text, headers)

    # -- operations --------------------------------------------------------------------------------------
    @abstractmethod
    def generate(self, request: AIRequest, cancel: CancelToken | None = None) -> AIResponse: ...

    def stream(self, request: AIRequest, cancel: CancelToken | None = None) -> Iterator[StreamEvent]:
        """Default: no streaming — yield the full response as one event."""
        resp = self.generate(request, cancel)
        yield StreamEvent(text=resp.text)
        yield StreamEvent(done=True, usage=resp.usage, finish_reason=resp.finish_reason, model=resp.model)

    def list_models(self, cancel: CancelToken | None = None) -> list[ModelInfo]:
        raise AIError(f"{self.spec.display_name} does not offer model discovery; enter the model ID manually.",
                      AIErrorKind.NOT_SUPPORTED)

    def cancel_request(self) -> None:
        if self._cancel:
            self._cancel.cancel()

    def test_connection(self, cancel: CancelToken | None = None) -> ConnectionResult:
        """Send a real, minimal generation request (validates key, endpoint and model together)."""
        from app.ai.errors import STATUS_LABELS
        from app.database.db import now_iso
        start = time.perf_counter()
        base = dict(model=self.model, config_name=self.config.name, provider_type=self.spec.type_id,
                    tested_at=now_iso())
        try:
            self.validate_config()
            # No temperature: some models (e.g. reasoning models) reject non-default values.
            resp = self.generate(AIRequest([ChatMessage("user", TEST_PROMPT)], max_output_tokens=TEST_MAX_TOKENS,
                                           task="test"), cancel)
        except AIError as e:
            return ConnectionResult(False, e.kind, e.label, e.user_message, monotonic_ms(start), **base)
        summary = " ".join(resp.text.split())[:80] or "(empty reply — the model answered with no text)"
        return ConnectionResult(True, "connected", STATUS_LABELS["connected"],
                                f"{self.spec.display_name} answered with model {resp.model or self.model}.",
                                monotonic_ms(start), summary=summary,
                                **{**base, "model": resp.model or self.model})

    # -- helpers ---------------------------------------------------------------------------------------
    def _token(self, cancel: CancelToken | None) -> CancelToken:
        self._cancel = cancel or CancelToken()
        return self._cancel

    def _max_tokens(self, request: AIRequest) -> int:
        return int(request.max_output_tokens or self.config.max_output_tokens or 1024)

    def _temperature(self, request: AIRequest) -> float | None:
        return request.temperature if request.temperature is not None else self.config.temperature

    @staticmethod
    def split_system(messages: list[ChatMessage]) -> tuple[str, list[ChatMessage]]:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        return system, [m for m in messages if m.role != "system"]
