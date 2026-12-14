# Rust terminal backend

## Workspace (`rust_engine/`)

| Crate | Purpose |
|---|---|
| `terminal-core` | `pty.rs` (portable-pty 0.9: ConPTY / openpty, clean environment, argv only), `process.rs` (exit status), `terminal_io.rs` (bounded output buffer, incremental UTF-8, ConPTY handshake), `session.rs` (one session), `emulator.rs` (alacritty_terminal 0.26) |
| `termora-shell` | the Termora Shell executable ([TERMORA_SHELL.md](TERMORA_SHELL.md)) |
| `terminal-ssh` | optional native SSH client ([SSH_BACKEND.md](SSH_BACKEND.md)) |
| `python-bindings` | PyO3 0.30 extension module `termora_engine` (abi3, CPython ≥ 3.10), built by maturin |

Stable Rust (developed with 1.100); `rust-version = 1.85`.

## Session design

* **reader thread** – blocking PTY reads (64 KiB) into a bounded buffer (4 MiB). When the consumer falls
  behind, the reader blocks and the OS pauses the child: memory stays flat for any amount of output
  (tested with a 64 KiB buffer and 20 000 lines, nothing lost).
* **writer thread** – `write()` only queues; a child that stops reading never blocks the caller.
* **waiter thread** – records the exit status, waits until output has gone quiet, then closes the
  pseudo console so the reader sees EOF (ConPTY keeps the pipe open otherwise).
* `close(timeout)` kills the child, releases all threads and returns within the timeout.
* `read()` coalesces queued chunks (one call per burst, not per write) and decodes UTF-8 incrementally
  (a code point split across reads is kept, invalid bytes become U+FFFD).
* Windows: works around portable-pty 0.9 reporting a successful `TerminateProcess` as an error, and
  answers ConPTY's start-up handshake (see HYBRID_ARCHITECTURE.md).
* The Python wrapper (`RustPtySession`) adds every child to Termora's kill-on-close Job Object, like
  the Python engine, so nothing outlives the app.

## Python API (`termora_engine`)

```python
s = termora_engine.PtySession(argv, env=dict, cwd=None, cols=80, rows=24, buffer_bytes=4 << 20)
s.read(timeout_ms=100)        # str; "" on timeout; None at end of output   (GIL released)
s.read_bytes(...)             # same, bytes
s.write("ls\r")               # str or bytes; raises SessionClosed after exit
s.resize(cols, rows); s.size; s.pid; s.is_alive(); s.exit_code; s.exit_signal
s.wait(timeout_ms); s.kill(); s.close(timeout_ms=3000)       # context manager too

e = termora_engine.Emulator(cols, rows, scrollback)
e.feed(data) -> [("reply", "..."), ("title", "..."), ("bell", "")]
e.line_text(i); e.line_cells(i); e.line_runs(i); e.screen_text(); e.cursor; e.alt_screen; ...

termora_engine.health_check(); termora_engine.version()
# errors: TerminalEngineError > SpawnError, SessionClosed (+ the SSH errors)
```

## Emulator coverage

alacritty_terminal handles CSI/OSC/DCS parsing, SGR 16/256/true colour, cursor movement, scroll
regions, clearing, scrollback, alternate screen, wide and combining characters, bracketed paste,
application cursor keys, mouse-reporting modes and device reports. Verified by unit tests in
`emulator.rs` and `tests/terminal_engine/test_rust_screen.py`.

Not yet done in the GUI for either engine: sending mouse events to programs that request mouse
reporting (the mode is tracked and exposed as `MOUSE_REPORTING` in `screen.mode`, but the view does
not encode mouse clicks yet).

## Tests

```
cd rust_engine
cargo test -p terminal-core     # 17 unit + 12 real-PTY tests
cargo test -p termora-shell     # 16 unit + 2 PTY tests (+1 ignored, see TERMORA_SHELL.md)
```
