
# Security policy

Termora manages SSH access to servers, so security reports are taken seriously.

## Supported versions

Security fixes go into the latest release. Please update to the
[latest release](https://github.com/Tanvir-yzu/Termora-SSH-Manager/releases/latest) before reporting.

## Reporting a vulnerability

**Please do not open a public issue for security problems.**

Report it privately through GitHub:
[Security → Report a vulnerability](https://github.com/Tanvir-yzu/Termora-SSH-Manager/security/advisories/new).

Include:

- the Termora version and operating system,
- what the problem is and what an attacker could do with it,
- steps to reproduce it, or a proof of concept,
- any suggested fix, if you have one.

Never include real passwords, private keys, API keys or details of servers you don't own.

## What to expect

- An acknowledgement within 7 days.
- An assessment and, if confirmed, a plan for a fix.
- Credit in the release notes when the fix is published, unless you'd rather stay anonymous.

Please give us reasonable time to release a fix before you share details publicly.

## In scope

- The Termora application, its installer and its builds.
- The plugin host and the plugin permission and approval system.
- LAN Share, internet sharing, port forwarding and the Remote Devices (ADB) features.
- Handling of credentials, host keys, the AI assistant's command approval and saved data.

## Out of scope

- Problems in OpenSSH, adb, scrcpy, ngrok, cloudflared or other external programs (report those to
  their projects).
- Third-party plugins not published in this repository.
- Attacks that need an already compromised computer or administrator access.
