"""OS-level sandbox capability detection and the Linux bubblewrap launcher.

What each platform really provides (shown in Plugin Store → plugin details → Sandbox):

**Linux, bubblewrap available** (``bwrap`` installed and unprivileged user namespaces working; verified with a
probe run at first use): the plugin host starts inside ``bwrap`` with new user/pid/ipc/uts/cgroup/network
namespaces:

* filesystem: an empty root with read-only system folders (``/usr``, ``/lib*``, ``/etc/ssl`` …), the Python
  runtime or the frozen Termora folder (read-only), the plugin's own folder (read-only), its data folder
  (read-write), a private ``/tmp``, plus only the folders the user granted through ``access_filesystem``.
  The home folder, ``~/.ssh``, the Termora database and the credential store are not visible.
* network: a private network namespace with no interfaces except loopback, unless ``access_network`` is
  granted. Termora talks to the plugin through a UNIX socket bind-mounted into the sandbox.
  ``open_public_tunnel`` alone does not give network: the plugin serves on a Unix socket in a second private
  folder (``ctx.tunnel.socket_path()``) and Termora forwards a 127.0.0.1 port to it
  (``app/plugins/tunnel_forwarder.py``).
* processes: ``--die-with-parent``, ``--new-session``, no capabilities, ``no_new_privs``.

**Linux without bubblewrap**: rlimits, ``no_new_privs`` and a parent-death signal only. Not a sandbox.

**Windows**: a Job Object (kill-on-close, one process, 512 MB, UI restrictions). That is lifecycle and resource
control, **not** a sandbox. Files and network are not restricted at the OS level. AppContainer was
evaluated: it would need ACL changes on the Python runtime, plugin and data folders, and a non-TCP IPC channel
(AppContainers cannot connect to loopback servers without an administrator exemption). It is not
implemented.

When no OS sandbox is available, Termora blocks unreviewed and community plugins by default (see
``app/services/plugin_store/store_service.py``). It never claims isolation it does not have.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("termora.plugins")

IS_WINDOWS = sys.platform == "win32"
DISABLE_ENV = "TERMORA_PLUGIN_SANDBOX"          # "off" disables bubblewrap (troubleshooting)
SANDBOX_SOCKET_DIR = "/run/termora-plugin"
SANDBOX_TUNNEL_DIR = "/run/termora-tunnel"          # the plugin's tunnel socket lives here (see tunnel_socket)
TUNNEL_SOCKET_NAME = "tunnel.sock"
TUNNEL_SOCKET_ENV = "TERMORA_TUNNEL_SOCKET"


@dataclass(frozen=True)
class SandboxCapability:
    platform: str
    mechanism: str                     # "bubblewrap", "job_object", "rlimits"
    filesystem_isolation: bool
    network_isolation: bool
    process_limits: bool
    details: tuple[str, ...] = field(default_factory=tuple)
    bwrap: str = ""

    @property
    def isolated(self) -> bool:
        """True only when files *and* network are restricted at the OS level."""
        return self.filesystem_isolation and self.network_isolation

    @property
    def summary(self) -> str:
        if self.isolated:
            return "OS sandbox active (bubblewrap): files and network are restricted"
        if self.mechanism == "job_object":
            return "No OS sandbox: Windows Job Object (process and memory limits only)"
        return "No OS sandbox: resource limits only"


_cached: SandboxCapability | None = None
_lock = threading.Lock()


def detect(force: bool = False) -> SandboxCapability:
    global _cached
    with _lock:
        if _cached is None or force:
            _cached = _detect()
        return _cached


def _detect() -> SandboxCapability:
    if IS_WINDOWS:
        return SandboxCapability(
            "windows", "job_object", False, False, True,
            (("Job Object: killed with Termora, cannot start other programs, 512 MB memory limit, no clipboard or "
             "desktop access."),
             "Files and network are NOT restricted: a plugin can read what your Windows account can read.",
             "AppContainer isolation is not implemented in this version."))
    base = ("rlimits: 1 GB address space, no core dumps, no_new_privs, killed with Termora.",)
    if os.environ.get(DISABLE_ENV, "").lower() in ("off", "0", "false"):
        return SandboxCapability("linux", "rlimits", False, False, True,
                                 base + (f"bubblewrap disabled by {DISABLE_ENV}.",))
    bwrap = shutil.which("bwrap") or ("/usr/bin/bwrap" if Path("/usr/bin/bwrap").exists() else "")
    if not bwrap:
        return SandboxCapability("linux", "rlimits", False, False, True,
                                 base + (("bubblewrap (bwrap) is not installed: install the 'bubblewrap' package to "
                                         "sandbox plugins."),))
    ok, why = probe(bwrap)
    if not ok:
        return SandboxCapability("linux", "rlimits", False, False, True,
                                 base + (f"bubblewrap is installed but cannot create a sandbox here: {why}",))
    return SandboxCapability(
        "linux", "bubblewrap", True, True, True,
        ("bubblewrap: private filesystem view, no network unless granted, separate PID/IPC namespaces.",
         "Visible: system libraries (read-only), the plugin (read-only), its data folder, granted folders."),
        bwrap)


def probe(bwrap: str) -> tuple[bool, str]:
    """Start ``/bin/true`` (or ``/usr/bin/true``) in the same kind of sandbox the plugins get."""
    true = "/usr/bin/true" if Path("/usr/bin/true").exists() else "/bin/true"
    cmd = [bwrap, "--die-with-parent", "--unshare-all", *_system_binds(False), "--proc", "/proc", "--dev", "/dev",
           "--", true]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    if r.returncode != 0:
        return False, (r.stderr or f"exit code {r.returncode}").strip()[:300]
    return True, ""


def _system_binds(network: bool) -> list[str]:
    args: list[str] = []
    paths = ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32", "/etc/alternatives",
             "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/ssl", "/etc/ca-certificates",
             "/etc/pki", "/etc/localtime", "/etc/passwd", "/etc/group"]
    if network:
        paths += ["/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf", "/etc/gai.conf", "/run/systemd/resolve"]
    for p in paths:
        if os.path.islink(p):
            args += ["--symlink", os.readlink(p), p]
        elif os.path.exists(p):
            args += ["--ro-bind", p, p]
    return args


# ------------------------------------------------------------------------------------------- folders
def known_folder(root: str) -> Path | None:
    home = Path.home()
    names = {"$HOME": "", "$DOCUMENTS": "DOCUMENTS", "$DOWNLOADS": "DOWNLOAD", "$DESKTOP": "DESKTOP",
             "$PICTURES": "PICTURES"}
    if root not in names:
        return None
    if root == "$HOME":
        return home
    if not IS_WINDOWS and shutil.which("xdg-user-dir"):
        try:
            out = subprocess.run(["xdg-user-dir", names[root]], capture_output=True, text=True, timeout=3,
                                 check=False).stdout
            if out.strip() and Path(out.strip()) != home:
                return Path(out.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    fallback = {"$DOCUMENTS": "Documents", "$DOWNLOADS": "Downloads", "$DESKTOP": "Desktop",
                "$PICTURES": "Pictures"}[root]
    return home / fallback


def resolve_path(spec: str) -> Path | None:
    """``$DOCUMENTS/Reports`` → an absolute path (None when the root is unknown)."""
    root, _, rest = spec.partition("/")
    base = known_folder(root)
    if base is None:
        return None
    return base.joinpath(*[x for x in rest.split("/") if x]) if rest else base


def describe_paths(paths: list[dict]) -> list[str]:
    out = []
    for p in paths:
        real = resolve_path(p["path"])
        mode = "read and write" if p.get("access") == "read_write" else "read only"
        out.append(f"{p['path']} ({mode})" + (f" → {real}" if real else ""))
    return out


# ------------------------------------------------------------------------------------------- launch plan
@dataclass
class SandboxPlan:
    """How to launch one plugin process. ``wrap`` is None when no OS sandbox is used."""
    capability: SandboxCapability
    active: bool
    socket_dir: Path | None = None
    fs_paths: list[tuple[Path, bool]] = field(default_factory=list)   # (path, writable)
    network: bool = False
    # open_public_tunnel without access_network in an active sandbox: the plugin serves on a Unix socket in
    # tunnel_dir (kept while the process runs, removed by cleanup_tunnel) and Termora forwards to it.
    tunnel_socket: bool = False
    tunnel_dir: Path | None = None

    @property
    def tunnel_socket_host(self) -> str:
        return str(self.tunnel_dir / TUNNEL_SOCKET_NAME) if self.tunnel_dir else ""

    @property
    def tunnel_socket_child(self) -> str:
        return f"{SANDBOX_TUNNEL_DIR}/{TUNNEL_SOCKET_NAME}" if self.tunnel_dir else ""

    @property
    def socket_path_host(self) -> str:
        return str(self.socket_dir / "ipc.sock") if self.socket_dir else ""

    @property
    def socket_path_child(self) -> str:
        return f"{SANDBOX_SOCKET_DIR}/ipc.sock" if self.socket_dir else ""

    @property
    def label(self) -> str:
        return "bubblewrap" if self.active else self.capability.mechanism

    def prepare(self) -> None:
        if self.active and self.socket_dir is None:
            base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
            self.socket_dir = Path(tempfile.mkdtemp(prefix="termora-plugin-", dir=base))
            os.chmod(self.socket_dir, 0o700)
        if self.active and self.tunnel_socket and self.tunnel_dir is None:
            base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
            self.tunnel_dir = Path(tempfile.mkdtemp(prefix="termora-tunnel-", dir=base))
            os.chmod(self.tunnel_dir, 0o700)

    def cleanup(self) -> None:
        if self.socket_dir is not None:
            shutil.rmtree(self.socket_dir, ignore_errors=True)
            self.socket_dir = None

    def cleanup_tunnel(self) -> None:
        """Remove the tunnel socket folder (when the plugin process is gone)."""
        if self.tunnel_dir is not None:
            shutil.rmtree(self.tunnel_dir, ignore_errors=True)
            self.tunnel_dir = None

    def wrap(self, host_cmd: list[str], plugin_dir: Path, data_dir: Path) -> list[str]:
        if not self.active:
            return host_cmd
        cap = self.capability
        args = [cap.bwrap, "--die-with-parent", "--new-session", "--unshare-all"]
        if self.network:
            args.append("--share-net")
        args += ["--cap-drop", "ALL"]
        args += _system_binds(self.network)
        for p in _runtime_paths(host_cmd):
            args += ["--ro-bind", p, p]
        args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/run"]
        args += ["--ro-bind", str(plugin_dir), str(plugin_dir)]
        args += ["--bind", str(data_dir), str(data_dir)]
        args += ["--bind", str(self.socket_dir), SANDBOX_SOCKET_DIR]
        if self.tunnel_socket and self.tunnel_dir is not None:
            args += ["--bind", str(self.tunnel_dir), SANDBOX_TUNNEL_DIR]
        for path, writable in self.fs_paths:
            if path.exists():
                args += ["--bind" if writable else "--ro-bind", str(path), str(path)]
        args += ["--setenv", "HOME", str(data_dir), "--setenv", "TMPDIR", "/tmp", "--chdir", str(data_dir), "--"]
        return args + host_cmd


def _runtime_paths(host_cmd: list[str]) -> list[str]:
    """Folders the plugin host itself needs (read-only): the Python installation or the frozen app folder,
    and the source tree that holds plugin_host_main.py / app/plugins (source runs)."""
    import config
    out: set[str] = set()
    if config.IS_FROZEN:
        out.add(str(Path(sys.executable).resolve().parent))
    else:
        for p in (sys.base_prefix, sys.prefix, sys.exec_prefix):
            out.add(str(Path(p).resolve()))
        out.add(str(Path(host_cmd[0]).resolve().parent))
        out.add(str(Path(config.app_base_dir()).resolve()))
    system = ("/usr", "/bin", "/lib", "/lib64", "/sbin")
    return sorted(p for p in out if p and p != "/" and not any(p == s or p.startswith(s + "/") for s in system))


def make_plan(capability: SandboxCapability, *, enabled: bool, granted: set[str],
              fs_requests: list[dict]) -> SandboxPlan:
    active = enabled and capability.isolated
    fs: list[tuple[Path, bool]] = []
    if active and "access_filesystem" in granted:
        for req in fs_requests:
            real = resolve_path(req["path"])
            if real is not None:
                fs.append((real, req.get("access") == "read_write"))
    # Only access_network gives network. open_public_tunnel alone, in the sandbox, means "serve on a Unix
    # socket, Termora forwards to it" (tunnel_forwarder.py), so the plugin can only publish what it serves
    # itself. With access_network (or without an active sandbox) the port-owner check is used instead and the
    # approval dialog says Termora cannot fully check what goes online.
    network = "access_network" in granted
    tunnel_socket = active and "open_public_tunnel" in granted and not network
    return SandboxPlan(capability, active, fs_paths=fs, network=network, tunnel_socket=tunnel_socket)
