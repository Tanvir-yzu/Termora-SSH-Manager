"""Detection of the native OpenSSH client binaries on Windows."""
from __future__ import annotations

import logging
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from app.core import process
from app.core.errors import OpenSSHNotFoundError

log = logging.getLogger(__name__)

TOOLS = ("ssh", "sftp", "scp", "ssh-keygen", "ssh-add", "ssh-keyscan", "ssh-agent")
REQUIRED = ("ssh", "sftp", "ssh-keygen")

EXE_SUFFIX = ".exe" if sys.platform == "win32" else ""


def option_path(path: str | os.PathLike) -> str:
    """A file path for an ``-o Name=value`` option, quoted for ssh's option parser.

    ssh splits unquoted option values on whitespace (``UserKnownHostsFile`` even accepts a list), so
    ``C:\\Users\\John Smith\\known_hosts`` would become two files and host-key checks would fail.
    """
    s = str(path)
    if '"' in s or "\n" in s or "\r" in s:
        raise ValueError(f"Unsupported character in file path: {s!r}")
    return f'"{s}"'

WINDOWS_INSTALL_GUIDANCE = (
    "The Windows OpenSSH Client was not found.\n\n"
    "Install it from Settings > System > Optional features > Add a feature > \"OpenSSH Client\",\n"
    "or run this in an elevated PowerShell:\n\n"
    "    Add-WindowsCapability -Online -Name OpenSSH.Client~~~~0.0.1.0\n\n"
    "Alternatively install Win32-OpenSSH from https://github.com/PowerShell/Win32-OpenSSH/releases\n"
    "and set its folder under Settings > OpenSSH."
)
LINUX_INSTALL_GUIDANCE = (
    "The OpenSSH client was not found.\n\n"
    "Install it with your package manager, for example:\n\n"
    "    sudo apt install openssh-client        (Debian, Ubuntu, Mint)\n"
    "    sudo dnf install openssh-clients       (Fedora, RHEL)\n"
    "    sudo pacman -S openssh                 (Arch)\n\n"
    "or set its folder under Settings > OpenSSH."
)
INSTALL_GUIDANCE = WINDOWS_INSTALL_GUIDANCE if sys.platform == "win32" else LINUX_INSTALL_GUIDANCE


@dataclass
class OpenSSHInstallation:
    directory: Path | None = None
    tools: dict[str, Path] = field(default_factory=dict)
    version: str = ""

    @property
    def available(self) -> bool:
        return all(t in self.tools for t in REQUIRED)

    def path(self, tool: str) -> str:
        p = self.tools.get(tool)
        if p is None:
            raise OpenSSHNotFoundError(f"OpenSSH tool '{tool}{EXE_SUFFIX}' was not found.", detail=INSTALL_GUIDANCE)
        return str(p)

    @property
    def missing(self) -> list[str]:
        return [t for t in TOOLS if t not in self.tools]


def candidate_dirs(custom_dir: str | None = None) -> list[Path]:
    dirs: list[Path] = []
    if custom_dir:
        dirs.append(Path(custom_dir))
    if sys.platform != "win32":
        return dirs + [Path("/usr/bin"), Path("/usr/local/bin"), Path("/opt/homebrew/bin"), Path("/bin")]
    windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    # Sysnative lets a 32-bit process reach the real System32 on 64-bit Windows.
    dirs.append(windir / "Sysnative" / "OpenSSH")
    dirs.append(windir / "System32" / "OpenSSH")
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    dirs.append(pf / "OpenSSH")
    dirs.append(pf / "OpenSSH-Win64")
    return dirs


def _scan_dir(d: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for tool in TOOLS:
        exe = d / f"{tool}{EXE_SUFFIX}"
        if exe.is_file():
            found[tool] = exe
    return found


def detect(custom_dir: str | None = None, probe_version: bool = True) -> OpenSSHInstallation:
    """Locate the OpenSSH suite. The first directory containing ssh.exe wins,
    so that all tools come from the same, consistent installation."""
    for d in candidate_dirs(custom_dir):
        tools = _scan_dir(d)
        if "ssh" in tools:
            inst = OpenSSHInstallation(directory=d, tools=tools)
            break
    else:
        # Fall back to PATH, but skip MSYS/Git builds which cannot talk to the
        # Windows ssh-agent and use POSIX paths.
        inst = OpenSSHInstallation()
        for tool in TOOLS:
            w = shutil.which(tool)
            if w and (sys.platform != "win32" or ("\\git\\" not in w.lower() and "/git/" not in w.lower())):
                inst.tools[tool] = Path(w)
        if "ssh" in inst.tools:
            inst.directory = inst.tools["ssh"].parent
    if probe_version and "ssh" in inst.tools:
        inst.version = ssh_version(str(inst.tools["ssh"]))
    log.info("OpenSSH detected: dir=%s version=%s missing=%s", inst.directory, inst.version, inst.missing)
    return inst


def ssh_version(ssh_exe: str) -> str:
    try:
        r = process.run([ssh_exe, "-V"], timeout=10)
    except OSError:
        return ""
    text = (r.stderr or r.stdout).strip()
    m = re.search(r"OpenSSH[^\s,]*", text)
    return m.group(0) if m else text.splitlines()[0] if text else ""
