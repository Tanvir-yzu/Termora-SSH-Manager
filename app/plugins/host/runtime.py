"""The plugin process: connect to Termora, authenticate, load ONE plugin and dispatch events to it.

Defence in depth inside this process (cooperative — not a security boundary; the real protection is that
Termora never sends secrets and checks every call):

* an import blocker refuses credential and Termora-internal modules (``keyring``, ``app.security``,
  ``app.core``, ``app.services``, ``app.database``, …);
* without the ``access_network`` permission, ``socket`` refuses every connection except the one back to
  Termora;
* plugin callbacks run one at a time on a dispatcher thread; exceptions are logged, never fatal.

SECURITY NOTE: the import blocker and the network guard below are DEVELOPER HINTS, NOT A SECURITY
BOUNDARY. Plugin code can bypass both trivially (``import _socket``, ``importlib.util.spec_from_file_location``,
ctypes, subprocess of the same interpreter, ...). Without an OS sandbox (bubblewrap on Linux) a plugin runs
with the full rights of the user's account. The UI warns about this before installing a plugin.
"""
from __future__ import annotations

import importlib.abc
import importlib.util
import os
import queue
import socket
import sys
import threading
import traceback

from app.plugins import rpc

BLOCKED_PREFIXES = ("keyring", "win32cred", "secretstorage", "app.security", "app.core", "app.services",
                    "app.database", "app.repositories", "app.ui", "app.ai", "app.android", "app.terminal",
                    "app.workers", "PySide6", "config")


class _ImportBlocker(importlib.abc.MetaPathFinder):
    """Developer hint only (see the module docstring): it is bypassable and is not a security boundary."""

    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(p + ".") for p in BLOCKED_PREFIXES):
            raise ImportError(f"Plugins may not import '{fullname}'. Use the termora_plugin API instead.")


def _install_network_guard(allowed_port: int, allowed_socket: str = "") -> None:
    """Developer hint only: ``_socket`` or ctypes bypass this; real network isolation needs bubblewrap."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def allowed(address) -> bool:
        if allowed_socket and address == allowed_socket:
            return True
        return isinstance(address, tuple) and allowed_port > 0 and address[:2] in (("127.0.0.1", allowed_port),)

    def connect(self, address):
        if not allowed(address):
            raise PermissionError("This plugin does not have the 'access_network' permission.")
        return original_connect(self, address)

    def connect_ex(self, address):
        if not allowed(address):
            raise PermissionError("This plugin does not have the 'access_network' permission.")
        return original_connect_ex(self, address)

    socket.socket.connect = connect                  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex            # type: ignore[method-assign]


class Host:
    def __init__(self):
        self.plugin_id = os.environ["TERMORA_PLUGIN_ID"]
        self.folder = os.environ["TERMORA_PLUGIN_DIR"]
        self.entry = os.environ["TERMORA_PLUGIN_ENTRY"]
        self.data_dir = os.environ.get("TERMORA_PLUGIN_DATA", "")
        self.port = int(os.environ.get("TERMORA_PLUGIN_PORT") or 0)
        self.socket_path = os.environ.get("TERMORA_PLUGIN_SOCKET", "")     # set inside the bubblewrap sandbox
        self.token = os.environ.pop("TERMORA_PLUGIN_TOKEN")       # not visible to the plugin's os.environ
        self.network = os.environ.get("TERMORA_PLUGIN_NETWORK") == "1"
        self.ctx = None
        self.peer: rpc.Peer | None = None
        self.jobs: queue.Queue = queue.Queue()
        self.done = threading.Event()

    # -- startup ------------------------------------------------------------------------------------------
    def connect(self) -> None:
        if self.socket_path:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)       # type: ignore[attr-defined]
            sock.settimeout(rpc.AUTH_TIMEOUT)
            sock.connect(self.socket_path)
        else:
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=rpc.AUTH_TIMEOUT)
        sock.settimeout(None)
        rpc.send_frame(sock, {"jsonrpc": "2.0", "id": 0, "method": "auth",
                              "params": {"token": self.token, "plugin": self.plugin_id}})
        reply = rpc.recv_frame(sock)
        if reply.get("result") != "ok":
            raise SystemExit(3)
        self.token = ""
        self.peer = rpc.Peer(sock, self._on_request, self._on_notification, lambda _r: self.done.set(),
                             name="plugin")
        self.peer.start()

    def _load_plugin(self, granted: list[str], settings: dict) -> dict:
        from app.plugins.host import sdk
        sys.meta_path.insert(0, _ImportBlocker())
        if not self.network:
            _install_network_guard(self.port, self.socket_path)
        sys.modules["termora_plugin"] = sdk
        self.ctx = sdk.PluginContext(self.peer, self.plugin_id, self.data_dir)
        self.ctx.permissions = set(granted)
        self.ctx.settings.values = dict(settings)
        sys.path.insert(0, self.folder)
        path = os.path.join(self.folder, self.entry)
        spec = importlib.util.spec_from_file_location("termora_plugin_main", path)
        if spec is None or spec.loader is None:
            raise rpc.RpcError(rpc.INTERNAL_ERROR, f"Cannot load {self.entry}")
        module = importlib.util.module_from_spec(spec)
        sys.modules["termora_plugin_main"] = module
        spec.loader.exec_module(module)
        activate = getattr(module, "activate", None)
        if not callable(activate):
            raise rpc.RpcError(rpc.INTERNAL_ERROR, f"{self.entry} has no activate(ctx) function")
        activate(self.ctx)
        return {"commands": sorted(self.ctx._commands), "hooks": sorted(self.ctx._hooks)}

    # -- dispatch -----------------------------------------------------------------------------------------
    def _submit(self, fn, *args, reply=None) -> None:
        self.jobs.put((fn, args, reply))

    def _worker(self) -> None:
        while not self.done.is_set():
            try:
                fn, args, reply = self.jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                result = fn(*args)
                if reply:
                    reply(result=result)
            except rpc.RpcError as e:
                if reply:
                    reply(error=e)
            except Exception as e:  # noqa: BLE001 - plugin errors are reported, never fatal
                self._log_exception(e)
                if reply:
                    reply(error=rpc.RpcError(rpc.INTERNAL_ERROR, f"{type(e).__name__}: {e}"[:500]))

    def _log_exception(self, e: BaseException) -> None:
        text = "".join(traceback.format_exception(type(e), e, e.__traceback__))[-3000:]
        if self.peer is not None:
            self.peer.notify("log.write", {"level": "error", "message": text})

    def _on_request(self, method: str, params: dict, reply) -> None:
        if method == "ping":
            reply(result="pong")
        elif method == "initialize":
            self._submit(self._load_plugin, list(params.get("permissions") or []), dict(params.get("settings") or {}),
                         reply=reply)
        elif method == "command":
            fn = self.ctx._commands.get(params.get("command")) if self.ctx else None
            if fn is None:
                reply(error=rpc.RpcError(rpc.METHOD_NOT_FOUND, "Unknown command"))
            else:
                self._submit(lambda: (fn(params.get("context") or {}), None)[1], reply=reply)
        elif method == "shutdown":
            def stop():
                for h in list(self.ctx._shutdown_handlers if self.ctx else []):
                    try:
                        h()
                    except Exception as e:  # noqa: BLE001
                        self._log_exception(e)
                return "bye"
            self._submit(stop, reply=reply)
        else:
            reply(error=rpc.RpcError(rpc.METHOD_NOT_FOUND, f"Unknown method {method}"))

    def _on_notification(self, method: str, params: dict) -> None:
        ctx = self.ctx
        if ctx is None:
            return
        if method == "hook":
            for fn in list(ctx._hooks.get(params.get("name"), [])):
                self._submit(fn, params.get("payload") or {})
        elif method == "ui.event":
            fn = ctx._ui_handlers.get((params.get("panel"), params.get("element"), params.get("event", "click")))
            if fn:
                self._submit(fn, params.get("values") or {})
        elif method == "ssh.job_update":
            job = params.get("job")
            with ctx._lock:
                fn = ctx._job_handlers.get(job)
                if fn is None:          # update arrived before job.on_update(): keep it for replay
                    ctx._job_backlog.setdefault(job, []).append(params.get("update") or {})
                    return
            self._submit(fn, params.get("update") or {})
        elif method in ("terminal.output", "terminal.closed"):
            tid = params.get("terminal")
            with ctx._lock:
                handlers = ctx._terminal_handlers.get(tid)
                if handlers is not None and method == "terminal.closed":
                    ctx._terminal_handlers.pop(tid, None)
            if handlers is None:
                return
            on_output, on_closed = handlers
            if method == "terminal.output":
                self._submit(on_output, str(params.get("data") or ""),
                             {"cols": params.get("cols"), "rows": params.get("rows"), "seq": params.get("seq")})
            elif on_closed is not None:
                self._submit(on_closed)
        elif method == "tunnel.state":
            handler = ctx._tunnel_handler
            if handler is not None:
                self._submit(handler, str(params.get("state") or ""), str(params.get("url") or ""),
                             str(params.get("message") or ""))
        elif method == "settings.changed":
            ctx.settings.values = dict(params.get("values") or {})
            for fn in list(ctx._settings_handlers):
                self._submit(fn, dict(ctx.settings.values))

    def run(self) -> int:
        self.connect()
        threading.Thread(target=self._worker, daemon=True, name="plugin-dispatch").start()
        self.done.wait()
        return 0


def main() -> int:
    if "TERMORA_PLUGIN_TOKEN" not in os.environ:
        print("termora-plugin-host is started by Termora.", file=sys.stderr)
        return 2
    try:
        return Host().run()
    except SystemExit as e:
        return int(e.code or 0)
    except Exception:  # noqa: BLE001 - reported on stderr (captured into the plugin log by Termora)
        traceback.print_exc()
        return 1
