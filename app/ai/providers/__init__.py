"""Provider adapters. Each module implements one API; register new ones in app/ai/registry.py."""
from app.ai.providers.anthropic import AnthropicProvider
from app.ai.providers.base import BaseProvider, ProviderSpec
from app.ai.providers.gemini import GeminiProvider
from app.ai.providers.ollama import OllamaProvider
from app.ai.providers.openai_compat import (
                                            CustomOpenAIProvider,
                                            DeepSeekProvider,
                                            OpenAICompatibleProvider,
                                            OpenAIProvider,
                                            OpenRouterProvider,
)

BUILTIN_PROVIDERS: tuple[type[BaseProvider], ...] = (
    OpenAIProvider, AnthropicProvider, GeminiProvider, DeepSeekProvider, OpenRouterProvider, OllamaProvider,
    CustomOpenAIProvider,
)

__all__ = ["BUILTIN_PROVIDERS", "AnthropicProvider", "BaseProvider", "CustomOpenAIProvider", "DeepSeekProvider",
           "GeminiProvider", "OllamaProvider", "OpenAICompatibleProvider", "OpenAIProvider", "OpenRouterProvider",
           "ProviderSpec"]
