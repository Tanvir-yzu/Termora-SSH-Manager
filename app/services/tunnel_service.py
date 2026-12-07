"""SSH tunnels (local port forwarding): ``ssh -N -L bind:port:remote_host:remote_port server``.

Each running tunnel is one background ``ssh.exe`` (no shell, no remote command) that is put in the
terminal cleanup job, so it never outlives Termora. Readiness is detected by the local port becoming
bound (no test connection is made through the tunnel).
"""
from __future__ import annotations

import logging
import re
import socket
import subprocess
import threading
import time

from PySide6.QtCore import QObject, Signal

from app.core import process
from app.core.errors import SSHError, ValidationError
from app.models.models import Server, Tunnel
from app.security.validation import validate_host
from app.services.ssh_command import SSHCommandBuilder
from app.services.ssh_service import classify_error

log = logging.getLogger(__name__)

STOPPED, STARTING, RUNNING, FAILED = "stopped", "starting", "running", "failed"

PRESETS = [
    ("PostgreSQL", 5432), ("MySQL / MariaDB", 3306), ("Redis", 6379), ("MongoDB", 27017),
    ("Web (HTTP)", 80), ("Web (8080)", 8080), ("Django / dev server (8000)", 8000), ("Node (3000)", 3000),
    ("Elasticsearch", 9200), ("RabbitMQ admin", 15672), ("Grafana", 3000), ("phpMyAdmin / admin panel", 8081),
]

_OPEN_FAILED = re.compile(r"open failed: (?:administratively prohibited|connect failed): ?(.*)", re.I)


def validate_tunnel(t: Tunnel) -> None:
    if not (t.name or "").strip():
        raise ValidationError("Give the tunnel a name.")
    for label, port in (("Local port", t.local_port), ("Remote port", t.remote_port)):
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValidationError(f"{label} must be between 1 and 65535.")
    validate_host(t.remote_host)


def port_is_free(address: str, port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind((address, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


class _Running:
    def __init__(self, proc: subprocess.Popen, tunnel: Tunnel):
        self.proc = proc
        self.tunnel = tunnel
        self.stopping = False
        self.stderr: list[str] = []


class TunnelManager(QObject):
    state_changed = Signal(int, str, str)      # tunnel id, state, message

    def __init__(self, builder: SSHCommandBuilder, parent: QObject | None = None, job=None):
        super().__init__(parent)
        self.builder = builder
        self._job = job
        self._running: dict[int, _Running] = {}
        self._states: dict[int, tuple[str, str]] = {}
        self._lock = threading.Lock()

    def state(self, tunnel_id: int) -> tuple[str, str]:
        return self._states.get(tunnel_id, (STOPPED, ""))

    def is_active(self, tunnel_id: int) -> bool:
        return self.state(tunnel_id)[0] in (STARTING, RUNNING)

    def active_count(self) -> int:
        return sum(1 for s, _ in self._states.values() if s in (STARTING, RUNNING))

    def _set(self, tunnel_id: int, state: str, message: str = "") -> None:
        self._states[tunnel_id] = (state, message)
        self.state_changed.emit(tunnel_id, state, message)

    # -- start / stop -----------------------------------------------------------------------------------
    def start(self, tunnel: Tunnel, server: Server) -> None:
        validate_tunnel(tunnel)
        if tunnel.id in self._running:
            return
        if not port_is_free(tunnel.bind_address, tunnel.local_port):
            self._set(tunnel.id, FAILED, f"Port {tunnel.local_port} is already used on this PC. "
                                         "Choose another local port.")
            return
        inv = self.builder.ssh_tunnel(server, tunnel.spec, gateway=tunnel.share_on_lan)
        log.info("Tunnel %s: %s -> %s:%s via server %s", tunnel.id, tunnel.local_port, tunnel.remote_host,
                 tunnel.remote_port, server.id)
        proc = subprocess.Popen(inv.args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, env=process.build_env(inv.env),
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        from app.terminal.jobs import session_job
        (self._job or session_job()).assign(proc.pid)
        run = _Running(proc, tunnel)
        self._running[tunnel.id] = run
        self._set(tunnel.id, STARTING, f"Connecting to {server.name}…")
        threading.Thread(target=self._read_stderr, args=(run,), daemon=True, name="tunnel-stderr").start()
        threading.Thread(target=self._watch, args=(run, server.connect_timeout + 20), daemon=True,
                         name="tunnel-watch").start()

    def stop(self, tunnel_id: int) -> None:
        run = self._running.get(tunnel_id)
        if not run:
            if self.state(tunnel_id)[0] == FAILED:
                self._set(tunnel_id, STOPPED, "")
            return
        run.stopping = True
        try:
            run.proc.terminate()
        except OSError:
            pass

    def stop_all(self) -> None:
        for tid in list(self._running):
            self.stop(tid)
        deadline = time.monotonic() + 3
        for run in list(self._running.values()):
            try:
                run.proc.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                run.proc.kill()

    # -- threads ----------------------------------------------------------------------------------------
    def _read_stderr(self, run: _Running) -> None:
        for raw in iter(run.proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            run.stderr.append(line)
            del run.stderr[:-50]
            m = _OPEN_FAILED.search(line)
            if m and self.state(run.tunnel.id)[0] == RUNNING:
                t = run.tunnel
                self._set(t.id, RUNNING, f"Running, but the server could not reach {t.remote_host}:{t.remote_port}"
                                         f" ({m.group(1) or 'refused'}). Is the service running on the server?")

    def _watch(self, run: _Running, timeout: float) -> None:
        t = run.tunnel
        deadline = time.monotonic() + timeout
        ready = False
        while run.proc.poll() is None:
            if not ready:
                if not port_is_free(t.bind_address, t.local_port):
                    ready = True
                    where = "this PC and your network" if t.share_on_lan else "this PC"
                    self._set(t.id, RUNNING, f"localhost:{t.local_port} → {t.remote_host}:{t.remote_port} "
                                             f"(open on {where})")
                elif time.monotonic() > deadline:
                    run.stopping = False
                    run.proc.terminate()
                    run.stderr.append("Timed out waiting for the tunnel to open.")
                    break
            time.sleep(0.2)
        code = run.proc.wait()
        self._running.pop(t.id, None)
        if run.stopping:
            self._set(t.id, STOPPED, "")
            return
        text = "\n".join(run.stderr)
        if "forwarding failed" in text.lower() or "cannot listen" in text.lower() or "bind" in text.lower():
            msg = f"Could not open port {t.local_port} on this PC (it may be in use)."
        else:
            err: SSHError = classify_error(text, code if code is not None else 255)
            msg = err.user_message
        log.info("Tunnel %s ended (exit %s): %s", t.id, code, msg)
        self._set(t.id, FAILED, msg)
