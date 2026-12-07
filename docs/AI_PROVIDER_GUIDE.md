# AI provider guide

OpenSSH Manager can use an AI model to answer questions (**AI Chat**), explain errors (**AI Debugger**)
and plan fixes step by step (**AI Agent**). AI is optional: everything else in the app works without it.

## Supported providers

| Provider | What you need | Model discovery | Streaming | Usage reported |
|---|---|---|---|---|
| OpenAI | API key | ✔ | ✔ | ✔ tokens |
| Anthropic Claude | API key | ✔ | ✔ | ✔ tokens |
| Google Gemini | API key (Google AI Studio) | ✔ (chat-capable models only) | ✔ | ✔ tokens |
| DeepSeek | API key | ✔ | ✔ | ✔ tokens |
| OpenRouter | API key | ✔ (with published prices) | ✔ | ✔ tokens **and cost** |
| Ollama | A running Ollama server (no key by default) | ✔ installed models | ✔ | ✔ tokens |
| Custom (OpenAI-compatible) | Base URL, usually a key | if the server supports `/models` | if supported | if the server reports it |

You can save several configurations, including several accounts or endpoints for the same provider.

## Add a provider

1. Open **Settings → AI Providers → Providers** and click **Add provider**.
2. Choose the **Provider**. The form adapts: Ollama shows *Server URL* and an optional key; Custom shows
   *Custom headers*.
3. Paste the **API key**. It is masked; use the eye icon to check it. It goes straight to Windows
   Credential Manager and is never shown again in full (only `••••••••abcd`).
4. Leave **API base URL** empty to use the provider's official endpoint, or enter your own.
5. Enter a **Model ID**, or click **Discover models** and pick one. Manually typed IDs are kept as they are.
6. Click **Test connection**. This sends a real, minimal request (“Reply with OK”, at most 16 output tokens)
   and shows the status, latency and the start of the reply.
7. Click **Save**. The first configuration becomes the default automatically.

## Choose a model

* **Settings → AI Providers → Models**: choose a configuration, click **Discover / refresh models**, select a
  model (or type one) and click **Use as this configuration's model**. **Validate with a real request**
  checks that the model actually answers.
* Providers publish different models; the app never assumes a model exists. If a model is wrong you get
  **Invalid Model** (for Ollama with the exact `ollama pull …` command to run).

## Default provider, switching and fallback

* **Set as default** in the Providers tab. Only one configuration can be the default (enforced by the
  database). Switching takes effect immediately, no restart needed.
* The AI Assistant page has a provider selector to use a different configuration for the current conversation.
* **Disable** keeps a configuration but stops it from being used. **Delete** also removes its key from
  Credential Manager.
* **Fallback** (Settings → AI Providers → Advanced, off by default): if the default provider fails with a
  *temporary* problem (timeout, network error, rate limit, outage, exhausted quota), the request is repeated
  with the fallback configuration. You are always told when this happens, and the statistics record which
  provider answered. Authentication and invalid-model errors never trigger a fallback.

## AI inside the Terminal

Click **✦ AI** in the Terminal page header (or press **Ctrl+Shift+A**) to open the assistant next to your
sessions. It is bound to the pane you are working in:

* It knows the shell — SSH to a Linux server (bash syntax), PowerShell or CMD — and suggests commands for it.
* **Explain output** sends the last lines of that pane to the Debugger; **Fix last error** lets the Agent
  diagnose them and propose the next step. **Command** mode turns a plain-language request into a command.
* When a command fails, an **Explain error** button appears in that pane's header. Nothing is sent until you
  click it (turn the button off in Settings → AI Providers → Advanced).
* Suggested commands run only in the active pane and only after the approval dialog.

## Using the AI

* **AI Assistant → Chat**: ask anything; answers stream in. **Stop** cancels immediately.
* **AI Assistant → Debugger**: paste an error, traceback or log. Python, Django, Node.js, Rust, systemd,
  Nginx and database errors are recognised. In a terminal, right-click → **Ask AI to explain selection /
  recent output** sends the selection (or the last screenful) to the Debugger.
* **AI Assistant → Agent**: describe a goal. The agent proposes a plan and at most a few commands per step.
  After running a command, click **Attach terminal output** and send it so the agent can verify the result.
* **Suggested commands** appear under each answer with three buttons:
  *Copy*, *Insert* (typed into the active terminal pane, **not** run) and *Run…* (opens an approval dialog).
  Nothing ever runs automatically — see [AI_SECURITY.md](AI_SECURITY.md).

## Usage & statistics

**Settings → AI Providers → Usage** lists requests, errors, tokens, latency and fallbacks per configuration
and model. Token counts are what the provider reported (“unavailable” if it reported none). *Provider-reported
cost* comes from the provider (OpenRouter). *Estimated cost* (marked with ≈) is computed from prices you
entered in the configuration, or prices the provider publishes; it can differ from your bill. Only metadata
is stored — never prompts or answers.

## Troubleshooting

| Status | Meaning and fix |
|---|---|
| Authentication Failed | Wrong or revoked key. Edit the configuration and paste a new key. |
| Permission Denied | The key cannot use that model or endpoint (project/organisation permissions). |
| Invalid Model | The model ID does not exist for this account/server. Use **Discover models**. |
| Invalid Endpoint | Wrong base URL, a redirect was refused, TLS certificate problem, or a forbidden address. |
| Timeout | No answer within the configured timeout. Increase it (local models can be slow to load). |
| Network Error | No connection: check the URL, internet access, proxy, or whether the local server runs. |
| Rate Limited | Too many requests. The app retries automatically (Advanced → retries). |
| Quota Exceeded | Credits/billing exhausted at the provider. |
| Provider Unavailable | The provider returned a 5xx/overloaded error. Retried automatically. |
| Credential Unavailable | Windows Credential Manager could not be used; the key was not stored. |

Logs (`%LOCALAPPDATA%\OpenSSHManager\logs`) contain request IDs, status, latency and error categories —
never keys, headers, prompts or answers.

See also: [AI_API_CONFIGURATION.md](AI_API_CONFIGURATION.md) (per-provider settings, Ollama, custom endpoints)
and [AI_PROVIDER_ARCHITECTURE.md](AI_PROVIDER_ARCHITECTURE.md) (adding a provider).
