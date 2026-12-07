# AI provider architecture

```
AI Chat / AI Debugger / AI Agent          app/ui/pages/ai_page.py  (+ terminal “Ask AI”)
        │  submit(messages, task, config_id?)       — the only API the features use
AIService                                  app/ai/service.py
        │  resolve config · retries · streaming · cancellation · fallback · usage log
ProviderManager                            app/ai/manager.py
        │  config + Credential Manager secrets → adapter; save/delete/test/discover
ProviderRegistry                           app/ai/registry.py
        │  provider type id → adapter class
Provider adapters                          app/ai/providers/
        │  openai_compat.py (OpenAI, DeepSeek, OpenRouter, Custom) · anthropic.py · gemini.py · ollama.py
SecureHttpClient                           app/ai/http.py  (+ endpoint.py validation)
        │
External API or local server
```

Supporting modules: `models.py` (normalized `ProviderConfig`, `AIRequest`, `AIResponse`, `StreamEvent`,
`Usage`, `ModelInfo`, `ConnectionResult`), `errors.py` (normalized `AIError` kinds, retry/fallback sets,
UI labels), `credentials.py` (Credential Manager), `redaction.py`, `repository.py` (SQLite),
`prompts.py` (system prompts, error-type detection, command extraction),
`app/security/command_approval.py` (independent execution policy).

## Where this fits in the existing app

* `AppContext._build_ai()` creates the repository, credential manager, provider manager and service once.
* Data lives in the existing SQLite database (migration **v5**: `ai_provider_configs`, `ai_model_cache`,
  `ai_request_log`; reversible with `Database.downgrade(4)`). A partial unique index guarantees a single
  default and a single fallback.
* Network work runs on the existing `run_task` thread pool; streamed deltas reach the GUI thread through its
  progress signal. Cancelling a handle closes the socket and suppresses late callbacks.
* UI: **Settings → AI Providers** (`app/ui/components/ai_providers.py`, `app/ui/dialogs/ai_provider_dialog.py`)
  and the **AI Assistant** page.

## Provider interface (`BaseProvider`)

| Method | Purpose |
|---|---|
| `validate_config()` | name, base URL, key presence, model, timeout |
| `test_connection()` | real minimal generation; returns a `ConnectionResult` (status, label, latency, summary) |
| `list_models()` | provider-specific discovery; raises `NOT_SUPPORTED` where unavailable |
| `generate(request, cancel)` | one request → `AIResponse` |
| `stream(request, cancel)` | yields `StreamEvent` deltas, then a final `done` event with usage |
| `cancel_request()` | cancels the adapter's current request |
| `map_error(status, body, text, headers)` | provider error → normalized `AIError` kind |

Adapters never leak provider-specific structures: the service and the features only see the normalized models.

## Request lifecycle (AIService.execute)

1. Resolve the configuration (explicit or default; disabled/unknown types are refused).
2. Build the adapter (keys loaded from Credential Manager on the worker thread).
3. Stream or generate. Each delta is checked against the cancel token before delivery.
4. On `AIError`: cancelled → stop; part of the answer already shown → stop (no duplicate text);
   retryable kind (timeout, network, rate limit, unavailable) → back off (`Retry-After` honoured,
   otherwise 1.5 s · 2ⁿ, capped at 30 s) and retry up to *Advanced → retries*; anything else → fail.
5. If the primary failed with a fallback-eligible kind and fallback is enabled → announce and use the fallback.
6. Record one metadata row per attempted configuration (tokens, cost, latency, attempts, fallback).

## Adding a provider

1. Create `app/ai/providers/myprovider.py`:

```python
from app.ai.providers.base import BaseProvider, ProviderSpec

class MyProvider(BaseProvider):
    spec = ProviderSpec("myprovider", "My Provider", "https://api.example.com/v1",
                        model_placeholder="e.g. my-model", help="Create a key at …")

    def auth_headers(self):
        return {"Authorization": f"Bearer {self.api_key}"}

    def generate(self, request, cancel=None):
        data = self.http().request_json("POST", "/generate", {...}, cancel=self._token(cancel))
        return AIResponse(text=..., model=..., provider_type=self.spec.type_id, usage=Usage(...))

    # optional: stream(), list_models(), map_error()
```

   If the API is OpenAI-compatible, subclass `OpenAICompatibleProvider` and only set `spec`.
2. Add the class to `BUILTIN_PROVIDERS` in `app/ai/providers/__init__.py` (or call `registry.register`).
3. Add its wire format to `tests/ai/fake_ai_server.py` and a case to `tests/ai/test_adapters.py`.

No change is needed in the service, the settings UI (it is driven by `ProviderSpec`) or the AI features.

## Tests

`tests/ai/` — 78 tests. A local fake server implements each provider's real wire format (including auth
headers and error bodies), so adapters run over real HTTP without accounts. Covered: registration and
extension, validation, credential lifecycle and insecure-backend refusal, all seven adapters
(generate/stream/models/test), invalid key/model/endpoint, timeout, network failure, rate limiting, retries,
fallback, switching, default uniqueness, concurrency, cancellation (mid-stream and while waiting), streaming,
redaction (including tracebacks), migrations, GUI responsiveness during tests, the approval gate, and
startup without any AI configuration.
