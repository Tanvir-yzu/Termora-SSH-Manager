"""PluginRuntimeManager: one PluginRuntime per running plugin (process + authenticated JSON-RPC session).

Start: listen on 127.0.0.1:0 (one connection) → launch the process with a fresh 256-bit token → accept →
verify the ``auth`` message (constant-time) → ``initialize`` (granted permissions + settings) within a
timeout → running. Stop: ``shutdown`` request (2 s) → close → terminate/kill. A process that exits on its own
is *crashed*; it is restarted with back-off (2 s, 5 s, 15 s) and marked *failed* after 3 crashes in 5 minutes.
"""
from __future__ import annotations

import logging
import secrets
import socket
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from app.plugins import rpc
from app.plugins.process_host import PluginProcess

log = logging.getLogger("termora.plugins")

STOPPED, STARTING, RUNNING, STOPPING, CRASHED, FAILED = "stopped", "starting", "running", "stopping", "crashed", \
    "failed"
INIT_TIMEOUT = 20.0
SHUTDOWN_TIMEOUT = 2.0
RESTART_DELAYS = (2.0, 5.0, 15.0)
CRASH_WINDOW = 300.0


class PluginRuntime(QObject):
    state_changed = Signal(str, str, str)        # plugin id, state, message

    def __init__(self, plugin_id: str, folder: Path, entry: str, data_dir: Path, on_request, on_notification,
                 on_output, parent: QObject | None = None):
        super().__init__(parent)
        self.plugin_id = plugin_id
        self.folder = folder
        self.entry = entry
        self.data_dir = data_dir
        self._on_request = on_request
        self._on_notification = on_notification
        self._on_output = on_output
        self.state = STOPPED
        self.message = ""
        self.process: PluginProcess | None = None
        self.peer: rpc.Peer | None = None
        self.declared: dict = {}                  # what activate() registered: commands / hooks
        self.crashes: list[float] = []
        self._stopping = False
        self._lock = threading.Lock()

    def _set(self, state: str, message: str = "") -> None:
        self.state, self.message = state, message
        self.state_changed.emit(self.plugin_id, state, message)

    @property
    def running(self) -> bool:
        return self.state == RUNNING and self.peer is not None and not self.peer.closed

    # -- start (blocking: call from a worker thread) ------------------------------------------------------
    def start(self, granted: list[str], settings: dict, network: bool, sandbox=None) -> dict:
        """``sandbox``: an ``app.plugins.sandbox.SandboxPlan``. When it is active (bubblewrap) the plugin has its
        own network namespace and cannot reach 127.0.0.1, so the channel is a UNIX socket in a private (0700)
        folder that is bind-mounted into the sandbox; the token handshake is the same."""
        with self._lock:
            if self.state in (STARTING, RUNNING):
                return self.declared
            self._stopping = False
            self._set(STARTING)
        unix = bool(sandbox is not None and sandbox.active)
        if unix:
            sandbox.prepare()
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)    # type: ignore[attr-defined]
        else:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if unix:
                listener.bind(sandbox.socket_path_host)
            else:
                listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(rpc.AUTH_TIMEOUT)
            token = secrets.token_hex(32)
            self.process = PluginProcess(self.plugin_id, self.folder, self.entry, self.data_dir,
                                         0 if unix else listener.getsockname()[1], token, network, self._output,
                                         sandbox=sandbox)
            self.process.start()
            sock = self._accept(listener, token, unix)
        except Exception as e:
            listener.close()
            if sandbox is not None:
                sandbox.cleanup()
            self._fail_start(f"Could not start: {e}")
            raise
        listener.close()                          # exactly one connection per launch
        if sandbox is not None:
            sandbox.cleanup()                     # the socket file is not needed once connected
        self.peer = rpc.Peer(sock, self._request_in, self._notification_in, self._closed, name=self.plugin_id)
        self.peer.start()
        threading.Thread(target=self._watch, args=(self.process,), daemon=True,
                         name=f"plugin-{self.plugin_id}-watch").start()
        try:
            self.declared = self.peer.request("initialize", {"permissions": sorted(granted), "settings": settings,
                                                             "api_version": 1}, timeout=INIT_TIMEOUT) or {}
        except rpc.RpcError as e:
            self._fail_start(f"Activation failed: {e.message}")
            raise
        self._set(RUNNING, "sandboxed" if self.process.sandboxed else
                  ("restricted" if self.process.restricted else ""))
        return self.declared

    def _accept(self, listener: socket.socket, token: str, unix: bool = False) -> socket.socket:
        deadline = time.monotonic() + rpc.AUTH_TIMEOUT
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (self.process and not self.process.running()):
                raise TimeoutError("the plugin process did not connect")
            listener.settimeout(remaining)
            sock, addr = listener.accept()
            sock.settimeout(5)
            try:
                hello = rpc.recv_frame(sock)
                params = hello.get("params") or {}
                ok = (hello.get("method") == "auth" and rpc.check_token(token, params.get("token"))
                      and params.get("plugin") == self.plugin_id and (unix or addr[0] == "127.0.0.1"))
            except (rpc.ConnectionClosed, OSError, ValueError):
                ok = False
            if not ok:
                log.warning("Rejected an unauthenticated plugin connection for %s", self.plugin_id)
                sock.close()
                continue
            rpc.send_frame(sock, {"jsonrpc": "2.0", "id": hello.get("id", 0), "result": "ok"})
            sock.settimeout(None)
            return sock

    def _fail_start(self, message: str) -> None:
        # A plugin that cannot start is not a crash: no automatic restarts, keep the real error.
        self._stopping = True
        if self.process:
            self.process.kill()
        if self.peer:
            self.peer.close("start failed")
        self._set(FAILED, message)

    # -- traffic ------------------------------------------------------------------------------------------
    def _request_in(self, method: str, params: dict, reply) -> None:
        self._on_request(self, method, params, reply)

    def _notification_in(self, method: str, params: dict) -> None:
        self._on_notification(self, method, params)

    def _output(self, level: str, line: str) -> None:
        self._on_output(self.plugin_id, level, line)

    def request(self, method: str, params: dict | None = None, timeout: float = rpc.DEFAULT_TIMEOUT):
        if not self.running:
            raise rpc.RpcError(rpc.UNAVAILABLE, "The plugin is not running")
        return self.peer.request(method, params, timeout)

    def notify(self, method: str, params: dict | None = None) -> None:
        # Deliver whenever the authenticated connection is open — also while activate() still runs
        # (STARTING): a plugin may start an SSH job during activation, and its updates must not be lost.
        peer = self.peer
        if peer is not None and not peer.closed and self.state in (STARTING, RUNNING):
            peer.notify(method, params)

    # -- stop / crash -------------------------------------------------------------------------------------
    def stop(self) -> None:
        """Blocking. Ask the plugin to shut down, then make sure the process is gone."""
        self._stopping = True
        if self.state in (STOPPED, FAILED) and not (self.process and self.process.running()):
            self._set(STOPPED if self.state != FAILED else FAILED, self.message)
            return
        self._set(STOPPING)
        if self.peer and not self.peer.closed:
            try:
                self.peer.request("shutdown", {}, timeout=SHUTDOWN_TIMEOUT)
            except rpc.RpcError:
                pass
            self.peer.close("stopped")
        if self.process:
            if self.process.wait(SHUTDOWN_TIMEOUT) is None:
                log.info("Plugin %s did not exit; killing it", self.plugin_id)
            self.process.kill()
        self._set(STOPPED)

    def _closed(self, reason: str) -> None:
        if not self._stopping and self.state == RUNNING:
            log.warning("Plugin %s connection closed: %s", self.plugin_id, reason)

    def _watch(self, proc: PluginProcess) -> None:
        code = proc.wait()
        if self._stopping or proc is not self.process:
            return
        if self.peer:
            self.peer.close("process exited")
        proc.kill()                               # releases the job handle
        now = time.monotonic()
        self.crashes = [t for t in self.crashes if now - t < CRASH_WINDOW] + [now]
        msg = f"The plugin process exited unexpectedly (code {code})."
        if len(self.crashes) > len(RESTART_DELAYS):
            self._set(FAILED, msg + " It crashed repeatedly and was stopped.")
        else:
            self._set(CRASHED, msg)


class PluginRuntimeManager(QObject):
    """Owns the runtimes; restarts crashed plugins with back-off."""
    restart_requested = Signal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.runtimes: dict[str, PluginRuntime] = {}

    def get(self, plugin_id: str) -> PluginRuntime | None:
        return self.runtimes.get(plugin_id)

    def add(self, rt: PluginRuntime) -> PluginRuntime:
        self.runtimes[rt.plugin_id] = rt
        rt.state_changed.connect(self._state)
        return rt

    def remove(self, plugin_id: str) -> None:
        self.runtimes.pop(plugin_id, None)

    def running(self) -> list[PluginRuntime]:
        return [r for r in self.runtimes.values() if r.running]

    def _state(self, plugin_id: str, state: str, _msg: str) -> None:
        if state == CRASHED:
            rt = self.runtimes.get(plugin_id)
            if rt is not None:
                delay = RESTART_DELAYS[min(len(rt.crashes), len(RESTART_DELAYS)) - 1]
                QTimer.singleShot(int(delay * 1000), lambda pid=plugin_id: self.restart_requested.emit(pid))

    def stop_all(self) -> None:
        threads = [threading.Thread(target=rt.stop, daemon=True) for rt in self.runtimes.values()]
        for t in threads:
            t.start()
        for t in threads:
            t.join(SHUTDOWN_TIMEOUT * 2 + 3)
