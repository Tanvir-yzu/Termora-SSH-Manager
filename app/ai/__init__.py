"""AI provider management: provider-independent adapters, secure credentials and a unified service.

Layering (see docs/AI_PROVIDER_ARCHITECTURE.md)::

    AI Chat / AI Debugger / AI Agent        app/ui/pages/ai_page.py
        |
    AIService (requests, retries, streaming, cancellation, fallback, usage)   service.py
        |
    ProviderManager (configs + credentials -> adapters)                       manager.py
        |
    ProviderRegistry (provider types)                                          registry.py
        |
    Provider adapters (OpenAI, Anthropic, Gemini, DeepSeek, OpenRouter, Ollama, custom)  providers/
        |
    SecureHttpClient (endpoint validation, TLS, no redirects, size limits)    http.py
"""
