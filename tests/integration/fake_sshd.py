"""A small, self-contained SSH server used ONLY for integration tests.

It lets the automated test-suite drive the real OpenSSH binaries (ssh.exe,
sftp.exe, ssh-keyscan.exe) end-to-end without needing a production VPS.

Features:
* password and public-key authentication
* exec channel with a handful of canned commands (incl. the monitoring probe)
* interactive "shell" that echoes input (enough to exercise the PTY path)
* SFTP subsystem rooted in a temporary directory

Never ship or use this outside of tests: it is intentionally simplistic.
"""
from __future__ import annotations

import os
import socket
import stat
import threading
from pathlib import Path

import logging

import paramiko
from paramiko import SFTPAttributes, SFTPHandle, SFTPServer, SFTPServerInterface
from paramiko.sftp import SFTP_FAILURE, SFTP_NO_SUCH_FILE, SFTP_OK, SFTP_PERMISSION_DENIED

logging.getLogger("paramiko").setLevel(logging.CRITICAL)

FIXTURE_PROC = """__OSM_STAT1__
cpu  1000 0 500 8000 100 0 0 0 0 0
__OSM_STAT2__
cpu  1100 0 550 8300 100 0 0 0 0 0
__OSM_MEMINFO__
MemTotal:        2048000 kB
MemFree:          512000 kB
MemAvailable:    1024000 kB
Buffers:          100000 kB
Cached:           300000 kB
SwapTotal:       1024000 kB
SwapFree:         768000 kB
__OSM_DF__
Filesystem     1024-blocks    Used Available Capacity Mounted on
/dev/sda1         41152736 10288184  28747420      27% /
tmpfs              1024000        0   1024000       0% /dev/shm
__OSM_LOADAVG__
0.15 0.10 0.05 1/123 4567
__OSM_UPTIME__
356400.50 700000.00
__OSM_NETDEV__
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo:  123456     100    0    0    0     0          0         0   123456     100    0    0    0     0       0          0
  eth0: 98765432   54321    0    0    0     0          0         0 12345678   43210    0    0    0     0       0          0
__OSM_NPROC__
4
__OSM_HOST__
fake-test-host
__OSM_END__
"""


def _to_attr(path: Path) -> SFTPAttributes:
    attr = SFTPAttributes.from_stat(os.stat(path))
    attr.filename = path.name
    return attr


class _StubHandle(SFTPHandle):
    def stat(self):  # noqa: D401
        try:
            return SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def chattr(self, attr):
        return SFTP_OK


class _StubSFTP(SFTPServerInterface):
    def __init__(self, server, *args, root: Path, **kwargs):
        super().__init__(server, *args, **kwargs)
        self.root = root

    def _real(self, path: str) -> Path:
        path = self.canonicalize(path)
        return self.root / path.lstrip("/")

    def canonicalize(self, path):
        parts: list[str] = []
        for seg in path.replace("\\", "/").split("/"):
            if seg in ("", "."):
                continue
            if seg == "..":
                if parts:
                    parts.pop()
                continue
            parts.append(seg)
        return "/" + "/".join(parts)

    def list_folder(self, path):
        real = self._real(path)
        try:
            return [_to_attr(real / name) for name in os.listdir(real)]
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def stat(self, path):
        try:
            return SFTPAttributes.from_stat(os.stat(self._real(path)))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    lstat = stat

    def open(self, path, flags, attr):
        real = self._real(path)
        try:
            binary = getattr(os, "O_BINARY", 0)
            fd = os.open(real, flags | binary, 0o666)
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        if (flags & os.O_CREAT) and attr is not None:
            attr._flags &= ~attr.FLAG_PERMISSIONS
        if flags & os.O_WRONLY:
            mode = "ab" if flags & os.O_APPEND else "wb"
        elif flags & os.O_RDWR:
            mode = "a+b" if flags & os.O_APPEND else "r+b"
        else:
            mode = "rb"
        try:
            f = os.fdopen(fd, mode)
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        h = _StubHandle(flags)
        h.filename = str(real)
        h.readfile = f
        h.writefile = f
        return h

    def remove(self, path):
        try:
            os.remove(self._real(path))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    def rename(self, oldpath, newpath):
        try:
            os.rename(self._real(oldpath), self._real(newpath))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    posix_rename = rename

    def mkdir(self, path, attr):
        try:
            os.mkdir(self._real(path))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    def rmdir(self, path):
        try:
            os.rmdir(self._real(path))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    def chattr(self, path, attr):
        real = self._real(path)
        if not real.exists():
            return SFTP_NO_SUCH_FILE
        if attr._flags & attr.FLAG_PERMISSIONS:
            try:
                os.chmod(real, stat.S_IMODE(attr.st_mode))
            except OSError:
                return SFTP_PERMISSION_DENIED
        return SFTP_OK

    def symlink(self, target_path, path):
        return SFTP_FAILURE

    def readlink(self, path):
        return SFTP_FAILURE


class _Server(paramiko.ServerInterface):
    def __init__(self, owner: "FakeSSHServer"):
        self.owner = owner
        self.exec_commands: dict[int, bytes] = {}
        self.shell_ready = threading.Event()

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def get_allowed_auths(self, username):
        return "password,publickey"

    def check_auth_password(self, username, password):
        if username == self.owner.username and password == self.owner.password:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        if username == self.owner.username and key.get_base64() in self.owner.authorized_keys:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_pty_request(self, *args, **kwargs):
        return True

    def check_channel_window_change_request(self, *args, **kwargs):
        return True

    def check_channel_env_request(self, *args, **kwargs):
        return True

    def check_channel_shell_request(self, channel):
        threading.Thread(target=self.owner._run_shell, args=(channel,), daemon=True).start()
        return True

    def check_channel_exec_request(self, channel, command):
        threading.Thread(target=self.owner._run_exec, args=(channel, command), daemon=True).start()
        return True


class FakeSSHServer:
    """Threaded fake SSH server bound to 127.0.0.1 on an ephemeral port."""

    def __init__(self, root: Path, username: str = "tester", password: str = "s3cret",
                 authorized_pubkeys: list[str] | None = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.username = username
        self.password = password
        self.authorized_keys: set[str] = set()
        for line in authorized_pubkeys or []:
            parts = line.split()
            if len(parts) >= 2:
                self.authorized_keys.add(parts[1])
        self.host_key = paramiko.ECDSAKey.generate()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.transports: list[paramiko.Transport] = []

    # -- public -----------------------------------------------------------
    @property
    def host_key_line(self) -> str:
        return f"[127.0.0.1]:{self.port} {self.host_key.get_name()} {self.host_key.get_base64()}"

    def start(self) -> "FakeSSHServer":
        self.sock.listen(20)
        self.sock.settimeout(0.5)
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        for t in self.transports:
            try:
                t.close()
            except Exception:
                pass

    # -- internals ----------------------------------------------------------
    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        t = paramiko.Transport(client)
        self.transports.append(t)
        t.add_server_key(self.host_key)
        root = self.root
        t.set_subsystem_handler("sftp", SFTPServer, _StubSFTP, root=root)
        try:
            t.start_server(server=_Server(self))
        except Exception:
            return
        while t.is_active() and not self._stop.is_set():
            ch = t.accept(1)
            if ch is None:
                continue

    def _run_exec(self, channel: paramiko.Channel, command: bytes) -> None:
        cmd = command.decode("utf-8", "replace")
        try:
            if "__OSM_STAT1__" in cmd:
                channel.sendall(FIXTURE_PROC.encode())
                code = 0
            elif cmd.startswith("echo "):
                channel.sendall((cmd[5:].strip().strip("'\"") + "\n").encode())
                code = 0
            elif cmd.strip() == "true":
                code = 0
            else:
                channel.sendall_stderr(f"fake-sshd: unknown command: {cmd}\n".encode())
                code = 127
            channel.send_exit_status(code)
        finally:
            channel.close()

    def _run_shell(self, channel: paramiko.Channel) -> None:
        try:
            channel.sendall(b"Welcome to fake-sshd\r\n$ ")
            buf = b""
            while True:
                data = channel.recv(1024)
                if not data:
                    break
                for b in data:
                    ch = bytes([b])
                    if ch in (b"\r", b"\n"):
                        line = buf.decode(errors="replace")
                        buf = b""
                        channel.sendall(b"\r\n")
                        if line.strip() == "exit":
                            channel.send_exit_status(0)
                            return
                        if line:
                            channel.sendall(f"you typed: {line}\r\n".encode())
                        channel.sendall(b"$ ")
                    elif ch == b"\x7f":
                        if buf:
                            buf = buf[:-1]
                            channel.sendall(b"\b \b")
                    else:
                        buf += ch
                        channel.sendall(ch)
        except Exception:
            pass
        finally:
            channel.close()


if __name__ == "__main__":  # manual use: python fake_sshd.py
    import tempfile
    import time

    srv = FakeSSHServer(Path(tempfile.mkdtemp())).start()
    print(f"fake sshd on 127.0.0.1:{srv.port} user={srv.username} password={srv.password}")
    print(srv.host_key_line)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()
