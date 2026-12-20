"""Optional native SSH terminal sessions (``termora_engine.SshSession``, Rust/russh).

Off by default (Settings → Terminal → "Use the native Rust SSH client"); OpenSSH (``ssh.exe``) stays
the standard path. When on, a pane that runs on the Rust engine connects to SSH servers directly:

* host keys: Termora's normal trust flow (ssh-keyscan + fingerprint dialog) runs first and writes
  known_hosts; the native client then checks **strictly** against that same file. Only when the
  user set *StrictHostKeyChecking = accept-new* in Settings is an unknown key accepted (and saved),
  exactly like OpenSSH would; "no" is never honoured here.
* credentials come from the existing stores (keyring password, the server's key file, the agent)
* the connection is made on a worker thread; the GUI thread never waits for the network
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.models.models import AuthMethod, Server
from app.terminal.engine.engine_interface import BackendSession

log = logging.getLogger(__name__)

SETTING = "terminal_native_ssh"


@dataclass
class NativeSshParams:
    host: str
    port: int
    user: str
    known_hosts: str
    password: str | None = None
    key_path: str | None = None
    use_agent: bool = False
    timeout_ms: int = 10000
    keepalive_s: int = 30
    accept_new: bool = False

    def __repr__(self) -> str:  # never show the password in logs / tracebacks
        return (f"NativeSshParams({self.user}@{self.host}:{self.port}, key={self.key_path!r}, "
                f"agent={self.use_agent}, password={'set' if self.password else 'none'})")


def available(module) -> bool:
    return module is not None and hasattr(module, "SshSession")


def module_for(backend):
    """A working PTY backend may have no native SSH extension."""
    load = getattr(backend, "_load", None)
    module = load() if callable(load) else None
    return module if available(module) else None


def params_for(ctx, server: Server) -> NativeSshParams:
    """Build connection parameters from a saved server. Raises ValueError with a user-facing message."""
    method = AuthMethod(server.auth_method)
    p = NativeSshParams(server.host, int(server.port or 22), server.username,
                        str(ctx.host_keys.known_hosts_path()),
                        timeout_ms=max(1, int(server.connect_timeout or 10)) * 1000,
                        keepalive_s=int(server.keepalive_interval or 0),
                        accept_new=ctx.builder.strict_mode() == "accept-new")
    if method is AuthMethod.KEY:
        key = (server.private_key_path or "").strip()
        if not key:
            raise ValueError(f"Server '{server.name}' uses key authentication but no key is selected.")
        if not Path(key).is_file():
            raise ValueError(f"Private key file not found: {key}")
        p.key_path = key
        p.use_agent = True          # an agent may hold the key's passphrase-unlocked copy
    elif method is AuthMethod.AGENT:
        p.use_agent = True
    else:
        pw = ctx.credentials.get_password(server.id) if server.id is not None else None
        if not pw:
            raise ValueError("The native SSH client needs a saved password for this server (it cannot ask for "
                             "one yet). Save the password in the server's settings, or turn native SSH off.")
        p.password = pw
    return p


class NativeSshSession(BackendSession):
    engine_name = "rust"
    connected = Signal(str)           # verified host key fingerprint
    failed = Signal(str)              # user-facing reason (never contains secrets)

    def __init__(self, module, parent: QObject | None = None):
        super().__init__(parent)
        self._mod = module
        self._native = None
        self._thread: threading.Thread | None = None
        self._closing = False
        self.pid = None
        self.in_job = False
        self.fingerprint = ""

    @property
    def running(self) -> bool:
        n = self._native
        return n is not None and n.is_alive()

    def start(self, args, env, cols, rows, cwd=None) -> None:  # pragma: no cover - not a local process
        raise NotImplementedError("use connect() for native SSH sessions")

    def connect(self, params: NativeSshParams, cols: int, rows: int) -> None:
        self._closing = False
        self._thread = threading.Thread(target=self._run, args=(params, cols, rows), daemon=True,
                                        name="native-ssh")
        self._thread.start()

    def _open(self, params: NativeSshParams, cols: int, rows: int, **extra):
        return self._mod.SshSession(
            params.host, params.port, params.user, known_hosts=params.known_hosts, password=params.password,
            key_path=params.key_path, use_agent=params.use_agent, timeout_ms=params.timeout_ms,
            keepalive_s=params.keepalive_s, cols=max(10, cols), rows=max(2, rows), **extra)

    def _run(self, params: NativeSshParams, cols: int, rows: int) -> None:
        m = self._mod
        try:
            try:
                native = self._open(params, cols, rows)
            except m.UnknownHostError as e:
                _msg, host, fingerprint, _line = e.args
                if not params.accept_new:
                    self.failed.emit(f"The host key of {host} is not trusted ({fingerprint}). Connect once with "
                                     "OpenSSH or check the key, then try again.")
                    return
                log.info("accept-new: trusting %s %s", host, fingerprint)
                native = self._open(params, cols, rows, trusted_fingerprint=fingerprint, save_trusted=True)
        except m.HostKeyChangedError as e:
            self.failed.emit(f"WARNING: {e.args[0]}. This can mean someone is intercepting the connection.")
            return
        except m.TerminalEngineError as e:
            self.failed.emit(str(e))
            return
        except Exception as e:
            log.exception("native SSH failed")
            self.failed.emit(f"Native SSH failed: {e}")
            return
        finally:
            params.password = None                    # do not keep the secret around
        if self._closing:
            native.close(1000)
            return
        self._native = native
        self.fingerprint = native.fingerprint
        self.connected.emit(self.fingerprint)
        try:
            while (data := native.read(100)) is not None:
                if data:
                    self.data_received.emit(data)
            native.wait(2000)
            code = native.exit_code
        except Exception as e:  # noqa: BLE001
            log.warning("native SSH session ended: %s", e)
            code = None
        if not self._closing and native is self._native:
            self.exited.emit(code)

    def write(self, text: str) -> None:
        n = self._native
        if n is not None and text:
            try:
                n.write(text)
            except Exception as e:  # noqa: BLE001 - the session ended; `exited` follows
                log.debug("native SSH write failed: %s", e)

    def resize(self, cols: int, rows: int) -> None:
        n = self._native
        if n is not None and n.is_alive():
            try:
                n.resize(max(10, int(cols)), max(2, int(rows)))
            except Exception as e:  # noqa: BLE001
                log.debug("native SSH resize failed: %s", e)

    def close(self, wait: float = 3.0) -> None:
        self._closing = True
        n, self._native = self._native, None
        if n is not None:
            try:
                n.close(int(wait * 1000))
            except Exception as e:  # noqa: BLE001
                log.debug("native SSH close failed: %s", e)
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(wait)
