# AI API configuration reference

All fields are in **Settings → AI Providers → Add/Edit provider**. Leave *API base URL* empty to use the
default shown below.

| Provider | Default base URL | Auth sent as | Notes |
|---|---|---|---|
| OpenAI | `https://api.openai.com/v1` | `Authorization: Bearer <key>` | Uses `max_completion_tokens` (required by current reasoning models). |
| Anthropic Claude | `https://api.anthropic.com` | `x-api-key: <key>`, `anthropic-version: 2023-06-01` | Messages API (`/v1/messages`); system prompt sent as top-level `system`. A base URL ending in `/v1` also works. |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta` | `x-goog-api-key: <key>` | The key is sent in a header, never in the URL. `models/` prefixes are accepted. |
| DeepSeek | `https://api.deepseek.com` | `Authorization: Bearer <key>` | OpenAI-compatible chat completions. |
| OpenRouter | `https://openrouter.ai/api/v1` | `Authorization: Bearer <key>` | Model IDs look like `vendor/model`. Usage accounting is requested so the real cost is reported. Sends `X-Title: OpenSSH Manager`. |
| Ollama | `http://localhost:11434` | none (optional `Bearer` key) | Native API: `/api/chat`, `/api/tags`. |
| Custom | — (required) | `Authorization: Bearer <key>` if a key is set, plus custom headers | Any server implementing `POST <base>/chat/completions`. |

Other fields:

* **Timeout** (1–600 s): applies to connecting and to each read; a stream that stalls longer is aborted.
* **Max output tokens**: upper limit for answers (the connection test always uses 16).
* **Temperature**: *Provider default* sends nothing (some models reject non-default values).
* **Prices per 1M tokens**: optional, only for cost *estimates*.
* **Allow private network address**: required for LAN servers (10.x, 172.16–31.x, 192.168.x). Leave off
  unless you trust that server; the API key is sent to it.

## Ollama

1. Install Ollama and start it (it listens on `http://localhost:11434`).
2. Download a model: `ollama pull llama3.2` (any model you like).
3. Add a provider of type **Ollama**, leave the key empty, click **Discover models**, pick the model, test.
4. A model that is not installed is reported as *Invalid Model* together with the `ollama pull` command.
5. Ollama on another machine: use `https://` (for example behind a reverse proxy with authentication and
   put the proxy's token in *API key*). A plain `http://` LAN address needs *Allow private network address*.
   Model loading can take a while on first use — raise the timeout if tests time out.

## Custom OpenAI-compatible endpoints

Examples: LiteLLM, vLLM, LM Studio, text-generation-webui, company gateways.

* *API base URL* must be the part before `/chat/completions`, e.g. `https://llm.example.com/v1`.
* *Custom headers* (one `Name: value` per line) are stored in Windows Credential Manager because they often
  carry tokens. Headers such as `Host`, `Content-Length`, `Connection`, `Cookie` cannot be overridden and
  values cannot contain line breaks.
* **Compatibility depends on the server.** The app sends a standard chat-completions request
  (`model`, `messages`, `max_tokens`, `stream`, optional `temperature`). It does **not** assume the server
  supports model listing, `stream_options`, usage reporting, tools or any other OpenAI feature. If streaming
  works but usage is not reported, statistics show “unavailable”.

## Endpoint rules (summary)

* Remote endpoints must use **HTTPS** with a valid certificate; verification cannot be turned off.
* `http://` is accepted for `localhost`/`127.0.0.1`/`::1`, and for private LAN addresses only with the
  explicit opt-in above.
* Link-local and cloud-metadata addresses (`169.254.0.0/16`, e.g. `169.254.169.254`) are always refused.
* Redirects are refused (the key could otherwise be forwarded to another host).
* System proxy settings are used for remote endpoints, never for localhost.
