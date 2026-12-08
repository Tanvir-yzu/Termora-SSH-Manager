"""SSH key management via ssh-keygen / ssh-add.

Private key *contents* are never read into memory by this module (except to
detect whether a file looks like a private key by its header line) and are
never logged. Passphrases are delivered to OpenSSH through a ConPTY prompt
exchange instead of command-line arguments, so they do not appear in process
listings.
"""
from __future__ import annotations

import getpass
import logging
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.core import process
from app.core.errors import AppError, ValidationError
from app.core.openssh import OpenSSHInstallation
from app.models.models import SSHKey
from config import default_ssh_dir

log = logging.getLogger(__name__)

_FP_RE = re.compile(r"^(\d+)\s+(\S+)\s+(.*?)\s*\(([A-Z0-9-]+)\)\s*$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_PRIVATE_HEADERS = ("-----BEGIN OPENSSH PRIVATE KEY-----", "-----BEGIN RSA PRIVATE KEY-----",
                    "-----BEGIN EC PRIVATE KEY-----", "-----BEGIN DSA PRIVATE KEY-----",
                    "-----BEGIN PRIVATE KEY-----", "-----BEGIN ENCRYPTED PRIVATE KEY-----")

AGENT_RUNNING = "running"
AGENT_NO_KEYS = "empty"
AGENT_UNAVAILABLE = "unavailable"


@dataclass
class KeyInfo:
    bits: int
    fingerprint: str
    comment: str
    key_type: str


@dataclass
class AgentStatus:
    state: str
    fingerprints: list[str]
    message: str = ""


def looks_like_private_key(path: Path) -> bool:
    try:
        with open(path, "r", encoding="ascii", errors="ignore") as f:
            first = f.readline().strip()
    except OSError:
        return False
    return first in _PRIVATE_HEADERS


def run_with_prompts(args: list[str], answers: list[tuple[str, str]], timeout: float = 60) -> tuple[int, str]:
    """Run a program in a ConPTY, answering prompts matched by regex (case-insensitive).

    Each (pattern, answer) pair may be used repeatedly. Output is returned with
    the answers never echoed (ssh-keygen/ssh-add do not echo passphrases).
    """
    from app.terminal.ptyproc import PtyProcess

    proc = PtyProcess.spawn(args, dimensions=(24, 200), env=process.build_env())
    buf = ""
    output = ""
    done = threading.Event()
    lock = threading.Lock()

    def reader() -> None:
        nonlocal buf, output
        while True:
            try:
                data = proc.read(4096)
            except Exception:
                break
            with lock:
                buf += data
                output += data
        done.set()

    threading.Thread(target=reader, daemon=True).start()
    deadline = time.monotonic() + timeout
    compiled = [(re.compile(p, re.I), a) for p, a in answers]
    while not done.wait(0.05):
        if time.monotonic() > deadline:
            proc.terminate(force=True)
            raise AppError("The OpenSSH tool did not finish in time.")
        with lock:
            pending = buf
        for rx, ans in compiled:
            if rx.search(pending):
                with lock:
                    buf = ""
                proc.write(ans + "\r")
                break
    end = time.monotonic() + 5
    while proc.isalive() and time.monotonic() < end:
        time.sleep(0.05)
    code = proc.exitstatus if proc.exitstatus is not None else 1
    return code, output


class KeyService:
    def __init__(self, openssh: OpenSSHInstallation, keys_dir: Path | None = None):
        self.openssh = openssh
        self.keys_dir = keys_dir or default_ssh_dir()

    # -- inspection ---------------------------------------------------------------
    def key_info(self, path: str | Path) -> KeyInfo:
        """Fingerprint via the public key (avoids needing the passphrase)."""
        p = Path(path)
        pub = p if p.suffix == ".pub" else p.with_name(p.name + ".pub")
        target = pub if pub.is_file() else p
        r = process.run([self.openssh.path("ssh-keygen"), "-l", "-f", str(target)], timeout=15)
        m = _FP_RE.match(r.stdout.strip().splitlines()[0]) if r.ok and r.stdout.strip() else None
        if not m:
            raise AppError(f"Could not read key fingerprint for {p.name}.", detail=r.stderr)
        return KeyInfo(bits=int(m.group(1)), fingerprint=m.group(2), comment=m.group(3), key_type=m.group(4))

    def read_public_key(self, key: SSHKey) -> str:
        pub = Path(key.public_key_path or key.private_key_path + ".pub")
        if not pub.is_file():
            raise AppError("The public key file (.pub) for this key was not found.")
        text = pub.read_text(encoding="utf-8", errors="replace").strip()
        if "PRIVATE KEY" in text:
            raise AppError("Refusing to display: file is not a public key.")
        return text

    def is_encrypted(self, path: str | Path) -> bool:
        """Probe for a passphrase without revealing anything: ``ssh-keygen -y -P ""``."""
        r = process.run([self.openssh.path("ssh-keygen"), "-y", "-P", "", "-f", str(path)], timeout=15)
        return r.returncode != 0

    def build_model(self, path: str | Path, name: str | None = None) -> SSHKey:
        p = Path(path).resolve()
        info = self.key_info(p)
        pub = p.with_name(p.name + ".pub")
        return SSHKey(name=name or p.name, private_key_path=str(p), key_type=info.key_type, bits=info.bits,
                      public_key_path=str(pub) if pub.is_file() else None, fingerprint=info.fingerprint,
                      comment=info.comment, has_passphrase=self.is_encrypted(p))

    def discover(self, directory: Path | None = None) -> list[Path]:
        d = directory or self.keys_dir
        if not d.is_dir():
            return []
        found = []
        for f in sorted(d.iterdir()):
            if f.is_file() and f.suffix not in (".pub", ".old", ".bak") and f.name not in ("known_hosts", "config", "authorized_keys"):
                if looks_like_private_key(f):
                    found.append(f)
        return found

    # -- generation / import / export --------------------------------------------------
    def generate(self, key_type: str, filename: str, comment: str = "", passphrase: str = "",
                 directory: Path | None = None) -> Path:
        if key_type not in ("ed25519", "rsa"):
            raise ValidationError("Key type must be Ed25519 or RSA.")
        if not _SAFE_NAME.match(filename):
            raise ValidationError("File name may contain only letters, digits, '.', '_' and '-'.")
        if comment and (len(comment) > 200 or any(ord(c) < 32 for c in comment)):
            raise ValidationError("Comment is invalid.")
        d = directory or self.keys_dir
        d.mkdir(parents=True, exist_ok=True)
        target = d / filename
        if target.exists() or target.with_name(filename + ".pub").exists():
            raise ValidationError(f"A key named '{filename}' already exists in {d}.")
        args = [self.openssh.path("ssh-keygen"), "-q", "-t", key_type, "-f", str(target), "-C", comment]
        if key_type == "rsa":
            args += ["-b", "4096"]
        if not passphrase:
            r = process.run(args + ["-N", ""], timeout=120)
            if not r.ok:
                raise AppError("ssh-keygen failed to generate the key.", detail=r.stderr)
        else:
            code, out = run_with_prompts(args, [(r"enter passphrase|enter same passphrase", passphrase)], timeout=120)
            if code != 0 or not target.exists():
                raise AppError("ssh-keygen failed to generate the key.", detail=out[-500:])
        secure_private_key(target)
        log.info("Generated %s key %s", key_type, target)
        return target

    def import_key(self, source: str | Path, copy_into_ssh_dir: bool = True) -> Path:
        src = Path(source).resolve()
        if not src.is_file():
            raise ValidationError("Selected file does not exist.")
        if not looks_like_private_key(src):
            raise ValidationError("The selected file is not an OpenSSH/PEM private key.")
        if not copy_into_ssh_dir or src.parent == self.keys_dir.resolve():
            return src
        self.keys_dir.mkdir(parents=True, exist_ok=True)
        dst = self.keys_dir / src.name
        if dst.exists():
            raise ValidationError(f"A file named {src.name} already exists in {self.keys_dir}.")
        shutil.copyfile(src, dst)
        secure_private_key(dst)
        pub = src.with_name(src.name + ".pub")
        if pub.is_file():
            shutil.copyfile(pub, dst.with_name(dst.name + ".pub"))
        return dst

    def derive_public_key(self, key: SSHKey, passphrase: str = "") -> Path:
        """Create the missing .pub file next to a private key."""
        pub = Path(key.private_key_path + ".pub")
        if passphrase:
            code, out = run_with_prompts([self.openssh.path("ssh-keygen"), "-y", "-f", key.private_key_path],
                                         [(r"passphrase", passphrase)])
            lines = [ln.strip() for ln in out.splitlines() if ln.strip().startswith(("ssh-", "ecdsa-", "sk-"))]
            if code != 0 or not lines:
                raise AppError("Could not derive the public key (wrong passphrase?).")
            text = lines[-1]
        else:
            r = process.run([self.openssh.path("ssh-keygen"), "-y", "-P", "", "-f", key.private_key_path], timeout=15)
            if not r.ok:
                raise AppError("Could not derive the public key; the key may require a passphrase.")
            text = r.stdout.strip()
        pub.write_text(text + "\n", encoding="utf-8")
        return pub

    def export_public_key(self, key: SSHKey, destination: str | Path) -> Path:
        dest = Path(destination)
        dest.write_text(self.read_public_key(key) + "\n", encoding="utf-8")
        return dest

    # -- agent ------------------------------------------------------------------------------
    def agent_status(self) -> AgentStatus:
        try:
            r = process.run([self.openssh.path("ssh-add"), "-l"], timeout=10)
        except AppError as e:
            return AgentStatus(AGENT_UNAVAILABLE, [], e.user_message)
        if r.returncode == 0:
            fps = [ln.split()[1] for ln in r.stdout.splitlines() if len(ln.split()) > 1]
            return AgentStatus(AGENT_RUNNING, fps, f"{len(fps)} key(s) loaded")
        if r.returncode == 1:
            return AgentStatus(AGENT_NO_KEYS, [], "Agent running, no keys loaded")
        return AgentStatus(AGENT_UNAVAILABLE, [],
                           "The OpenSSH Authentication Agent service is not running.")

    def agent_add(self, key: SSHKey, passphrase: str = "") -> None:
        args = [self.openssh.path("ssh-add"), key.private_key_path]
        if key.has_passphrase or passphrase:
            code, out = run_with_prompts(args, [(r"enter passphrase", passphrase)], timeout=30)
            if code != 0:
                raise AppError("ssh-add failed. Check the passphrase and that the agent is running.",
                               detail=out[-300:])
        else:
            r = process.run(args, timeout=30)
            if not r.ok:
                raise AppError("ssh-add failed. Is the ssh-agent service running?", detail=r.stderr)

    def agent_remove(self, key: SSHKey) -> None:
        target = key.public_key_path or key.private_key_path
        r = process.run([self.openssh.path("ssh-add"), "-d", target], timeout=15)
        if not r.ok:
            raise AppError("ssh-add -d failed. The key may not be loaded.", detail=r.stderr)

    @staticmethod
    def start_agent_elevated() -> None:
        """Ask Windows (UAC) to enable and start the ssh-agent service. Fixed command, no user input."""
        import sys
        if sys.platform != "win32":
            raise AppError("ssh-agent is not running.",
                           detail="Your desktop session normally starts it. Otherwise run:\n\n"
                                  "    eval \"$(ssh-agent -s)\"\n\nin your shell profile, then restart Termora.")
        import ctypes

        ps = ("Set-Service -Name ssh-agent -StartupType Manual; Start-Service ssh-agent")
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe",
                                                 f'-NoProfile -WindowStyle Hidden -Command "{ps}"', None, 0)
        if rc <= 32:
            raise AppError("Could not request administrator rights to start the ssh-agent service.")


def secure_private_key(path: Path) -> None:
    """Restrict a private key file to the current user (OpenSSH refuses keys others can read)."""
    import sys
    if sys.platform != "win32":
        try:
            path.chmod(0o600)
        except OSError as e:
            log.warning("Could not restrict permissions on %s: %s", path, e)
        return
    user = getpass.getuser()
    r = process.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"], timeout=15)
    if not r.ok:
        log.warning("Could not restrict permissions on %s: %s", path, r.stderr.strip())
