# Troubleshooting

Logs: `%LOCALAPPDATA%\Termora\logs\termora.log`, also available from Settings → *Open logs*. The log is
redacted: passwords, passphrases and private keys are never written to it. **About → Copy diagnostics** copies
version information for bug reports.

| Symptom | Cause / fix |
|---|---|
| "OpenSSH Client not found" | Install the Windows optional feature (see INSTALL.md) or set a custom folder in Settings → OpenSSH. Git-for-Windows' `ssh.exe` is skipped on purpose because it cannot use the Windows ssh-agent. |
| "The server's host key is not trusted yet" | Normal on first contact. Use *Test* or *Host key* in the Server Manager to view and confirm the fingerprint. |
| "The server's host key has CHANGED" | The connection is blocked for your safety. If the server really was reinstalled, use **Server Manager → Host key → Remove and re-verify** and check the new fingerprint with the administrator. |
| "Authentication failed" | Check the username. For key authentication, make sure the public key is in `~/.ssh/authorized_keys` on the server. For agent authentication, make sure the key is loaded (SSH Keys page). For passwords, edit the server and save the password again. |
| "No password is saved for …" | SFTP, monitoring and tests run without user interaction. Save the password in the server dialog, or switch to key or agent authentication. |
| Key authentication fails with "UNPROTECTED PRIVATE KEY FILE" | Windows OpenSSH requires private keys to be readable only by you. Keys generated or imported by the app are secured automatically. For other keys, run `icacls C:\path\key /inheritance:r /grant:r "%USERNAME%:F"`. |
| Passphrase-protected key cannot be used for SFTP/monitoring | Load the key into ssh-agent (SSH Keys → *Add to agent*) and use *SSH agent* authentication, or give the server the key and keep the agent loaded. |
| ssh-agent "not running" | Run `Set-Service ssh-agent -StartupType Manual; Start-Service ssh-agent` in an elevated PowerShell, or use the **Start agent service** button. |
| Server shows *offline* although it is up | The status probe reads the SSH banner over TCP. Firewalls, VPNs or port knocking can block it. A host that accepts TCP but sends no SSH banner (for example through some proxies) is reported as offline on purpose. |
| Monitoring says "output was incomplete" | Monitoring needs Linux (`/proc`) and a POSIX `sh`. BSD, macOS and Windows servers are not supported. |
| Monitoring / SFTP slow on first use | Every background operation opens a fresh OpenSSH connection (Windows OpenSSH has no ControlMaster multiplexing). Using `Compression=yes` or a closer jump host in *Custom SSH options* can help. |
| Terminal shows odd characters | Choose a font that has the glyphs you need (Settings → Terminal → Font), such as Cascadia Mono. |
| `SmartScreen` warning on the exe | The build is not code-signed. Click *More info → Run anyway*, or sign it with your own certificate (`signtool`). |
| Database problems after an update | Settings → *Restore…* can load a backup. Every restore first saves a `pre_restore_*.db` copy of the current database next to it. |

## Set up key login fails at "Sign in with the key"
The public key was added, but the server still refuses it. Your server settings were **not** changed.
Common causes: `PubkeyAuthentication no` in `/etc/ssh/sshd_config`, `AuthorizedKeysFile` pointing elsewhere,
or a home folder that is group/world-writable (sshd `StrictModes`). Fix it on the server and click **Try again**;
the key is not added twice.

## A file I edited was not uploaded back
Saved changes are uploaded only while Termora is running and the file is listed under **Editing** in the SFTP
transfers panel. If the server copy changed after you opened it, Termora asks before replacing it; if you
declined, or the upload failed, save the file again to retry. The local copies live in
`%LOCALAPPDATA%\Termora\runtime\opened\server-<id>\`.

## An app I started from a terminal closed with Termora
Windowed programs (VS Code, browsers, viewers) keep running. Console programs (`python app.py`, `node`, `ping`,
`ssh` …) are closed with Termora on purpose, so nothing keeps running invisibly. To keep a console program
running, start it in its own window from Explorer or Windows Terminal instead.

## Phone can't open the LAN Share link
* The phone must be on the **same Wi-Fi/network** as the PC (not mobile data, not a guest network that isolates clients).
* The first time sharing starts, Windows asks whether Termora may use the network. Allow **Private networks**. If you
  clicked Cancel: Windows Security → Firewall & network protection → Allow an app through firewall → Termora.
* If the Wi-Fi is set to **Public** in Windows, incoming connections are blocked; switch it to Private
  (Settings → Network & internet → Wi-Fi → your network).
* With a VPN/proxy app (TUN mode) running, pick the Wi-Fi address (192.168.x.x) in the address list under the QR code.

## A tunnel fails to start
* "Port … is already used on this PC": another program (often a local database) uses that port — choose another
  local port, e.g. 15432 instead of 5432.
* "Running, but the server could not reach localhost:5432": the tunnel works but nothing listens on that port on
  the server (service stopped, or it listens on another address).
* Login errors are the same as for the terminal: test the server on the Servers page first.

## Share over the internet
* The card says how to install a provider if none is found: `winget install ngrok.ngrok`, then
  `ngrok config add-authtoken <token>` (free account at ngrok.com). `cloudflared` works too, without an account.
* Free ngrok links show an ngrok notice page once; the visitor taps **Visit Site**.
* “already running somewhere else” (ERR_NGROK_108): the free plan allows one tunnel at a time — close other
  ngrok windows.
* Sharing stops automatically after the chosen time and whenever Termora closes. *New link* cuts off everyone
  who has the old link; the internet address stays the same.

## LocalXpose
* There is no winget package: download the Windows zip from localxpose.io/download, unzip it, then Settings →
  Internet Sharing → LocalXpose → **Choose loclx.exe…**.
* Log in once with **Log in to LocalXpose** (a terminal runs `loclx account login`; paste your access token there).
  LocalXpose stores the token itself — Termora never sees it.
* If sharing fails with a login message, log in again and click **Check again**.

## Plugins

* **A plugin shows "failed"** — Settings → Plugins → select it → the red message and the *Plugin log* show why
  (for example an import error or `activate()` taking longer than 20 seconds). Fix or update the plugin, then
  *Enable* again.
* **"crashed repeatedly and was stopped"** — the plugin process exited 3 times within 5 minutes. Termora stopped
  restarting it; check the plugin log, then *Restart*.
* **A plugin does nothing / "permission was not granted"** — new plugins have no permissions. Tick the ones it
  needs, *Save permissions* (the plugin restarts).
* **A plugin cannot start other programs or use the clipboard (Windows)** — by design: plugins run in a restricted
  Job Object.
* **"Not installed: …"** when installing a ZIP — the archive failed validation (manifest, unsafe paths, size). The
  message says which rule; nothing was installed.
* See [PLUGINS.md](PLUGINS.md) for the security model and the developer guide.
