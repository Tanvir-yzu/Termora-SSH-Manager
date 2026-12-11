# Architecture & developer guide

## Layers

```
main.py ── config.py (paths, portable mode, constants)
   │
   ▼
app/ui/            PySide6 widgets only. Never runs ssh directly.
   ├─ main_window.py        sidebar, page stack, status bar, theme, shutdown
   ├─ pages/                one module per navigation page
   ├─ dialogs/              server editor, host-key confirm, key generate, chmod, text input
   ├─ components/           design-system widgets, SVG icon set, toasts
   ├─ themes/theme.py       palette tokens -> QSS (dark/light)
   └─ flows.py              ensure_host_trusted(): async known_hosts check -> keyscan -> confirm
app/workers/       Qt-side concurrency
   ├─ tasks.py              run_task(): QThreadPool + GUI-thread callbacks, cancellation, progress
   └─ managers.py           StatusMonitor (banner probes), MonitorManager (scheduled metrics)
app/terminal/      pty_session.py (ConPTY via pywinpty) · screen.py (pyte + scrollback/alt-screen) ·
                   terminal_widget.py (QPainter renderer, VT key mapping, selection, paste)
app/services/      Pure Python, no Qt. Unit-testable.
   ├─ ssh_command.py        SSHCommandBuilder: the only place that decides ssh/sftp options
   ├─ ssh_service.py        exec + connection test + error classification
   ├─ host_keys.py          ssh-keygen -F/-R, ssh-keyscan, fingerprints, trust
   ├─ sftp_service.py       sftp -b batches, ls parsing, PTY transfers with progress/cancel
   ├─ key_service.py        ssh-keygen / ssh-add, ACL hardening, PTY passphrase prompts
   └─ monitoring_service.py fixed read-only probe, /proc parsers, TCP+banner probe
app/repositories/  SQL per table (servers, ssh_keys, connection_history, monitoring_snapshots,
                   settings, activity_logs)
app/database/      Database: shared connection + RLock, WAL, FK, migrations, backup/restore
app/security/      validation.py · credentials.py (keyring) · askpass.py (SSH_ASKPASS helper)
app/core/          context.py (DI container) · eventbus.py · process.py · openssh.py · errors.py ·
                   logging_setup.py (redaction)
app/plugins/       plugin system: manifest validation, registry/permissions/logs (SQLite v10), isolated
                   plugin processes (termora-plugin-host), authenticated JSON-RPC, Core API, hooks —
                   see docs/PLUGINS.md
app/android/       Remote Devices (ADB / scrcpy) — see docs/remote_devices/ARCHITECTURE.md
```

`AppContext` builds the repositories and services. Pages receive the `MainWindow` ("shell") and talk to
each other through `EventBus` signals such as `open_terminal(server_id)`, `servers_changed` and `toast`.

**Plugins** never run inside the Termora process. `MainWindow` owns a `PluginManager`; each enabled plugin is
a separate `termora-plugin-host` process that authenticates with a per-launch token over loopback JSON-RPC.
The Termora side checks every call against the granted permissions, gives plugins allow-listed data only
(never credentials), runs commands only through `SSHService` after user approval, and renders plugin UI from
validated declarative JSON. Hook events come from the `EventBus` signals `server_connected`,
`server_disconnected`, `terminal_opened`, `command_run` and `server_selected`. Details and the honest limits of
the isolation are in [PLUGINS.md](PLUGINS.md).

## Key design decisions

**Native OpenSSH only.** Every network operation runs a Windows OpenSSH binary. Connections are always
started through `SSHCommandBuilder`. Security options are emitted *before* user custom options; ssh uses
the first value it sees, so custom options cannot override them.

**Non-interactive authentication.** Background work (tests, SFTP, monitoring) runs with
`BatchMode=yes`. For password servers it uses `BatchMode=no` plus `SSH_ASKPASS_REQUIRE=force`, pointing at
`termora-askpass.exe` (frozen build) or a generated `.cmd` wrapper (source run). The helper reads the
Windows Credential Manager entry named by `OSM_ASKPASS_KEY` and answers only prompts that contain
"password". `PreferredAuthentications=password` ensures only the client-generated
`user@host's password:` prompt can reach it, never server-controlled keyboard-interactive text.

**Host keys.** `StrictHostKeyChecking=yes` is the default (`accept-new` is an opt-in setting).
`flows.ensure_host_trusted` runs before each terminal, SFTP connection or test. It runs `ssh-keygen -F`;
if the key is unknown it runs `ssh-keyscan`, shows the fingerprints and appends to known_hosts only
after the user confirms. Changed keys make ssh fail, and the error is classified as `HOST_KEY_CHANGED`.

**Terminal.** `ssh.exe -tt` runs inside a ConPTY (`winpty.PtyProcess`). A reader thread emits
`data_received`. On the GUI thread, data goes into a `pyte.Stream` driving `TerminalScreen`, which adds:
- scrollback capture
- alternate screen (1049/1047/47)
- `CSI 3J`
- DA/DSR replies sent back to the PTY (ConPTY needs these)
- a resize that keeps the cursor row visible

`TerminalView` paints runs of cells with the same attributes, using a ~60 fps coalescing timer.

**SFTP.** Each operation writes a private batch file (`mkstemp` in `runtime/`, deleted afterwards) and runs
`sftp -b`. Paths are always quoted; sftp's parser matches quoted strings literally, so `*?[]` never glob.
Backslashes are rejected because Windows sftp.exe rewrites them. Transfers run under a ConPTY with the
`progress` command so the progress meter can be parsed, and cancelling terminates the process.
Directory listings use `ls -la` (server longnames) because Windows sftp.exe masks permissions with `-n`.

**Threading rule.** `run_task` creates its `_Signals` QObject with the application as parent. Python
refcounting can therefore never delete it from a worker thread; it is removed with `deleteLater()` on the
GUI thread after the callbacks run. Deleting it from a worker thread caused access violations and lost
callbacks, and `tests/test_workers.py::test_many_tasks_no_crash` guards against that regression.

## Unified terminal

```
TerminalPage (tabs) ── PaneArea (QSplitter tree) ── TerminalSession pane
                                                        │  TerminalWidget/TerminalView (pyte VT renderer, input tracker)
TerminalSessionManager (registry, shutdown_all)  ───────┤
PtySession (ConPTY via pywinpty; reader + writer threads)
Job Object (KILL_ON_JOB_CLOSE | SILENT_BREAKAWAY_OK)  ⇒  cmd.exe | powershell.exe | pwsh.exe | ssh.exe
   └ sweeper thread: console descendants → job;  GUI-subsystem descendants (and their trees) → left free
```

* **Process lifetime** (`app/terminal/jobs.py`): every shell is assigned to a kill-on-close job, so a crash
  cannot orphan it. The job allows silent breakaway; a sweeper (every 0.5 s, Toolhelp32 snapshot) walks each
  shell's tree and assigns console programs to the job, while programs whose PE header says *Windows GUI*
  stay outside it and survive Termora. Parent/child links are checked with creation times (pid reuse).
  A console program missed between sweeps still loses its pseudo console when Termora goes away.
* **Profiles** (`app/terminal/profiles.py`): `cmd`, `powershell`, `pwsh` (only when installed) and `ssh`.
  Local shells start in the user's home folder with a clean copy of the environment. The app's own
  `SSH_ASKPASS*` / `OSM_*` / PyInstaller variables are removed, so a local shell cannot reach saved server
  passwords. SSH panes are built by `SSHCommandBuilder` exactly as before.
* **Independence:** each pane has its own process, pseudo console, pyte screen, input tracker and history
  scope (`server id` or `local:<shell>`). A split duplicates the pane's profile as a new session; it never
  shares the process.
* **No GUI blocking:** reads happen on a reader thread and are delivered with queued signals. Writes are queued
  to a writer thread, so a child that stops reading cannot freeze the window. Resizes call `setwinsize`, which is
  non-blocking.
* **Cleanup:** closing a pane or tab terminates its process and joins both threads. `TerminalPage.shutdown`
  closes everything on quit. If the app crashes, Windows closes the job handle and kills every terminal
  process (verified by `test_terminal_processes_die_when_the_app_crashes`; without the job the shell
  survives). Only terminal processes join the job; editors or Explorer opened from the app keep running.
* **Exit codes** are shown as hex NTSTATUS when large (`0xC000013A`). Enter in a finished pane restarts it.

## Database

SQLite in WAL mode with foreign keys on. Migrations are tracked with `PRAGMA user_version` (see `MIGRATIONS`
in `db.py`). To add a schema change, append `(N, "SQL…")`. `backup()` uses the SQLite online backup API.
`restore()` validates integrity and schema, saves a `pre_restore_*.db` copy, and then copies the backup in.

| Table | Purpose |
|---|---|
| servers | profiles; `auth_method in (key, agent, password)`; `key_id → ssh_keys ON DELETE SET NULL` |
| ssh_keys | key **paths** + fingerprint metadata (never key material) |
| connection_history | terminal/sftp/test sessions; `server_id → servers ON DELETE SET NULL` |
| monitoring_snapshots | metrics; `server_id → servers ON DELETE CASCADE`; pruned by retention |
| settings | JSON key/value |
| activity_logs | audit trail |

## Testing

| Suite | Scope |
|---|---|
| `tests/test_database.py` | schema, CRUD, constraints, cascade, transactions, backup/restore |
| `tests/test_security.py` | validation, option blocking, redaction, keyring, askpass prompt filtering |
| `tests/test_ssh_command.py` | command generation per auth method, option precedence, error classification, OpenSSH detection |
| `tests/test_parsers.py` | /proc + df + netdev parsing, `ls` parsing, quoting, transfer batches, progress |
| `tests/test_terminal.py` | scrollback, alt screen, resize, DA/DSR, modes, key mapping, selection/paste |
| `tests/test_workers.py` | result/error/progress delivery, cancellation, receiver lifetime, crash regression |
| `tests/test_ui.py` | server dialog validation, main window construction, theme switching |
| `tests/integration/*` | **real** ssh/sftp/ssh-keygen/ssh-keyscan/ssh-add against `fake_sshd.py`: unknown/changed host key, askpass password, wrong password, key auth, timeout, refused, cancel, SFTP CRUD + transfers + cancel, monitoring, banner probe, key generation incl. passphrase |
| `scripts/dev_e2e.py` | drives the real GUI end to end (terminal typing, SFTP listing + upload queue, monitoring, theme) |

Integration tests use an isolated known_hosts file and a dedicated Credential Manager service name
(`OpenSSHManager-IntegrationTest`), and they clean up after themselves.

To test against a real server, add it in the app and use Test / Terminal / SFTP / Monitoring.
`scripts/dev_e2e.py` shows how to script the GUI.

## Adding a feature: checklist
1. Service code in `app/services` (no Qt) plus unit tests that mock the process.
2. If it starts OpenSSH, extend `SSHCommandBuilder` and do not build command lines anywhere else.
3. UI in a page or dialog. Run long work through `run_task(..., context=self)`.
4. Log user-visible actions with `ctx.log_activity(...)`.
5. Run `ruff check app tests` and `pytest tests`.
