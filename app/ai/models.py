"""Provider-independent data models used by every adapter, the service and the UI."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ProviderConfig:
    """A saved provider configuration. Secrets are NOT part of this object (see credentials.py)."""
    name: str
    provider_type: str
    model_id: str = ""
    base_url: str = ""
    timeout: int = 60
    is_enabled: bool = True
    is_default: bool = False
    is_fallback: bool = False
    allow_private_network: bool = False
    max_output_tokens: int = 2048
    temperature: float | None = None
    input_price_per_mtok: float | None = None    # user-entered USD per 1M tokens (estimates only)
    output_price_per_mtok: float | None = None
    has_custom_headers: bool = False
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    id: int | None = None
    last_connection_status: str = ""
    last_connection_message: str = ""
    last_latency_ms: float | None = None
    last_tested_at: str | None = None
    last_connected_at: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @property
    def credential_ref(self) -> str:
        return f"ai-provider:{self.uid}"

    @property
    def headers_ref(self) -> str:
        return f"ai-headers:{self.uid}"

    def __repr__(self) -> str:  # keep reprs short and obviously secret-free
        return f"ProviderConfig(id={self.id}, name={self.name!r}, type={self.provider_type}, model={self.model_id!r})"


@dataclass
class ChatMessage:
    role: str        # system | user | assistant
    content: str


@dataclass
class AIRequest:
    messages: list[ChatMessage]
    max_output_tokens: int | None = None
    temperature: float | None = None
    task: str = "chat"   # chat | debugger | agent | test — for statistics only


@dataclass
class Usage:
    """Token usage as *reported by the provider*. ``None`` means the provider did not report it."""
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    reported_cost: float | None = None     # provider-reported charge (e.g. OpenRouter), USD

    @property
    def available(self) -> bool:
        return any(v is not None for v in (self.input_tokens, self.output_tokens, self.total_tokens))

    def normalized(self) -> Usage:
        total = self.total_tokens
        if total is None and self.input_tokens is not None and self.output_tokens is not None:
            total = self.input_tokens + self.output_tokens
        return Usage(self.input_tokens, self.output_tokens, total, self.reported_cost)


@dataclass
class AIResponse:
    text: str
    model: str
    provider_type: str
    usage: Usage = field(default_factory=Usage)
    finish_reason: str = ""
    latency_ms: float = 0.0
    config_id: int | None = None
    config_name: str = ""
    fallback_from: str = ""       # name of the configuration that failed, if fallback was used
    request_id: str = ""


@dataclass
class StreamEvent:
    """One piece of a streamed response: ``text`` deltas, then a final event with ``done=True``."""
    text: str = ""
    done: bool = False
    usage: Usage | None = None
    finish_reason: str = ""
    model: str = ""


@dataclass
class ModelInfo:
    id: str
    display_name: str = ""
    context_length: int | None = None
    input_price_per_mtok: float | None = None    # from provider metadata, when published (OpenRouter)
    output_price_per_mtok: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ConnectionResult:
    ok: bool
    status: str            # "connected" or an AIErrorKind
    label: str
    message: str
    latency_ms: float | None = None
    model: str = ""
    config_name: str = ""
    provider_type: str = ""
    tested_at: str = ""
    summary: str = ""      # short, sanitized excerpt of the provider's reply
