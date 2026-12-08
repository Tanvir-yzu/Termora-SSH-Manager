# Termora SSH Manager

**Your Servers. One Terminal.**

> Termora was formerly called “OpenSSH Manager”. Installing Termora upgrades it in place: servers, snippets, history, settings and AI providers are copied from `%LOCALAPPDATA%\OpenSSHManager` to `%LOCALAPPDATA%\Termora` on first start (the old folder is kept as a backup), and saved passwords and API keys keep working.

A Windows 10/11 desktop application for managing SSH servers. It uses the **native Windows OpenSSH
client** (`ssh.exe`, `sftp.exe`, `ssh-keygen.exe`, `ssh-add.exe`, `ssh-keyscan.exe`) as its SSH engine
and is built with Python 3.12 and PySide6.


| Module                | What it does                                                                                                                                                                                                                                                        |
| ----------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Dashboard**         | Saved / online / offline server counts, active sessions, per-server status with latency and CPU/RAM/disk, quick connect, recent connections and activity                                                                                                            |
| **Server Manager**    | Add, edit, duplicate and delete server profiles. Supports groups, favourites, search, connection tests and host-key verification. Authentication by key, agent or password; per-server timeout, keep-alive and custom OpenSSH options **Set up key login** (one click): creates an Ed25519 key, adds the public key to the server's `authorized_keys` using the current login, checks that key login works, then switches the server to it and can delete the saved password |
| **AI Assistant**      | Optional AI Chat, Debugger (Python/Django/Node.js/Rust/systemd/Nginx/database errors) and Agent (plan → approve → verify) through one provider-independent service. Providers: OpenAI, Anthropic Claude, Google Gemini, DeepSeek, OpenRouter, Ollama and custom OpenAI-compatible endpoints, managed in **Settings → AI Providers** (several configurations, default + optional announced fallback, model discovery, real connection tests, usage and cost statistics). API keys live only in Windows Credential Manager. AI-suggested commands never run without per-command approval. See [docs/AI_PROVIDER_GUIDE.md](docs/AI_PROVIDER_GUIDE.md) |
| **Terminal**          | One built-in terminal for **CMD**, **Windows PowerShell**, **PowerShell 7** (if installed) and **SSH** to your servers. Every session runs in Windows ConPTY and is drawn by the same VT renderer: tabs, **split panes**, 256-colour and true colour, UTF-8, scrollback, alternate screen (vim/htop/less), copy/paste, bracketed paste, resizing, restart and stop. Shells and the console programs they run are put in a Windows Job Object, so none survive the app, even after a crash. Windowed apps you start from a terminal (`code .`, `start chrome`, an image viewer …) are left outside it and keep running after Termora closes. Also includes a **Snippets** panel (Ctrl+Shift+S) and **command suggestions** while you type, kept per server and per local shell. **Themes** (palette button): 15 terminal colour schemes — OpenSSH Dark/Light, Flexoki, Kanagawa Wave/Dragon/Lotus, Hacker Blue/Green/Red, Everforest, Night Owl, Light Owl, Aura — or Auto to follow the app theme |
| **SFTP File Manager** | Two panes (this PC and the remote server). Browse, upload, download, drag & drop, rename, delete (recursive), mkdir and chmod. The transfer queue shows progress and can cancel transfers **Edit and save back**: a server file opened by double-click is watched, and every save is uploaded to the same path. If the file changed on the server meanwhile, you are asked first; the *Editing* button lists synced files and stops syncing |
| **Port Forwarding**   | SSH tunnels (`ssh -N -L`): *local port → server → remote host:port*, with Start/Stop buttons, presets (PostgreSQL, MySQL, Redis, MongoDB, web/admin panels), auto-start, and an option to let other devices on your network use the tunnel. Tunnels use the server's normal login and host-key checks and stop when Termora closes |
| **LAN Share**         | Share files **and whole folders** with phones, tablets and other PCs on the same Wi-Fi (folders open like a file browser with photo thumbnails, and any folder can be downloaded as one ZIP): they scan a QR code (or open the link) and stream or download in the browser — videos play with seeking, no app needed. Devices can also **send files to this PC** (saved in `Downloads\Termora Received`, never overwriting). Secret link per session, only the files you add are reachable, and nothing is served until you click *Start sharing*. Also available from the SFTP local pane (right-click → *Share on my network*). **Share over the internet** (ngrok-style): with ngrok, cloudflared or LocalXpose set up (Settings → Internet Sharing has a step-by-step guide), one click gives an https link + QR that works from anywhere; confirmation before every start, auto-stop timer (1 h default), and internet visitors can't send files unless you allow it |
| **SSH Key Manager**   | Generate Ed25519 / RSA-4096 keys, import, export, copy and view public keys, show fingerprints, add/remove keys in ssh-agent, assign keys to servers                                                                                                                |
| **Monitoring**        | Read-only collection of CPU, RAM, swap, disk, network rate, load, uptime, SSH availability and latency at 5/10/30/60 s intervals. History is stored and charted                                                                                                     |
| **History**           | Connection history and an audit log of actions, with filters and CSV export                                                                                                                                                                                         |
| **Settings**          | Theme (dark/light), OpenSSH location, host-key policy, known_hosts, defaults, retention, terminal font, and database backup/restore                                                                                                                                 |


### Open Termora from File Explorer

* Type **`termora`** in File Explorer's address bar (or in Run, Win+R) — a **CMD terminal opens in that folder**.
  If Termora is already running it opens as a new tab there.
* Right-click a folder (or empty space in a folder) → **Open in Termora** (Windows 11: *Show more options*).
* Command line: `Termora.exe [--cmd | --powershell | --pwsh] [--dir <folder> | <folder>]`, `--no-terminal`.
* Settings → General → Terminal: choose the shell (default CMD) and turn both Explorer features on or off.
  The installer enables them (per user, no administrator rights).

### Terminal shortcuts

| Keys | Action |
|---|---|
| Ctrl+Shift+T | New tab with the same shell/server as the current tab |
| Ctrl+Shift+1 / 2 / 3 | New CMD / Windows PowerShell / PowerShell 7 tab |
| Alt+Shift+D | Split the current pane (along its longer side) |
| Alt+Shift+= / Alt+Shift+- | Split right / split down |
| Alt+Arrow keys | Move focus to the neighbouring pane |
| Ctrl+Shift+W | Close the current pane |
| Ctrl+Tab / Ctrl+Shift+Tab | Next / previous tab |
| Ctrl+Shift+R | Restart (local) or reconnect (SSH) the current pane |
| Ctrl+Shift+C / Ctrl+Shift+V | Copy / paste |
| Ctrl+Shift+S | Show or hide snippets |
| Ctrl+Wheel, Ctrl+Shift+= / - | Bigger / smaller text |

## Quick start (from source)

```powershell
cd "D:\Programming\OpenSSH Manager"
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\venv\Scripts\python.exe main.py
```

Requirements: Windows 10 1809+ or Windows 11 (64-bit), Python 3.12, and the Windows
**OpenSSH Client** optional feature, which is installed by default on current Windows builds.
For setup details see [docs/INSTALL.md](docs/INSTALL.md).

## Build the Windows executable

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1          # tests -> build -> smoke test
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -Zip     # also creates a .zip
```

Output: `dist\Termora\Termora.exe` (plus `termora-askpass.exe`, runtime files and `_internal\resources`).

## Tests

```powershell
.\venv\Scripts\python.exe -m pytest tests                 # unit + integration (~20 s)
.\venv\Scripts\python.exe scripts\dev_e2e.py out_dir      # drives the real GUI end-to-end
```

The integration tests run the **real OpenSSH binaries** against a local in-process SSH server
(`tests/integration/fake_sshd.py`, built on paramiko and used only for tests). No VPS is required.

## Security model (summary)

- Passwords are stored only in **Windows Credential Manager** (`keyring`). OpenSSH gets them through
  `SSH_ASKPASS`; the helper answers only client-generated *password* prompts, so the secret never
  appears in a command line, environment variable, file or log.
- **Strict host-key checking** is the default. Unknown keys are shown as SHA-256 fingerprints and are
  trusted only after you confirm. A changed key always blocks the connection.
- All processes are started with argument lists. Nothing uses `shell=True`. Hostnames, usernames and custom
  options are validated. Options that run local commands (`ProxyCommand`, `LocalCommand`, …) or turn off
  host-key verification are rejected.
- SFTP paths are quoted for sftp's own parser, which matches quoted strings literally, so a file name
  cannot inject commands or expand as a glob.
- Logs pass through a redaction filter that removes passwords, passphrases and private-key blocks.
  Private-key contents are never read into the UI. Destructive actions ask for confirmation.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full design and
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) for common problems.

## Data locations


| Mode     | Location                                                                                 |
| ---------- | ------------------------------------------------------------------------------------------ |
| Default  | `%LOCALAPPDATA%\Termora\` (`termora.db`, `logs\`, `backups\`, `runtime\`) |
| Portable | Put an empty `portable.flag` file next to `Termora.exe`; data goes to `.\data\`   |
| Override | Set the `OSM_DATA_DIR` environment variable                                              |

Host keys go to your normal `%USERPROFILE%\.ssh\known_hosts` unless you set a different file in Settings.

## Known limitations

See the "Known limitations" section in [docs/DEVELOPMENT_CHECKLIST.md](docs/DEVELOPMENT_CHECKLIST.md).
