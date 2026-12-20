# Installation guide

## 1. Prerequisites

| Requirement | How to check / install |
|---|---|
| Windows 10 (1809+) or Windows 11, 64-bit | `winver` |
| Windows OpenSSH Client | `ssh -V` in PowerShell should print `OpenSSH_for_Windows_…` |
| Python 3.12 (source installs only) | `py -3.12 --version` |

### Install the OpenSSH Client if it is missing

Go to Settings → System → Optional features → *Add a feature* → **OpenSSH Client**, or run this in an
**elevated** PowerShell:

```powershell
Add-WindowsCapability -Online -Name OpenSSH.Client~~~~0.0.1.0
```

If you use a separate Win32-OpenSSH installation (for example `C:\Program Files\OpenSSH`), set its folder
under **Settings → OpenSSH → Custom folder**.

### Optional: enable ssh-agent (needed for "SSH agent" authentication)

```powershell
# elevated PowerShell
Set-Service -Name ssh-agent -StartupType Manual
Start-Service ssh-agent
```

You can also click **Start agent service** on the SSH Keys page. Windows will show a UAC prompt.

## 2a. Installer (recommended)

Run the latest `Termora-Setup-<version>.exe` and click through the wizard. No administrator rights are needed.
It installs to `%LOCALAPPDATA%\Programs\Termora`, adds a Start-menu shortcut (and optionally a
desktop one), and warns you if the Windows OpenSSH Client is missing. Running it again upgrades in place.

### Automatic Windows updates

If you have 1.0.0, close Termora and run the newer installer once over your existing installation.
Keep your existing installation folder. Your server profiles, settings and credentials stay in place.

Starting with 1.1.0, per-user Windows installations check the project's public GitHub releases
shortly after launch and every six hours while open. Termora downloads a newer stable Windows
installer in the background, checks its size and GitHub SHA-256 digest, and installs it on normal exit.
You can keep working until you quit. Use **About → App updates** to check manually, restart to
apply a ready update, or disable automatic updates. When disabled, a manual check can download
an update, and only **Update and restart** installs it. Setup logs are in
`%LOCALAPPDATA%\Termora\updates\setup.log`.

For maintainers, set `APP_VERSION` in `config.py` to a higher three-part version, build with
`scripts\build.ps1 -Installer`, and attach the generated `Termora-Setup-X.Y.Z.exe` to a stable
GitHub release tagged `vX.Y.Z` in `Tanvir-yzu/Termora-SSH-Manager`. The updater ignores plugin
tags, drafts, prereleases and builds that only exist on your PC.

## 2b. Packaged folder (portable, no installer)

1. Copy the `Termora` folder anywhere you like, for example `C:\Program Files\Termora` or
   `D:\Tools\Termora`.
2. Run `Termora.exe`. Keep `termora-askpass.exe` in the same folder; it supplies saved passwords to OpenSSH.
3. Optional portable mode: create an empty `portable.flag` file next to the exe and all data is stored in `.\data`.

## 2c. Run from source

```powershell
cd "D:\Programming\OpenSSH Manager"
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt        # runtime only
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt    # + tests / build tools
.\venv\Scripts\python.exe main.py
```

## 2d. Linux

Linux builds come from GitHub Actions (`.github/workflows/build-linux.yml`): every run uploads them as an
artifact, and pushing a `v*` tag attaches them to that GitHub Release. They run on x86_64 distributions with
glibc 2.35 or newer (Ubuntu 22.04+, Debian 12+, Fedora 36+ …).

* **AppImage**: `chmod +x Termora-<version>-x86_64.AppImage`, then run it.
* **tar.gz**: unpack it and run `Termora/Termora`.

Needs the OpenSSH client (`sudo apt install openssh-client`) and a desktop keyring (GNOME Keyring or KWallet,
present on normal desktops) for saved passwords and API keys. Data lives in `~/.local/share/termora`.

Differences from Windows: local terminals open your login shell (`$SHELL`); the File Explorer integration
options are hidden; "Show in Explorer" opens your file manager.

Build it yourself on Linux with `scripts/build_linux.sh` (see the comments at its top for the system packages).

## 3. First steps

1. **Server Manager → Add server**: enter the name, host, port and username, then pick an authentication method.
   - *SSH key*: choose a registered key or browse to a private key file.
   - *SSH agent*: uses the keys loaded in ssh-agent and your default `~/.ssh/id_*` files.
   - *Password*: saved to Windows Credential Manager. A saved password is required for SFTP,
     monitoring and connection tests. Without one, the terminal asks you interactively.
2. Click **Test**. On the first connection the server's host-key fingerprint is shown. Compare it with the
   fingerprint your administrator gives you (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the
   server), then click *Trust and continue*.
3. Open a **terminal**, browse files with **SFTP**, or start **Monitoring** (Linux servers only).

## 4. Uninstall

Installer: Settings → Apps → *Termora* → Uninstall. Portable folder: delete it. Your data is kept either way;
to remove it as well, delete `%LOCALAPPDATA%\Termora` (or `.\data` in portable mode).
Saved passwords are in Windows Credential Manager under *Generic credentials*, named `server:<id>@OpenSSHManager`.
Delete them there if you no longer need them.
