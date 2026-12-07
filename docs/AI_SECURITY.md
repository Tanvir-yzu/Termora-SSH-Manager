# AI security model

## API keys and secret headers

* Stored **only** in Windows Credential Manager (service `OpenSSHManager-AI`, entries `ai-provider:<uid>`
  and `ai-headers:<uid>`), via `keyring`. SQLite stores the reference, never the value
  (`tests/ai/test_configs.py::test_no_plaintext_secret_in_database` scans the database file).
* No plaintext fallback: if only an insecure keyring backend is available, saving fails with a clear message
  and the configuration is not created (`test_insecure_keyring_backend_is_refused`,
  `test_save_is_rolled_back_when_credential_store_fails`).
* Never passed on a command line, never placed in a URL (Gemini uses the `x-goog-api-key` header), never in
  backups (backups contain the database only).
* The UI shows only a masked hint (`••••••••abcd`); an empty key field on edit keeps the saved key.
* Lifecycle: save, read, rotate/update (new value replaces the old one), delete (with the configuration),
  existence check, missing-key handling (*Credential Unavailable* before any network request).

## Redaction

Every key or sensitive header value loaded from Credential Manager is registered with
`app/ai/redaction.py`. The log formatter redacts the *fully formatted* record, including tracebacks, using
those registered values plus patterns for common key formats (`sk-…`, `sk-ant-…`, `AIza…`, `Bearer …`,
`x-api-key: …`). `AIError` messages are redacted when created, so a provider echoing the key cannot leak it
into notifications. Logs record request IDs, provider, model, status, latency and error category only —
not prompts, answers, headers or request bodies. Usage statistics store metadata only.

## Network

* HTTPS with certificate and host-name verification (system trust store, TLS ≥ 1.2); there is no switch
  to disable it.
* Endpoint validation before every request: scheme, no credentials/fragments/queries in the base URL,
  resolved addresses checked (loopback allowed; private networks only with explicit per-configuration
  opt-in; link-local/metadata/multicast/unspecified always refused). This blocks SSRF to internal services
  and DNS names that resolve to internal addresses.
* Redirects are refused; response bodies are size-limited (8 MB, streams 32 MB); every request has a timeout.
* Custom headers are validated (RFC token names, no CR/LF/NUL, protected headers cannot be overridden).

Known limitation: addresses are checked when the request starts; Python's HTTP client resolves the name again
when connecting, so a DNS server that answers differently within milliseconds (DNS rebinding) is not fully
excluded. Using HTTPS (the default) still prevents talking to an unintended host with a valid certificate.

## AI-generated commands

* The AI can only **propose** commands. Nothing is executed because a model asked for it.
* **Run…** goes through `app/security/command_approval.py`, which lives outside the AI package: provider
  configuration and model output cannot influence it.
  * Setting **Never send AI-suggested commands to a terminal** disables it entirely.
  * Otherwise every command needs an explicit confirmation showing the exact text, the target terminal and
    the source. *Cancel* is the default button.
  * Risky commands (recursive deletes, disk formatting, `curl | sh`, firewall flushes, `DROP TABLE`,
    shutdown, `sudo`, service restarts, package changes…) are flagged; **dangerous** ones need an extra
    “I have reviewed this command” checkbox before *Run* is enabled.
* **Insert** types a single-line command into the prompt without pressing Enter. Multi-line commands go
  through the approval dialog, because pasting several lines would execute them in some shells.
* Approved commands are written to the activity log (redacted).
* Terminal output is sent to a provider only when you click **Attach terminal output** or **Ask AI** (can be
  disabled in Advanced) and is redacted first. Conversations are kept in memory only.
