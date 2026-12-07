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

Run `OpenSSHManager-Setup-1.0.0.exe` and click through the wizard. No administrator rights are needed.
It installs to `%LOCALAPPDATA%\Programs\OpenSSH Manager`, adds a Start-menu shortcut (and optionally a
desktop one), and warns you if the Windows OpenSSH Client is missing. Running it again upgrades in place.

## 2b. Packaged folder (portable, no installer)

1. Copy the `OpenSSHManager` folder anywhere you like, for example `C:\Program Files\OpenSSHManager` or
   `D:\Tools\OpenSSHManager`.
2. Run `OpenSSHManager.exe`. Keep `osm-askpass.exe` in the same folder; it supplies saved passwords to OpenSSH.
3. Optional portable mode: create an empty `portable.flag` file next to the exe and all data is stored in `.\data`.

## 2c. Run from source

```powershell
cd "D:\Programming\OpenSSH Manager"
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt        # runtime only
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt    # + tests / build tools
.\venv\Scripts\python.exe main.py
```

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

Installer: Settings → Apps → *OpenSSH Manager* → Uninstall. Portable folder: delete it. Your data is kept either way;
to remove it as well, delete `%LOCALAPPDATA%\OpenSSHManager` (or `.\data` in portable mode).
Saved passwords are in Windows Credential Manager under *Generic credentials*, named `server:<id>@OpenSSHManager`.
Delete them there if you no longer need them.
