# Terminal engine selector

**Settings → Terminal** chooses which engine runs new terminal panes.

| Option | What it does |
|---|---|
| **Python Engine** | The existing engine: pywinpty (Windows ConPTY) / ptyprocess (Linux) and the pyte emulator. Always available. |
| **Rust Engine** | The native engine (`termora_engine`): Rust PTY/process/I-O management and the alacritty_terminal emulator. |
| **Auto Mode** (default) | Rust when it is enabled, installed, version-compatible and healthy; otherwise Python. |

Each card shows availability, version, the PTY / emulator in use and the result of a health check
(a short real terminal session per engine, run in the background when the tab opens or on
**Run health check**). The Auto card shows which engine it currently picks and why.

Options:

* **Default shell** – the shell for new local terminals (same setting the rest of the app uses).
  Only installed shells are listed: CMD, PowerShell, PowerShell 7, Bash (Git Bash on Windows),
  Zsh, Fish, Nushell, Termora Shell.
* **Enable Python fallback if Rust fails** – if the Rust engine cannot *start* a session, the pane
  starts on the Python engine instead and says so.
* **Enable the Rust engine** – master switch; off means Auto always uses Python.
* **Use the native Rust SSH client (experimental)** – see [SSH_BACKEND.md](SSH_BACKEND.md). Off by default.

Changes are pending until **Apply** ("Unsaved changes" is shown). **Reset to defaults** puts
Auto / fallback on / Rust on / native SSH off in the form; click Apply to save it.

## Rules

1. Applying saves the choice; it is used for panes opened **afterwards**.
2. Open panes are never migrated, restarted or re-run. Restarting a pane (Enter after exit) keeps its engine.
3. Every pane header shows its engine. `Python (fallback)` (amber) means Rust was requested but
   could not be used; the tooltip and a line in the terminal give the reason.
4. Rust selected + Rust unavailable:
   * fallback on → Python, with the notice;
   * fallback off → the pane does not start and explains how to fix it (Settings shows the same warning
     before you apply).
5. When a Rust spawn fails, Auto mode avoids Rust for the rest of the run until a health check passes.
6. Nothing is ever claimed to have recovered: a session that ends is reported as ended.

## Stored settings

Flat keys in the existing `settings` table (no schema change, no migration needed — missing keys
mean defaults; invalid values are reset to the default and logged once):

| Key | Type | Default |
|---|---|---|
| `terminal_engine` | `"auto"` \| `"python"` \| `"rust"` | `"auto"` |
| `terminal_engine_fallback` | bool | `true` |
| `terminal_rust_enabled` | bool | `true` |
| `terminal_native_ssh` | bool | `false` |
| `terminal_default_profile` | shell kind | `"powershell"` (existing key) |

`TerminalEngineConfig.as_dict()` gives the nested view
`{"terminal": {"engine", "default_shell", "fallback_enabled", "fallback_engine": "python", "rust_engine_enabled", "native_ssh"}}`.
No secrets are stored in these settings.

`TERMORA_DISABLE_RUST_ENGINE=1` in the environment makes the Rust engine report itself unavailable
(support / troubleshooting switch).
