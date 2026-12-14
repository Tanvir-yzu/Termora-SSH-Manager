# Hybrid terminal architecture (Python + Rust)

Termora's terminal can run on two engines. The desktop application (UI, SSH manager, SFTP, settings)
stays Python + PySide6; only the terminal's process/PTY layer and screen emulator have a native
alternative. The engine is chosen **per terminal pane, when the pane is created**.

```
Termora (Python + PySide6)
│
├── Terminal page / panes (app/ui/components/terminal_pane.py)      ← unchanged UI, engine badge per pane
│     └── TerminalView (QPainter renderer, app/terminal/terminal_widget.py)
│            screen = TerminalScreen (pyte)  … Python panes
│            screen = RustScreen (alacritty) … Rust panes  (same pyte-shaped API, app/terminal/rust_screen.py)
│
├── TerminalSessionManager (app/terminal/session_manager.py)
│     └── EngineSession facade (app/terminal/engine/terminal_adapter.py)
│            ├── PtySession          Python engine: pywinpty (Windows) / ptyprocess (Linux)
│            ├── RustPtySession      Rust engine: termora_engine.PtySession
│            └── NativeSshSession    optional: termora_engine.SshSession (russh), SSH panes only
│
├── TerminalEngineManager (app/terminal/engine/engine_manager.py)  ← Python / Rust / Auto, fallback, health
│
└── termora_engine  (PyO3 extension, rust_engine/crates/python-bindings)
      ├── terminal-core   PTY (portable-pty: ConPTY / openpty), process, bounded I/O, VT emulator
      ├── terminal-ssh    optional native SSH client (feature "ssh")
      └── termora-shell   separate executable: the built-in Termora Shell
```

## Threads and the GUI thread

No engine call blocks the Qt GUI thread:

| Engine | Threads per session | GUI thread does |
|---|---|---|
| Python | reader + writer (Python) | `start`, queue writes, resize |
| Rust | 1 Python reader (blocked in `read()` with the GIL released) + 3 native (reader, writer, child waiter) | `start` (~12-15 ms spawn), queue writes, resize |
| Native SSH | 1 Python thread (connect, then read) + the shared 2-thread tokio runtime | nothing network-related |

Output reaches the pane through a queued Qt signal (`data_received`), exactly as before.

## Why the renderer was not rewritten

The widget already had selection, search, link detection, command suggestions, plugin terminal
sharing and colour schemes built on a small pyte-shaped screen API (`lines`, `columns`, `history`,
`line()`, `buffer[y][x]`, `cursor`, `mode`, `in_alt`, …). `RustScreen` implements that API on top of
the alacritty emulator, so all of those features work on Rust panes without a second renderer.
Colours are reported in pyte's names, so colour schemes apply unchanged.

## Engine choice rules (summary)

* The setting only affects **new** panes. Open panes keep their engine (restarting a pane keeps it too).
* Fallback from Rust to Python happens **only while starting** a session (the Rust spawn raised, so
  nothing ran). A session that dies later is reported as ended and is never re-run elsewhere.
* Every pane shows its engine in the header (`Rust`, `Python`, or `Python (fallback)` with the
  reason in the tooltip and a one-line notice in the terminal).

Details: [TERMINAL_ENGINE_SELECTOR.md](TERMINAL_ENGINE_SELECTOR.md).

## ConPTY start-up handshake (Windows)

portable-pty creates the pseudo console with `PSEUDOCONSOLE_INHERIT_CURSOR`. conhost then sends
`ESC[6n` (cursor position) and `ESC[c` (device attributes) to the terminal. Measured on Windows 11
build 26300:

* without a DA1 reply, a short command such as `cmd /c echo x` took ~3.2 s to exit instead of ~0.23 s;
* a reply to the cursor query is **not** consumed by conhost — it reaches the program as input, and
  `ESC[1;1R` is the F3 key (cmd repeated the last command, PowerShell lost the first typed character).

So the session answers DA1 (`ESC[?6c`, the same answer pyte gives) and strips the cursor query
without answering it; both are removed from the output so the screen layer cannot answer them again
(`terminal_io::ConptyHandshake`). Later queries from programs pass through normally. The Python
engine is unaffected: pywinpty ships its own console host, which does not send these queries.

## Files

| Area | Files |
|---|---|
| Engine layer (Python) | `app/terminal/engine/{engine_interface,engine_manager,python_backend,rust_backend,terminal_adapter,config,selftest,native_ssh}.py` |
| Screen adapter | `app/terminal/rust_screen.py` |
| Settings UI | `app/ui/components/terminal_engine_settings.py` (Settings → Terminal) |
| Rust workspace | `rust_engine/` (see [RUST_BACKEND.md](RUST_BACKEND.md)) |
| Tests | `tests/terminal_engine/`, `cargo test` in `rust_engine/` |
| Benchmarks | `scripts/bench_terminal_engines.py`, [PERFORMANCE_BENCHMARKS.md](PERFORMANCE_BENCHMARKS.md) |
| Building | `scripts/build_rust_engine.{ps1,sh}`, [BUILDING.md](BUILDING.md) |
