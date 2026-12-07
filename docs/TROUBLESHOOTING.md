# Troubleshooting

Logs: `%LOCALAPPDATA%\OpenSSHManager\logs\openssh_manager.log`, also available from Settings → *Open logs*. The log is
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
