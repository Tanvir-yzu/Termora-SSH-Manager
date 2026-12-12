"""OpenSSH ``SSH_ASKPASS`` integration.

ssh.exe launches the helper with the prompt as its single argument. The helper
looks up the credential named by ``OSM_ASKPASS_KEY`` in Windows Credential
Manager and prints it. It only answers the exact client prompt
``<user>@<host>'s password:`` for the server named by ``OSM_ASKPASS_EXPECT``;
any other prompt (a ProxyJump host's password, host-key confirmation,
passphrases, keyboard-interactive or unexpected server text) is refused with a
non-zero exit so ssh fails safely.

This module must stay import-light: it runs as a separate short-lived process.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ENV_KEY = "OSM_ASKPASS_KEY"
ENV_SERVICE = "OSM_ASKPASS_SERVICE"
ENV_EXPECT = "OSM_ASKPASS_EXPECT"          # "user@host" of the target server
_PASSWORD_PROMPT = re.compile(r"password", re.I)
_REFUSE = re.compile(r"passphrase|yes/no|fingerprint|continue connecting", re.I)


def answer(prompt: str, environ: dict[str, str] | None = None) -> str | None:
    """Return the secret to print for ``prompt``, or None to refuse."""
    env = os.environ if environ is None else environ
    if not _PASSWORD_PROMPT.search(prompt) or _REFUSE.search(prompt):
        return None
    expect = env.get(ENV_EXPECT, "")
    if not expect or prompt.strip().lower() != f"{expect}'s password:".lower():
        return None                        # e.g. "user@bastion's password:" from a ProxyJump host
    key = env.get(ENV_KEY, "")
    if not re.fullmatch(r"server:\d+", key):
        return None
    import keyring  # local import keeps startup fast for the refusal path

    service = env.get(ENV_SERVICE) or "OpenSSHManager"
    try:
        return keyring.get_password(service, key)
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    prompt = argv[0] if argv else ""
    secret = answer(prompt)
    if not secret:
        return 1
    data = (secret + "\n").encode("utf-8")
    try:
        os.write(1, data)  # works even when sys.stdout is None (windowed build)
    except OSError:
        return 1
    return 0


def helper_command() -> Path:
    """Path to an executable usable as SSH_ASKPASS.

    * Frozen build: the dedicated console helper ``termora-askpass.exe`` shipped next to the app.
    * Source checkout: a generated ``.cmd`` wrapper that runs this module with the current
      interpreter. Only client-generated password prompts reach it (see ssh_command).
    """
    from config import ASKPASS_EXE, IS_FROZEN, app_base_dir, runtime_dir

    if IS_FROZEN:
        exe = app_base_dir() / ASKPASS_EXE
        if exe.is_file():
            return exe
    python = Path(sys.executable)
    script = Path(__file__).resolve()
    if sys.platform == "win32":
        wrapper = runtime_dir() / "termora-askpass.cmd"
        if python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe")
        content = f'@"{python}" -I "{script}" %*\r\n'
    else:
        import shlex
        wrapper = runtime_dir() / "termora-askpass.sh"
        content = f"#!/bin/sh\nexec {shlex.quote(str(python))} -I {shlex.quote(str(script))} \"$@\"\n"
    if not wrapper.exists() or wrapper.read_text(encoding="utf-8", errors="replace") != content:
        wrapper.write_text(content, encoding="utf-8")
    if sys.platform != "win32":
        os.chmod(wrapper, 0o700)    # ssh executes it directly; only this user may read or run it
    return wrapper


if __name__ == "__main__":
    # When run with -I the project root is not on sys.path; keyring is in site-packages.
    sys.exit(main())

