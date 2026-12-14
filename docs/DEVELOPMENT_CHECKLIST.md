# Development progress checklist

Status as of 2026-12-07 (v1.0.0). Verified on Windows 11 Pro (26300), Python 3.12.7 and
OpenSSH_for_Windows_9.5p2.

## Phases

| # | Phase | Status | Verification |
|---|---|---|---|
| 1 | Foundation & GUI shell | ✅ | App launches; all 9 pages render in dark and light (screenshot runs) |
| 2 | SQLite + Server Manager | ✅ | `test_database.py`, `test_ui.py`; CRUD, groups, favourites, search, duplicate |
| 3 | SSH connection service | ✅ | `test_ssh_command.py` + integration: key, password (askpass), host-key unknown/changed, auth failure, timeout, refused, cancel |
| 4 | Interactive terminal (ConPTY + pyte) | ✅ | `test_terminal.py`; E2E: banner rendered, typed input round-trips, disconnect cleanup |
| 5 | SFTP file manager | ✅ | Integration: list/mkdir/rename/rm -r/chmod, upload/download files and folders, progress, cancel, glob-safe names; E2E upload through the GUI queue |
| 6 | SSH key manager | ✅ | Integration: Ed25519, RSA-4096 + passphrase (PTY), import, export, discover, derive pub, agent status |
| 7 | Remote monitoring | ✅ | Parser unit tests; integration collect; E2E scheduled collection + persistence + charts |
| 8 | History & settings | ✅ | History/activity tables, CSV export, retention, backup/restore tests |
| 9 | Security hardening | ✅ | See README "Security model"; validation/redaction/askpass tests; banner-based online detection |
| 10 | Testing & bug fixing | ✅ | 239 automated tests + GUI E2E (13 checks) passing; live check against a real Ubuntu 24.04 / OpenSSH 9.6p1 server (2026-12-07) |
| 11 | Windows packaging | ✅ | `dist\Termora\Termora.exe` + `termora-askpass.exe`; packaged smoke test and frozen-askpass password login against real ssh.exe |
| 12 | Documentation | ✅ | README, INSTALL, TROUBLESHOOTING, ARCHITECTURE, this checklist |

## Bugs found and fixed during verification
- Task runner destroyed GUI-thread QObjects from worker threads. This caused intermittent access violations and lost callbacks. Fixed and covered by a regression test.
- Windows `sftp.exe` turns `\` into `/` and masks permissions in `ls -n` mode. Changed the quoting strategy and switched to server longnames.
- `put -r` copies into an existing target folder. Directory transfers now target the parent folder.
- `LogLevel=ERROR` hid the "connection refused" reason. The option was removed.
- Hosts behind proxy/TUN adapters that accept every TCP connection were reported online. Online now requires an SSH banner.
- The dynamic property `iconSize` collided with a built-in Qt property, and `&` in labels became a mnemonic.
- Packaged build only: terminals died instantly with exit `3221225786` (0xC000013A). PyInstaller bundled pywinpty's `conpty.dll` but not its console host `OpenConsole.exe` or `winpty-agent.exe`. The spec now bundles both, and `build.ps1` checks they are present and runs `Termora.exe --self-test-pty` (a real ConPTY session inside the frozen app). Older packaged builds also could not read Windows Credential Manager ("No recommended backend"). `build.ps1` now runs `--self-test-keyring`, which writes, reads and deletes a throwaway entry.
- Live server: the status probe waited passively for the banner, but transparent proxies/TUN adapters (such as Karing) connect upstream only after the client sends data. The probe now sends its identification first (RFC 4253 §4.2).
- Live server: Windows `ssh-keyscan` 9.5 fails against current servers (`unsupported KEX method sntrup761…`). Host keys are now fetched through `ssh.exe`'s own handshake into a temporary known_hosts, with no credentials offered.
- Live server: Windows `sftp.exe` masks group/other permission bits (`rwx******`) for real OpenSSH servers. Chmod now reads the exact mode with a constant `stat` command and passes the path on stdin; a warning appears if `stat` is unavailable.

## Added after 1.0.0
- **Port forwarding** (`app/services/tunnel_service.py`, `TunnelsPage`, DB migration v6 `tunnels` with downgrade): `ssh -N -T -L bind:port:host:port -o ExitOnForwardFailure=yes` built by `SSHCommandBuilder.ssh_tunnel` (same auth/host-key options as everything else), run without a shell, in the terminal job. Ready = local port bound (no probe connection). Busy ports, login failures and "open failed" (service down on the server) are reported in plain words. Tests: `tests/test_tunnels.py`.
- **LAN Share** (`app/services/lan_share.py`, `SharePage`, `app/core/qr.py`): stdlib ThreadingHTTPServer on 0.0.0.0:8765 (falls back to a free port). 96-bit secret path token (constant-time compare, revocable with *New link*), files addressed by opaque ids only, HTTP Range for video seeking, `CSP: sandbox` + `nosniff` on served files, streamed uploads with size limit, sanitised unique names, `.part` + rename. Wi-Fi/Ethernet addresses are preferred over VPN/TUN adapters for the QR link. QR encoder written in-house (no new dependency): verified with ISO RS vectors and an independent reader, including decoding the on-screen pixmap. Tests: `tests/test_lan_share.py`, `tests/test_qr.py`.
- **Share over the internet** (`app/services/public_tunnel.py`): runs `ngrok http 127.0.0.1:<port> --inspect=false --log stdout --log-format json` or `cloudflared tunnel --url`, parses the https URL / ERR_NGROK_* codes, runs in the terminal job, auto-stop timer. Requests relayed by the agent (loopback + X-Forwarded-For) are “internet visitors”: uploads refused unless explicitly allowed. Verified end-to-end through real ngrok (page, file, 404 without token, 403 upload). Tests: `tests/test_public_tunnel.py`.
- **LAN Share folders**: shared folders are browsable (`/d/<id>/<path>`) and downloadable as a streamed ZIP (`/z/<id>/<path>`, stored, ZIP64, data descriptors). Every path is resolved and must stay inside the shared folder; `..`, encoded separators, NTFS streams, junctions/symlinks, hidden/system files and drive roots are refused (tests include a real junction).
- **Edit and save back** (`app/core/edit_sync.py`, SFTP page): opened remote files are watched (QFileSystemWatcher + 2 s poll, 800 ms debounce, atomic-rename saves handled) and uploaded to the same path on every save. Before uploading, the remote size/date is compared with the version that was synced (`SFTPService.remote_stamp`), and a change on the server needs confirmation. Failed or declined uploads are not retried in a loop; re-opening a file with unsent edits opens the local copy instead of replacing it. Tests: `tests/test_edit_sync.py`.
- **One-click key login** (`app/services/key_login.py`, `KeyLoginDialog`, Servers page button + context menu): generates `termora_<server>_ed25519`, installs the public key with a constant POSIX script (the key goes on stdin, validated on both ends, no duplicate lines, chmod 700/600, restorecon), proves key-only login, then switches the server; the saved password is optionally deleted. A one-time password for servers without a saved one is kept in Credential Manager only during the setup. Tests: `tests/test_key_login.py`.
- **Keep apps opened from a terminal running** (`app/terminal/jobs.py`): silent-breakaway job plus a sweeper that adopts console descendants and leaves GUI-subsystem ones free. Crash tests: shells and `ping` die, a `pythonw` window survives (`tests/test_job_keep_apps.py`, `tests/test_unified_terminal.py`).
- **Snippets panel** in the terminal page (DB migration v2, `snippets` table). Click to paste, ▶/Ctrl+Enter to run (bracketed paste followed by Enter), search, edit/duplicate/delete, and "Save selection as snippet" from the terminal context menu. Snippets are stored unencrypted, and the editor warns against putting secrets in them. Covered by `tests/test_snippets.py` and a GUI run against the fake sshd.
- **Command suggestions (autocomplete)** in terminals (DB migration v3, `command_history`). The typed input is read from the screen after the prompt anchor, so shell Tab completion and history recall are reflected. A submitted line is read only when the shell breaks the line, because the echo can arrive after Enter. Never recorded: no-echo password prompts, lines after password/token-like prompts, alternate-screen input, lines with a leading space. Capped at 2000 commands per server, and the history can be cleared and disabled in Settings. Covered by `tests/test_autocomplete.py` and a GUI run against the fake sshd.
- **Rejected logins**: monitoring pauses on authentication or host-key failures instead of retrying every few seconds, which would risk a fail2ban ban. The terminal explains a rejected password, including the root/PermitRootLogin case. Covered by tests/test_auth_failures.py.
- **Unified terminal**: local CMD, Windows PowerShell and PowerShell 7 next to SSH, with split panes (Windows Terminal-style shortcuts), a session manager, a writer thread for non-blocking input, a Job Object against orphans (crash-tested), an isolated local environment, and separate command history for local shells (DB migration v4). Covered by `tests/test_unified_terminal.py` (real cmd/powershell processes) and a GUI run with 5 panes.
- **Plugin Store (GitHub registry)** (2026-12-12; `app/services/plugin_store/`, `PluginStorePage`, DB migration v11 with downgrade, `app/plugins/sandbox.py`, `app/plugins/monitor.py`, registry scaffold in `registry/Termora-Plugin-Registry/`): catalog via GitHub contents API → raw → SQLite cache (ETag, offline), pinned release + SHA-256 + ZIP + manifest-vs-entry verification, permission review, atomic install with kept previous version, rollback / auto-rollback / repair / reinstall, community policy, bubblewrap sandbox on Linux (UNIX-socket IPC; verified only on Linux CI, not on this Windows PC), Windows = Job Object only (no sandbox, community plugins blocked by default). Broadcast Command 1.1.0 (register_settings + permission reasons) is the first Official entry; reproducible ZIP via `scripts/build_plugin_package.py`, published by `.github/workflows/plugin-release.yml`. Docs: `docs/PLUGIN_*.md`. Open: create the registry repo and push tag `plugin-broadcast-command-v1.1.0` (docs/PLUGIN_REGISTRY_SETUP.md); AppContainer not implemented.
1. **No connection multiplexing.** Windows OpenSSH does not support ControlMaster, so each SFTP
   operation and each monitoring sample opens a new SSH connection (typically 0.2–1 s).
2. **Monitoring is Linux-only.** It needs `/proc` and POSIX `sh`.
3. **Terminal emulator (pyte)** does not support mouse reporting, sixel/images or double-width/height
   line attributes, and very large outputs can render slowly. Wide CJK glyphs are drawn per cell.
4. **Passphrase-protected keys** work interactively in the terminal. Background operations need the key
   loaded in ssh-agent, because passphrases are not stored.
5. **Password authentication with keyboard-interactive/2FA** works only in the terminal. The askpass
   helper answers plain password prompts only, by design.
6. **Remote names containing `\`, or both `'` and `"`,** cannot be addressed through Windows sftp.exe.
   They are rejected with a clear error.
7. **The executable is not code-signed**, so SmartScreen may warn. Signing needs your own certificate.
8. **Integration tests** use a paramiko fake server, not a real OpenSSH sshd. Before release, run the
   manual pass below against a real Linux server.

## Live verification (103.42.5.208, Ubuntu, OpenSSH 9.6p1, password auth) — 2026-12-07
Passed: banner probe · host-key fetch + fingerprint · password login via askpass · monitoring (CPU/RAM/disk/mounts/load/uptime) · SFTP home + listing · interactive ConPTY shell (`uname`, `whoami`) · exact chmod modes · injection-style path treated literally.

## Manual release checklist (real server)
- [x] Password server with a saved password: test, SFTP and monitoring work without prompts
- [ ] Add a server with key auth → Test → host-key dialog → Trust → success
- [ ] Terminal: `top`, `vim` (alternate screen), resize the window, copy/paste, Ctrl+C, reconnect
- [ ] SFTP: upload a folder by drag & drop, download, rename, chmod, delete, cancel a large transfer
- [ ] Monitoring at a 5 s interval for a few minutes; check the charts and the values against `top`/`df` on the server
- [ ] Set up key login on a password server; reconnect without a password
- [ ] Open a remote text file, edit it in Notepad/VS Code, save twice; check the server copy
- [ ] Run `code .` in a Termora terminal, close Termora: VS Code stays open
- [ ] Tunnel to a real PostgreSQL on a server; connect with a client to localhost:<port>
- [ ] LAN Share: scan the QR with a phone on the same Wi-Fi, play a video (seek), send a photo back
- [ ] Change the server host key → connection is refused with a "CHANGED" warning

## Hybrid terminal engine (2026-12-14, branch feature/hybrid-terminal-engine)
Docs: HYBRID_ARCHITECTURE, TERMINAL_ENGINE_SELECTOR, RUST_ENGINE_SETUP, PYTHON_BACKEND, RUST_BACKEND,
TERMORA_SHELL, SSH_BACKEND, PERFORMANCE_BENCHMARKS, BUILDING.

Done and tested (Windows): Rust workspace (terminal-core, termora-shell, terminal-ssh, PyO3 bindings),
Settings → Terminal engine selector (Python / Rust / Auto, fallback, health, default shell, native
SSH switch), per-pane engine badge and fallback notice, Rust emulator rendered through the existing
view (RustScreen), Termora Shell + Bash/Zsh/Fish/Nushell profiles, optional native SSH panes,
`--self-test-engines`, build scripts, benchmark script.

Open items:
- [ ] **Ctrl+C**: under pytest, 0x03 written to a pseudo console did not stop `ping` on EITHER engine
      (Python engine included, so not a regression). Check manually in the running app (both engines);
      `tests/terminal_engine/test_ctrl_c.py` is xfail and `termora-shell` `ctrl_c_*` is `#[ignore]` until then.
- [ ] Linux: build and run `scripts/build_rust_engine.sh --test` + pytest on Linux x86_64 and ARM64 (not
      possible here: no WSL/Docker). Linux benchmarks not measured.
- [ ] Native SSH against a real OpenSSH server (only the paramiko fake server so far); agent auth on a
      machine with the OpenSSH agent running.
- [ ] A full `scripts\build.ps1` packaged build with the engine bundled (spec + self-test are in place,
      the frozen build was not produced in this session).
- [ ] Mouse reporting to programs (modes are tracked, the view does not send mouse events yet).
- [ ] Termora Shell: no pipes/redirection, no custom line editor (documented).
- [ ] Add the Rust dependencies' licences to THIRD_PARTY_NOTICES.md before shipping the engine.
- [ ] Add the README section (README.md had uncommitted edits by the owner, so it was not changed).

## Possible next steps
- Port forwarding (`-L/-R/-D`) manager and ProxyJump picker
- Session logging to a file and broadcast input to multiple terminals
- Import from `~/.ssh/config` / PuTTY sessions
- MSI installer (WiX) and code signing
