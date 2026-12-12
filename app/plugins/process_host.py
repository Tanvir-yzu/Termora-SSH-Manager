"""PluginProcessHost: start a plugin in its own OS process with best-effort OS restrictions.

* The child is ``termora-plugin-host`` (frozen) or ``python -I -B plugin_host_main.py`` (source). It gets a
  minimal, scrubbed environment: no SSH_ASKPASS / OSM_* variables, no API keys, no Python path overrides.
* Windows: the process goes into its own Job Object — killed when Termora exits, no child processes,
  512 MB memory cap, and UI limits (no clipboard access, desktop switching, system settings, global
  atoms or other processes' window handles).
* Linux: ``RLIMIT_AS`` 1 GB, no core dumps, ``PR_SET_NO_NEW_PRIVS`` and ``PR_SET_PDEATHSIG`` (dies with
  Termora).

These restrictions reduce what a misbehaving plugin can do; they are **not** a complete sandbox: the plugin
runs as the same OS user and can read that user's files. Only install plugins you trust.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("termora.plugins")

IS_WINDOWS = sys.platform == "win32"
MEMORY_LIMIT = 512 * 1024 * 1024
_KEEP_ENV = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "HOME", "USERPROFILE",
             "LOCALAPPDATA", "APPDATA", "COMPUTERNAME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}


def host_command() -> list[str]:
    """How to start the plugin host (frozen executable or the source entry point)."""
    import config
    if config.IS_FROZEN:
        exe = Path(sys.executable).with_name("termora-plugin-host" + (".exe" if IS_WINDOWS else ""))
        return [str(exe)]
    # A venv's python.exe on Windows is a launcher that starts the real interpreter as a second process,
    # which the one-process Job Object limit would block; the host only needs the standard library and
    # app/plugins, so the base interpreter in isolated mode (-I: no user site, no PYTHONPATH) is used.
    python = getattr(sys, "_base_executable", "") or sys.executable
    return [python, "-I", "-B", str(Path(config.app_base_dir()) / "plugin_host_main.py")]


def child_environment(extra: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in _KEEP_ENV}
    system = os.environ.get("SystemRoot", r"C:\Windows")
    env["PATH"] = os.pathsep.join([str(Path(system) / "System32"), system] if IS_WINDOWS else ["/usr/bin", "/bin"])
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra)
    return env


# ------------------------------------------------------------------------------------------------ Windows job
def _windows_job():
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes",
                                                     "OtherBytes")]

    class BASIC_LIMIT(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class EXTENDED_LIMIT(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BASIC_LIMIT), ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class UI_LIMIT(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

    k32.CreateJobObjectW.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise OSError("CreateJobObject failed")
    info = EXTENDED_LIMIT()
    KILL_ON_CLOSE, ACTIVE_PROCESS, PROCESS_MEMORY, DIE_ON_EXCEPTION = 0x2000, 0x8, 0x100, 0x400
    info.BasicLimitInformation.LimitFlags = KILL_ON_CLOSE | ACTIVE_PROCESS | PROCESS_MEMORY | DIE_ON_EXCEPTION
    info.BasicLimitInformation.ActiveProcessLimit = 1          # the plugin cannot start other programs
    info.ProcessMemoryLimit = MEMORY_LIMIT
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):   # Extended
        raise OSError("SetInformationJobObject (limits) failed")
    ui = UI_LIMIT()
    # HANDLES | READCLIPBOARD | WRITECLIPBOARD | SYSTEMPARAMETERS | DISPLAYSETTINGS | GLOBALATOMS | DESKTOP | EXIT
    ui.UIRestrictionsClass = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x20 | 0x40 | 0x80
    k32.SetInformationJobObject(job, 4, ctypes.byref(ui), ctypes.sizeof(ui))               # BasicUIRestrictions
    return job


def _assign(job, pid: int) -> None:
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x0100 | 0x0001, False, pid)      # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    if not h:
        raise OSError("OpenProcess failed")
    try:
        if not k32.AssignProcessToJobObject(job, h):
            raise OSError("AssignProcessToJobObject failed")
    finally:
        k32.CloseHandle(h)


def _close_handle(h) -> None:
    if h:
        import ctypes
        ctypes.windll.kernel32.CloseHandle(h)


# ------------------------------------------------------------------------------------------------ Linux
def _linux_preexec() -> None:   # pragma: no cover - runs in the forked child on Linux
    import ctypes
    import resource
    import signal
    try:
        resource.setrlimit(resource.RLIMIT_AS, (2 * MEMORY_LIMIT, 2 * MEMORY_LIMIT))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ValueError, OSError):
        pass
    libc = ctypes.CDLL(None, use_errno=True)
    PR_SET_PDEATHSIG, PR_SET_NO_NEW_PRIVS = 1, 38
    libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
    libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)


def _linux_preexec_sandboxed() -> None:   # pragma: no cover - runs in the forked child on Linux
    """For a bubblewrap launch: bwrap sets no_new_privs for the sandboxed process itself (and a setuid bwrap
    would refuse to start with it already set); the rlimits and parent-death signal stay."""
    import ctypes
    import resource
    import signal
    try:
        resource.setrlimit(resource.RLIMIT_AS, (2 * MEMORY_LIMIT, 2 * MEMORY_LIMIT))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ValueError, OSError):
        pass
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0)


# ------------------------------------------------------------------------------------------------ process
class PluginProcess:
    def __init__(self, plugin_id: str, folder: Path, entry: str, data_dir: Path, port: int, token: str,
                 network_allowed: bool, on_output: Callable[[str, str], None], sandbox=None):
        self.plugin_id = plugin_id
        self.proc: subprocess.Popen | None = None
        self.job = None
        self.restricted = False
        self.sandbox = sandbox                    # app.plugins.sandbox.SandboxPlan or None
        self._on_output = on_output
        self._args = (folder, entry, data_dir, port, token, network_allowed)

    @property
    def sandboxed(self) -> bool:
        return bool(self.sandbox is not None and self.sandbox.active)

    def start(self) -> None:
        folder, entry, data_dir, port, token, network = self._args
        data_dir.mkdir(parents=True, exist_ok=True)
        env = child_environment({
            "TERMORA_PLUGIN_ID": self.plugin_id, "TERMORA_PLUGIN_DIR": str(folder),
            "TERMORA_PLUGIN_ENTRY": entry, "TERMORA_PLUGIN_DATA": str(data_dir),
            "TERMORA_PLUGIN_PORT": str(port), "TERMORA_PLUGIN_TOKEN": token,
            "TERMORA_PLUGIN_NETWORK": "1" if network else "0",
        })
        cmd = host_command()
        if self.sandboxed:
            env["TERMORA_PLUGIN_SOCKET"] = self.sandbox.socket_path_child
            env["TERMORA_PLUGIN_SANDBOX"] = "bubblewrap"
            if self.sandbox.tunnel_socket and self.sandbox.tunnel_dir is not None:
                from app.plugins.sandbox import TUNNEL_SOCKET_ENV
                env[TUNNEL_SOCKET_ENV] = self.sandbox.tunnel_socket_child
            cmd = self.sandbox.wrap(cmd, Path(folder), Path(data_dir))
        kwargs: dict = {}
        if IS_WINDOWS:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | 0x00000200  # NEW_PROCESS_GROUP
        else:
            kwargs["preexec_fn"] = _linux_preexec_sandboxed if self.sandboxed else _linux_preexec
            kwargs["start_new_session"] = True
        self.proc = subprocess.Popen(cmd, cwd=str(data_dir), env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                     errors="replace", **kwargs)
        if IS_WINDOWS:
            try:
                self.job = _windows_job()
                _assign(self.job, self.proc.pid)
                self.restricted = True
            except OSError as e:
                log.warning("Plugin %s runs without Job Object restrictions: %s", self.plugin_id, e)
        else:
            self.restricted = True
        for stream, level in ((self.proc.stdout, "info"), (self.proc.stderr, "warning")):
            threading.Thread(target=self._pump, args=(stream, level), daemon=True,
                             name=f"plugin-{self.plugin_id}-out").start()

    def _pump(self, stream, level: str) -> None:
        try:
            for line in stream:
                line = line.rstrip("\r\n")
                if line:
                    self._on_output(level, line[:2000])
        except (OSError, ValueError):
            pass

    @property
    def pid(self) -> int:
        return self.proc.pid if self.proc else 0

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def wait(self, timeout: float | None = None) -> int | None:
        if self.proc is None:
            return None
        try:
            return self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def kill(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.kill()
                self.proc.wait(5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        _close_handle(self.job)
        self.job = None
        cleanup = getattr(self.sandbox, "cleanup_tunnel", None)
        if cleanup is not None and not self.running():
            cleanup()                             # the tunnel socket folder lives exactly as long as the process
