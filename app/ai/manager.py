"""Provider manager: configurations + credentials → ready-to-use adapters.

Everything that needs both the database and Credential Manager goes through here, so the UI and
the AI service never handle raw keys beyond the moment the user types one in.
"""
from __future__ import annotations

import logging

from app.ai.credentials import AICredentialManager
from app.ai.endpoint import parse_endpoint, validate_headers
from app.ai.errors import AIError, AIErrorKind
from app.ai.http import CancelToken
from app.ai.models import ConnectionResult, ModelInfo, ProviderConfig
from app.ai.providers.base import BaseProvider
from app.ai.redaction import mask_key
from app.ai.registry import ProviderRegistry
from app.ai.repository import AIProviderRepository

log = logging.getLogger(__name__)

KEEP = object()   # sentinel: leave the stored key / headers unchanged


class ProviderManager:
    def __init__(self, repo: AIProviderRepository, credentials: AICredentialManager,
                 registry: ProviderRegistry | None = None, resolver=None):
        self.repo = repo
        self.credentials = credentials
        self.registry = registry or ProviderRegistry()
        self._resolver = resolver   # tests inject a resolver; production uses DNS

    # -- configuration lifecycle --------------------------------------------------------------------
    def validate(self, config: ProviderConfig, api_key: str | None, headers: dict[str, str] | None,
                 require_key: bool) -> None:
        spec = self.registry.spec(config.provider_type)
        if not config.name.strip():
            raise AIError("Give the configuration a name.", AIErrorKind.INVALID_CONFIG)
        if len(config.name.strip()) > 80:
            raise AIError("The name is too long (80 characters max).", AIErrorKind.INVALID_CONFIG)
        if config.base_url.strip() or not spec.default_base_url:
            ep = parse_endpoint(config.base_url or spec.default_base_url)
            if ep.scheme == "http" and not ep.is_loopback and not config.allow_private_network:
                raise AIError("Remote API endpoints must use https://. Plain http:// is only allowed for localhost, "
                              "or for a LAN server when “Allow private network address” is enabled.",
                              AIErrorKind.INVALID_ENDPOINT)
        if not config.model_id.strip():
            raise AIError("Enter a model ID.", AIErrorKind.INVALID_CONFIG)
        if not 1 <= int(config.timeout) <= 600:
            raise AIError("The timeout must be between 1 and 600 seconds.", AIErrorKind.INVALID_CONFIG)
        if not 1 <= int(config.max_output_tokens) <= 1_000_000:
            raise AIError("Max output tokens must be a positive number.", AIErrorKind.INVALID_CONFIG)
        if headers:
            if not spec.supports_custom_headers:
                raise AIError(f"{spec.display_name} does not use custom headers.", AIErrorKind.INVALID_CONFIG)
            validate_headers(headers)
        if require_key and spec.requires_api_key and not spec.api_key_optional and not api_key:
            raise AIError(f"{spec.display_name} needs an API key.", AIErrorKind.CREDENTIAL)

    def save(self, config: ProviderConfig, api_key=KEEP, headers=KEEP) -> ProviderConfig:
        """Create or update a configuration. ``api_key``/``headers``: new value, "" / {} to remove, KEEP."""
        creating = config.id is None
        key_for_check = None if api_key is KEEP else api_key
        if not creating and api_key is KEEP:
            key_for_check = "kept" if self.credentials.exists(config.credential_ref) else None
        self.validate(config, key_for_check, None if headers is KEEP else headers, require_key=True)
        if headers is not KEEP:
            config.has_custom_headers = bool(headers)
        if creating:
            saved = self.repo.create(config)
            try:
                self._store_secrets(saved, api_key, headers)
            except AIError:
                self.repo.delete(saved.id)   # never keep a config whose key could not be stored securely
                raise
        else:
            self._store_secrets(config, api_key, headers)
            saved = self.repo.update(config)
        log.info("Saved AI provider configuration %r (%s, model %s)", saved.name, saved.provider_type, saved.model_id)
        return saved

    def _store_secrets(self, config: ProviderConfig, api_key, headers) -> None:
        if api_key is not KEEP:
            if api_key:
                self.credentials.save(config.credential_ref, api_key)
            else:
                self.credentials.delete(config.credential_ref)
        if headers is not KEEP:
            self.credentials.save_headers(config.headers_ref, dict(headers or {}))

    def delete(self, config_id: int) -> None:
        cfg = self.repo.get(config_id)
        if cfg is None:
            return
        self.repo.delete(config_id)
        self.credentials.delete(cfg.credential_ref)
        self.credentials.delete(cfg.headers_ref)
        log.info("Deleted AI provider configuration %r", cfg.name)

    def has_key(self, config: ProviderConfig) -> bool:
        return self.credentials.exists(config.credential_ref)

    def masked_key(self, config: ProviderConfig) -> str:
        try:
            return mask_key(self.credentials.get(config.credential_ref))
        except AIError:
            return ""

    def custom_headers(self, config: ProviderConfig) -> dict[str, str]:
        return self.credentials.get_headers(config.headers_ref) if config.has_custom_headers else {}

    # -- adapters ---------------------------------------------------------------------------------------
    def adapter(self, config: ProviderConfig, api_key: str | None = None,
                headers: dict[str, str] | None = None) -> BaseProvider:
        """Build an adapter. Without explicit secrets they are loaded from Credential Manager."""
        if api_key is None:
            api_key = self.credentials.get(config.credential_ref)
        if headers is None:
            headers = self.custom_headers(config)
        kwargs = {"resolver": self._resolver} if self._resolver else {}
        return self.registry.create(config, api_key, headers, **kwargs)

    def resolve(self, config_id: int | None = None) -> ProviderConfig:
        """The configuration to use: an explicit one, else the default. Raises if none is usable."""
        cfg = self.repo.get(config_id) if config_id else self.repo.default()
        if cfg is None:
            if config_id:
                raise AIError("That AI provider configuration no longer exists.", AIErrorKind.INVALID_CONFIG)
            raise AIError("No AI provider is configured. Add one in Settings → AI Providers.",
                          AIErrorKind.INVALID_CONFIG)
        if not cfg.is_enabled:
            raise AIError(f"The AI provider “{cfg.name}” is disabled. Enable it or choose another one.",
                          AIErrorKind.INVALID_CONFIG)
        if not self.registry.has(cfg.provider_type):
            raise AIError(f"The provider type “{cfg.provider_type}” is not available in this version.",
                          AIErrorKind.INVALID_CONFIG)
        return cfg

    # -- operations used by workers ---------------------------------------------------------------------
    def test(self, config: ProviderConfig, api_key=KEEP, headers=KEEP,
             cancel: CancelToken | None = None) -> ConnectionResult:
        """Real connection test (runs in a worker thread). Saved configs get their status updated."""
        log.info("AI connection test started for %r (%s)", config.name, config.provider_type)
        try:
            adapter = self.adapter(config, None if api_key is KEEP else (api_key or ""),
                                   None if headers is KEEP else (headers or {}))
            if api_key is not KEEP and not api_key:
                adapter.api_key = None
            result = adapter.test_connection(cancel)
        except AIError as e:
            from app.database.db import now_iso
            result = ConnectionResult(False, e.kind, e.label, e.user_message, None, model=config.model_id,
                                      config_name=config.name, provider_type=config.provider_type, tested_at=now_iso())
        if config.id is not None and self.repo.get(config.id):
            self.repo.record_test(config.id, result.status, result.message, result.latency_ms, result.ok)
        log.info("AI connection test for %r finished: %s (%s ms)", config.name, result.status, result.latency_ms)
        return result

    def discover_models(self, config: ProviderConfig, api_key=KEEP, headers=KEEP,
                        cancel: CancelToken | None = None) -> list[ModelInfo]:
        adapter = self.adapter(config, None if api_key is KEEP else (api_key or ""),
                               None if headers is KEEP else (headers or {}))
        if not adapter.spec.supports_model_discovery:
            raise AIError(f"{adapter.spec.display_name} does not support model discovery.", AIErrorKind.NOT_SUPPORTED)
        adapter.validate_config(require_model=False)
        models = adapter.list_models(cancel)
        if config.id is not None and self.repo.get(config.id):
            self.repo.save_models(config.id, models)
        log.info("Discovered %d models for %r", len(models), config.name)
        return models
