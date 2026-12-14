# Native SSH backend (optional, experimental)

Termora's SSH terminals use the system **OpenSSH client** (`ssh.exe`). That remains the default and is
unchanged. The native backend is an alternative, built into the Rust engine (`terminal-ssh`, russh 0.66
with the `ring` crypto backend), and is used only when:

1. **Settings → Terminal → "Use the native Rust SSH client"** is on (default: off), and
2. the SSH pane runs on the **Rust** engine, and
3. the installed extension was built with the `ssh` feature (default).

SFTP, port forwarding, key management and everything else keep using OpenSSH; nothing about them changes.

## Security behaviour

| Situation | Behaviour |
|---|---|
| Host key in `known_hosts` | accepted (same file OpenSSH uses: Settings → known_hosts file, default `~/.ssh/known_hosts`) |
| Unknown host | Termora's normal trust dialog (ssh-keyscan + fingerprint confirmation) runs **before** connecting, as for OpenSSH. If the key is still unknown, the connection fails and shows the SHA-256 fingerprint. |
| `StrictHostKeyChecking = accept-new` (set by the user in Settings) | an unknown key is accepted and saved to known_hosts, as OpenSSH does |
| `StrictHostKeyChecking = no` | **not honoured** by the native client; unknown keys are refused |
| Host key changed | always refused, with a warning that the connection may be intercepted |
| Host certificates | refused (not supported); use OpenSSH |

The Rust API never accepts an unknown key unless the caller passes back the exact fingerprint the
server presented (`trusted_fingerprint`), i.e. after a person confirmed it.

Secrets: the password comes from the system credential store (keyring) only when connecting, is
dropped afterwards, and never appears in logs, error messages or `repr()`. Errors are tested for this.

## Authentication

Tried in this order, using only what the server's settings allow:

* **Agent** (servers set to Agent or Key): Windows OpenSSH agent pipe `\\.\pipe\openssh-ssh-agent`;
  Linux `$SSH_AUTH_SOCK`.
* **Key file** (servers set to Key): OpenSSH-format keys (ed25519, ECDSA, RSA), encrypted or not.
  An encrypted key works when an agent has it loaded; the native client cannot prompt for a
  passphrase yet. Legacy encrypted PEM keys (`Proc-Type: 4,ENCRYPTED`) are rejected with a message
  explaining how to convert them (`ssh-keygen -p -f key`).
* **Password** (servers set to Password): the saved password. The native client cannot prompt; without
  a saved password the pane explains this.

Keyboard-interactive / 2FA, `~/.ssh/config` options, ProxyJump, port forwarding and X11 are **not**
supported by the native client — use OpenSSH (turn the option off) for those servers.

## Session features

PTY (`xterm-256color`, pane size), interactive I/O, window resize forwarding, exit status, keepalive
(the server's keepalive interval), connect/authentication timeouts (the server's connect timeout).

## Tests

* `tests/terminal_engine/test_native_ssh.py` – against the paramiko fake server: unknown host
  (fingerprint, nothing written, wrong fingerprint refused, confirmed fingerprint saved), changed key
  refused even with a "trusted" fingerprint, shell I/O with Unicode, resize, exit code, wrong password
  (secret not in the message), OpenSSH keys with and without passphrase, legacy PEM message,
  key→password fallback, connection refused and timeout.
* `tests/terminal_engine/test_native_ssh_pane.py` – a real SSH pane: keyring password, host key
  shown, I/O, exit; accept-new saves the key; changed key refused in the pane; option off → OpenSSH.

Not yet verified against a real OpenSSH server (`sshd`) — only the paramiko fake server. A manual
check against a real server is listed in DEVELOPMENT_CHECKLIST.md.
