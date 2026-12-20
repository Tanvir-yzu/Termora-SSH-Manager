<div align="center">

---

## ✨ Why Termora?

<table>
<tr>
<td width="33%" valign="top">

## 🚀 Features


|      | Module                       | Highlights                                                                                                                                                                                                                                                                                                                                                                                                    |
| :----: | ------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
|  📊  | **Dashboard**                | Online/offline servers at a glance, open sessions, live CPU / memory / disk / network / GPU of this PC, quick actions                                                                                                                                                                                                                                                                                         |
| 🖥️ | **Server Manager**           | Groups, favourites, search, connection tests, host-key verification. Key, agent or password login. **One-click key login setup**: creates an Ed25519 key, installs it, verifies it and switches the server over                                                                                                                                                                                               |
|  💻  | **Terminal**                 | Tabs and **split panes** for SSH, CMD, PowerShell, PowerShell 7 or your Linux login shell. True colour, UTF-8, vim/htop, bracketed paste, snippets, command suggestions and 15 colour themes                                                                                                                                                                                                                  |
|  📁  | **SFTP File Manager**        | This PC and the server side by side. Drag & drop, transfer queue with cancel, chmod, recursive delete, and **edit-and-save-back** for remote files                                                                                                                                                                                                                                                            |
|  🔗  | **Port Forwarding**          | `ssh -L` tunnels with presets for PostgreSQL, MySQL, Redis, MongoDB and admin panels. Auto-start, and they stop when Termora closes                                                                                                                                                                                                                                                                           |
|  📱  | **LAN Share**                | Share files and folders with any phone on your Wi-Fi via QR code. No app needed. Optional **internet sharing** via ngrok, cloudflared or LocalXpose                                                                                                                                                                                                                                                           |
|  🔑  | **SSH Keys**                 | Generate Ed25519 / RSA-4096, import, export, fingerprints, ssh-agent add/remove                                                                                                                                                                                                                                                                                                                               |
|  📈  | **Monitoring**               | Read-only CPU, RAM, swap, disk, network, load, uptime and latency at 5–60 s intervals, stored and charted                                                                                                                                                                                                                                                                                                    |
|  ✨  | **AI Assistant**             | Optional chat, error debugger and plan → approve → verify agent. OpenAI, Claude, Gemini, DeepSeek, OpenRouter, Ollama or any OpenAI-compatible endpoint                                                                                                                                                                                                                                                     |
|  🕘  | **History**                  | Connection history and audit log with filters and CSV export                                                                                                                                                                                                                                                                                                                                                  |
|  🤖  | **Remote Devices (Android)** | USB and Wi-Fi (Wireless debugging) devices via ADB: dashboard with search, groups, tags and favourites, live **screen control** (scrcpy), dual-pane **file manager** with transfer queue, **APK manager**, Android shell tabs, logcat, device monitor, screenshots and **screen recording**, notifications                                                                                                    |
| ⚙️ | **Automation Center**        | Reusable multi-device tasks (device info, screenshots, logcat export, APK install, file copy, shell commands) — run only on click, with confirmation and history                                                                                                                                                                                                                                             |
|  🧩  | **Plugins**                  | Extend Termora with plugins that run in their own process, talk to Termora over authenticated JSON-RPC and only get the permissions you grant (never passwords or keys). Ships with **Broadcast Command**: one command on many servers, separate outputs, approval and cancel. The **Plugin Store** installs more from the GitHub plugin registry (SHA-256 verified, permission review, updates and rollback) |

## 📸 Screenshots

<table>
<tr>
<td width="50%"><img src="docs/screenshots/terminal.png" alt="Split-pane terminal"><p align="center"><b>Terminal</b>: tabs and split panes</p></td>
<td width="50%"><img src="docs/screenshots/sftp.png" alt="SFTP file manager"><p align="center"><b>SFTP</b>: local and remote side by side</p></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/servers.png" alt="Server manager"><p align="center"><b>Server Manager</b>: groups, favourites, status</p></td>
<td width="50%"><img src="docs/screenshots/monitoring.png" alt="Server monitoring"><p align="center"><b>Monitoring</b>: live read-only metrics</p></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/lan_share.png" alt="LAN Share"><p align="center"><b>LAN Share</b>: send files to your phone by QR</p></td>
<td width="50%"><img src="docs/screenshots/dashboard_light.png" alt="Light theme"><p align="center"><b>Light theme</b>: or follow your system</p></td>
</tr>
</table>

<details>
<summary><b>🌗 Dark vs light terminal</b></summary>
<br>


| Dark | Light |
| :----: | :-----: |
|      |      |

</details>

## 📦 Download

Get the latest build from **[Releases](https://github.com/Tanvir-yzu/Termora-SSH-Manager/releases/latest)**.


| Platform                       | File                                    | How to run                                                          |
| -------------------------------- | ----------------------------------------- | --------------------------------------------------------------------- |
| **Windows 10 / 11** (64-bit)   | `Termora-Setup-<version>.exe`           | Run the installer. No admin rights needed, and it upgrades in place |
| **Linux** x86_64 (glibc 2.35+) | `Termora-<version>-x86_64.AppImage`     | `chmod +x Termora-*.AppImage && ./Termora-*.AppImage`               |
| **Linux** (plain folder)       | `Termora-<version>-linux-x86_64.tar.gz` | Unpack, then run `Termora/Termora`                                  |

**Requirements:** the OpenSSH client (built into Windows 10 1809+ and 11, or `sudo apt install openssh-client` on Linux). On Linux, saved passwords need a desktop keyring such as GNOME Keyring or KWallet.
Step-by-step setup is in [docs/INSTALL.md](docs/INSTALL.md).

> [!NOTE]
> Termora was formerly called **OpenSSH Manager**. Installing Termora upgrades it in place: servers, snippets, history, settings and AI providers are copied over on first start, and saved passwords and API keys keep working.

## 🛡️ Security

- **Secrets stay in the OS vault.** Passwords and API keys live only in Windows Credential Manager or the Linux Secret Service. OpenSSH receives passwords through `SSH_ASKPASS`, never via the command line, environment, files or logs.
- **Strict host-key checking** is the default. Unknown keys are shown as SHA-256 fingerprints and trusted only after you confirm. A changed key always blocks the connection.
- **No shell injection.** Every process is started with an argument list, and nothing uses `shell=True`. Hosts, usernames and custom options are validated, and options that run local commands (`ProxyCommand`, `LocalCommand`, …) or disable host-key checks are rejected.
- **Safe SFTP paths.** File names are quoted for sftp's own parser, so they can't inject commands or expand as globs.
- **Redacted logs.** Passwords, passphrases and private-key blocks are filtered out of logs, and private-key contents are never shown in the UI.
- **AI never acts alone.** AI-suggested commands require per-command approval, and the AI never silently switches providers.

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/AI_SECURITY.md](docs/AI_SECURITY.md)

## ⌨️ Terminal shortcuts

<details>
<summary>Show all shortcuts</summary>
<br>


| Keys                                                                                           | Action                                          |
| ------------------------------------------------------------------------------------------------ | ------------------------------------------------- |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>T</kbd>                                                  | New tab with the same shell/server              |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>1</kbd> / <kbd>2</kbd> / <kbd>3</kbd>                    | New CMD / Windows PowerShell / PowerShell 7 tab |
| <kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>D</kbd>                                                   | Split the current pane (along its longer side)  |
| <kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>=</kbd> / <kbd>-</kbd>                                    | Split right / split down                        |
| <kbd>Alt</kbd>+<kbd>Arrow</kbd>                                                                | Move focus to the neighbouring pane             |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>W</kbd>                                                  | Close the current pane                          |
| <kbd>Ctrl</kbd>+<kbd>Tab</kbd> / <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>Tab</kbd>               | Next / previous tab                             |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>R</kbd>                                                  | Restart (local) or reconnect (SSH)              |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>C</kbd> / <kbd>V</kbd>                                   | Copy / paste                                    |
| <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>S</kbd>                                                  | Show or hide snippets                           |
| <kbd>Ctrl</kbd>+<kbd>Wheel</kbd>, <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>=</kbd> / <kbd>-</kbd> | Bigger / smaller text                           |

</details>

<details>
<summary><b>🪟 Open Termora from File Explorer (Windows)</b></summary>
<br>

- Type **`termora`** in File Explorer's address bar (or Win+R) to open a terminal in that folder. If Termora is already running, it opens as a new tab.
- Right-click a folder → **Open in Termora** (Windows 11: *Show more options*).
- Command line: `Termora.exe [--cmd | --powershell | --pwsh] [--dir <folder> | <folder>]`, `--no-terminal`.
- Choose the shell and turn both features on or off in **Settings → General → Terminal**.

</details>

## 🛠️ Build from source

```powershell
# Windows
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\venv\Scripts\python.exe main.py                                          # run
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -Zip            # tests → exe → smoke test
```

```bash
# Linux
python3.12 -m venv venv && venv/bin/pip install -r requirements-dev.txt
venv/bin/python main.py                                                    # run
scripts/build_linux.sh                                                     # tests → AppImage + tar.gz
```

Linux builds are also produced automatically by [GitHub Actions](.github/workflows/build-linux.yml) on every push. Pushing a `v*` tag attaches them to the release.

### 🧪 Tests

```powershell
.\venv\Scripts\python.exe -m pytest tests                  # unit + integration
.\venv\Scripts\python.exe scripts\dev_e2e.py out_dir       # drives the real GUI end-to-end
.\venv\Scripts\python.exe scripts\make_screenshots.py      # regenerates docs/screenshots
```

The integration tests run the **real OpenSSH binaries** against an in-process SSH server (`tests/integration/fake_sshd.py`), so no VPS is required.

Remote Devices tests use a fake `adb` / ADB server / scrcpy (`tests/android/`). With a real phone connected, the
non-destructive hardware checks run with `set TERMORA_REAL_DEVICE=<serial>` and
`pytest tests/android/test_real_device.py`.

## 🗂️ Data locations


| Mode     | Location                                                                  |
| ---------- | --------------------------------------------------------------------------- |
| Windows  | `%LOCALAPPDATA%\Termora\` (`termora.db`, `logs\`, `backups\`, `runtime\`) |
| Linux    | `~/.local/share/termora/` (or `$XDG_DATA_HOME/termora`)                   |
| Portable | An empty `portable.flag` next to the executable stores data in `./data/`  |
| Override | Set the `OSM_DATA_DIR` environment variable                               |

## 📚 Documentation


| Guide                                                                                                                                                                                  |                                                                           |
| ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| [INSTALL.md](docs/INSTALL.md)                                                                                                                                                          | Installing on Windows and Linux, first steps                              |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md)                                                                                                                                                | Design and security model                                                 |
| [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)                                                                                                                                          | Common problems and fixes                                                 |
| [AI_PROVIDER_GUIDE.md](docs/AI_PROVIDER_GUIDE.md)                                                                                                                                      | Setting up AI providers                                                   |
| [REMOTE_DEVICES_README.md](docs/remote_devices/REMOTE_DEVICES_README.md)                                                                                                               | Android devices: USB, Wi-Fi, screen, files, apps, media                   |
| [AUTOMATION_GUIDE.md](docs/remote_devices/AUTOMATION_GUIDE.md)                                                                                                                         | Automation Center tasks and steps                                         |
| [PLUGINS.md](docs/PLUGINS.md)                                                                                                                                                          | Using plugins, the security model, writing your own                       |
| [PLUGIN_STORE.md](docs/PLUGIN_STORE.md)                                                                                                                                                | The Plugin Store: browse, install, update, roll back, permissions         |
| [PLUGIN_SECURITY.md](docs/PLUGIN_SECURITY.md)                                                                                                                                          | What protects you from plugins (and what does not), sandbox status per OS |
| [PLUGIN_SYSTEM.md](docs/PLUGIN_SYSTEM.md)                                                                                                                                              | Plugin Store architecture, install workflow, database                     |
| [PLUGIN_DEVELOPER_GUIDE.md](docs/PLUGIN_DEVELOPER_GUIDE.md)                                                                                                                            | Writing a plugin for the store                                            |
| [PLUGIN_PUBLISHING_GUIDE.md](docs/PLUGIN_PUBLISHING_GUIDE.md)                                                                                                                          | Publishing Official and community plugins                                 |
| [PLUGIN_REGISTRY_SETUP.md](docs/PLUGIN_REGISTRY_SETUP.md)                                                                                                                              | Creating the GitHub plugin registry repository                            |
| [Remote Devices installation](docs/remote_devices/INSTALLATION.md) · [architecture](docs/remote_devices/ARCHITECTURE.md) · [troubleshooting](docs/remote_devices/TROUBLESHOOTING.md) | ADB / scrcpy setup, design, fixes                                         |
| [DEVELOPMENT_CHECKLIST.md](docs/DEVELOPMENT_CHECKLIST.md)                                                                                                                              | Status and known limitations                                              |

## 📄 License

Termora is **proprietary, source-available software**. Copyright © 2026 Tanvir ([Tanvir-yzu](https://github.com/Tanvir-yzu)). All rights reserved.

The source code is public so you can read it, check its security and report problems. That does **not** make it open source.


| ✅ You may                                                                          | ❌ You may not (without written permission)                |
| ------------------------------------------------------------------------------------- | ------------------------------------------------------------ |
| Read the source code                                                                | Copy or reuse the code in other projects                   |
| Download and use official builds for personal, educational or internal business use | Redistribute, sell or sublicense Termora or any part of it |
| Report bugs and send pull requests                                                  | Publish modified versions or derivative works              |
| Build and share your own plugins with the public Plugin API                         | Use the Termora name or logo for another product           |

Third-party libraries such as PySide6 (LGPL-3.0) and pyte (LGPL-3.0) keep their own licenses. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Read the full terms in [LICENSE](LICENSE). To ask for permission, [open an issue](https://github.com/Tanvir-yzu/Termora-SSH-Manager/issues).

<div align="center">
<br>
<img src="resources/brand/termora_logo.png" alt="" width="40"><br>
<sub>Built with Python, PySide6 and OpenSSH · Made by <a href="https://github.com/Tanvir-yzu">Tanvir-yzu</a></sub>
</div>
