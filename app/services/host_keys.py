"""known_hosts management: lookup, scanning, fingerprint display and trust.

Host keys are only ever added after the user has seen and confirmed the
fingerprint (see HostKeyDialog), mirroring OpenSSH's own ``ask`` behaviour.
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.core import process
from app.core.errors import SSHError
from app.core.openssh import OpenSSHInstallation, option_path
from app.repositories.repositories import SettingsRepository
from app.security.validation import validate_host, validate_port
from config import default_ssh_dir, runtime_dir

log = logging.getLogger(__name__)

_KEY_LINE = re.compile(r"^(\S+)\s+(ssh-[a-z0-9-]+|ecdsa-sha2-\S+|sk-\S+)\s+([A-Za-z0-9+/=]+)\s*$")
_FP_LINE = re.compile(r"^(\d+)\s+(\S+)\s+.*\(([A-Z0-9-]+)\)\s*$")


@dataclass
class HostKeyInfo:
    line: str
    key_type: str
    fingerprint: str
    bits: int | None = None


def host_pattern(host: str, port: int) -> str:
    return host if int(port) == 22 else f"[{host}]:{int(port)}"


class HostKeyService:
    def __init__(self, openssh: OpenSSHInstallation, settings: SettingsRepository):
        self.openssh = openssh
        self.settings = settings

    def known_hosts_path(self) -> Path:
        custom = (self.settings.get("known_hosts_file") or "").strip()
        return Path(custom) if custom else default_ssh_dir() / "known_hosts"

    def is_known(self, host: str, port: int) -> bool:
        validate_host(host)
        validate_port(port)
        kh = self.known_hosts_path()
        if not kh.is_file():
            return False
        r = process.run([self.openssh.path("ssh-keygen"), "-F", host_pattern(host, port), "-f", str(kh)],
                        timeout=15)
        return r.returncode == 0 and bool(r.stdout.strip())

    def scan(self, host: str, port: int, timeout: int = 10) -> list[HostKeyInfo]:
        validate_host(host)
        validate_port(port)
        lines: list[str] = []
        err_text = ""
        if "ssh-keyscan" in self.openssh.tools:
            r = process.run([self.openssh.path("ssh-keyscan"), "-T", str(int(timeout)), "-p", str(int(port)),
                             "-t", "ed25519,ecdsa,rsa", host], timeout=timeout + 10)
            lines = [ln.strip() for ln in r.stdout.splitlines() if _KEY_LINE.match(ln.strip())]
            err_text = r.stderr
        if not lines:
            # Windows ssh-keyscan 9.5 offers KEX methods it cannot complete (e.g. sntrup761)
            # and fails against current servers; fall back to ssh.exe's own handshake.
            lines, err2 = self.fetch_via_ssh(host, port, timeout)
            err_text = err_text + "\n" + err2
        if not lines:
            err = [ln for ln in err_text.strip().splitlines() if ln.strip()]
            raise SSHError(f"Could not retrieve host keys from {host}:{port}." + (f" {err[-1]}" if err else ""),
                           SSHError.UNREACHABLE)
        return self.fingerprints(lines)

    def fetch_via_ssh(self, host: str, port: int, timeout: int = 10) -> tuple[list[str], str]:
        """Obtain the negotiated host key with ssh.exe into a throw-away known_hosts file.

        Authentication is restricted to non-interactive keyboard-interactive under BatchMode,
        so no credentials or keys are offered; ssh stops right after key exchange.
        """
        tmpdir = tempfile.mkdtemp(prefix="hk_", dir=runtime_dir())
        kh = Path(tmpdir) / "known_hosts"
        try:
            r = process.run([
                self.openssh.path("ssh"), "-T", "-p", str(int(port)),
                "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(timeout)}",
                "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={option_path(kh)}",
                "-o", "GlobalKnownHostsFile=NUL", "-o", "HashKnownHosts=no", "-o", "UpdateHostKeys=no",
                "-o", "PreferredAuthentications=keyboard-interactive", "-o", "PubkeyAuthentication=no",
                "-o", "PasswordAuthentication=no", "-o", "IdentityAgent=none",
                "-l", "osm-hostkey-probe", host, "true"], timeout=timeout + 15)
            text = kh.read_text(encoding="utf-8", errors="replace") if kh.exists() else ""
            return [ln.strip() for ln in text.splitlines() if _KEY_LINE.match(ln.strip())], r.stderr
        finally:
            for f in Path(tmpdir).glob("*"):
                try:
                    f.unlink()
                except OSError:
                    pass
            try:
                os.rmdir(tmpdir)
            except OSError:
                pass

    def fingerprints(self, lines: list[str]) -> list[HostKeyInfo]:
        fd, tmp = tempfile.mkstemp(prefix="hk_", suffix=".pub", dir=runtime_dir())
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            r = process.run([self.openssh.path("ssh-keygen"), "-l", "-f", tmp], timeout=15)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        infos: list[HostKeyInfo] = []
        fps = [m for m in (_FP_LINE.match(ln.strip()) for ln in r.stdout.splitlines()) if m]
        for line, m in zip(lines, fps):
            infos.append(HostKeyInfo(line=line, key_type=m.group(3), fingerprint=m.group(2), bits=int(m.group(1))))
        if len(infos) != len(lines):
            raise SSHError("Could not compute host key fingerprints.", detail=r.stderr)
        return infos

    def trust(self, keys: list[HostKeyInfo]) -> Path:
        kh = self.known_hosts_path()
        kh.parent.mkdir(parents=True, exist_ok=True)
        existing = kh.read_text(encoding="utf-8", errors="replace") if kh.exists() else ""
        with open(kh, "a", encoding="utf-8", newline="\n") as f:
            if existing and not existing.endswith("\n"):
                f.write("\n")
            for k in keys:
                if k.line not in existing:
                    f.write(k.line + "\n")
        log.info("Added %d host key(s) to %s", len(keys), kh)
        return kh

    def remove(self, host: str, port: int) -> bool:
        validate_host(host)
        kh = self.known_hosts_path()
        if not kh.is_file():
            return False
        r = process.run([self.openssh.path("ssh-keygen"), "-R", host_pattern(host, port), "-f", str(kh)],
                        timeout=15)
        return r.returncode == 0
