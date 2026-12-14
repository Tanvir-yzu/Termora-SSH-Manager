# Python terminal backend

The original engine, kept unchanged as the always-available fallback.

* PTY: `app/terminal/ptyproc.py` → `winpty.PtyProcess` (pywinpty, ConPTY with its bundled
  OpenConsole.exe) on Windows, `ptyprocess.PtyProcessUnicode` on Linux.
* Session: `app/terminal/pty_session.py` `PtySession` – reader thread + writer thread, output delivered
  with a queued Qt signal, every child added to the kill-on-close Job Object (`app/terminal/jobs.py`).
* Emulator: `app/terminal/screen.py` `TerminalScreen` (pyte + scrollback, alternate screen, title, replies).
* Backend wrapper: `app/terminal/engine/python_backend.py` `PythonBackend` (availability = the PTY
  module imports; version = installed pywinpty / ptyprocess; deep health check = one real session).

The only change to `PtySession` is its base class (`BackendSession`, which declares the same two
signals) and `engine_name = "python"`.

## Interface (shared with the Rust backend)

`TerminalBackend`: `initialize()`, `is_available()`, `get_version()`, `health_check(deep)`,
`create_session(parent, job)`, `shutdown()`.

`BackendSession` (one per pane): `start(args, env, cols, rows, cwd)`, `write(text)`, `resize(cols, rows)`,
`close(wait)`, `running`, `pid`, and the signals `data_received(str)` / `exited(code)`. Output is pushed
by signal instead of a blocking `read()` on the GUI thread (see HYBRID_ARCHITECTURE.md).

## Known behaviour

* pywinpty's read loop polls; the benchmark shows its CPU use growing with the number of busy
  sessions (see PERFORMANCE_BENCHMARKS.md). This is unchanged from earlier releases.
