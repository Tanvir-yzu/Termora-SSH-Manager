"""Provider registry: maps provider type ids to adapter classes.

Adding a provider = write an adapter (subclass BaseProvider with a ``spec``) and call ``register``.
Nothing in the AI service, chat, debugger or agent needs to change.
"""
from __future__ import annotations

from app.ai.errors import AIError, AIErrorKind
from app.ai.models import ProviderConfig
from app.ai.providers import BUILTIN_PROVIDERS, BaseProvider, ProviderSpec


class ProviderRegistry:
    def __init__(self, builtins: bool = True):
        self._types: dict[str, type[BaseProvider]] = {}
        if builtins:
            for cls in BUILTIN_PROVIDERS:
                self.register(cls)

    def register(self, cls: type[BaseProvider]) -> None:
        spec = getattr(cls, "spec", None)
        if not isinstance(spec, ProviderSpec) or not spec.type_id:
            raise ValueError(f"{cls.__name__} has no valid ProviderSpec")
        if spec.type_id in self._types and self._types[spec.type_id] is not cls:
            raise ValueError(f"provider type {spec.type_id!r} is already registered")
        self._types[spec.type_id] = cls

    def unregister(self, type_id: str) -> None:
        self._types.pop(type_id, None)

    def types(self) -> list[str]:
        return list(self._types)

    def specs(self) -> list[ProviderSpec]:
        return [c.spec for c in self._types.values()]

    def spec(self, type_id: str) -> ProviderSpec:
        return self.adapter_class(type_id).spec

    def has(self, type_id: str) -> bool:
        return type_id in self._types

    def adapter_class(self, type_id: str) -> type[BaseProvider]:
        try:
            return self._types[type_id]
        except KeyError:
            raise AIError(f"Unknown or unavailable provider type “{type_id}”.", AIErrorKind.INVALID_CONFIG) from None

    def create(self, config: ProviderConfig, api_key: str | None = None,
               custom_headers: dict[str, str] | None = None, **kwargs) -> BaseProvider:
        return self.adapter_class(config.provider_type)(config, api_key, custom_headers, **kwargs)
