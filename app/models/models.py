"""Plain data models shared by repositories, services and UI."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class AuthMethod(str, Enum):
    KEY = "key"
    AGENT = "agent"
    PASSWORD = "password"

    @property
    def label(self) -> str:
        return {"key": "SSH key", "agent": "SSH agent", "password": "Password"}[self.value]


@dataclass
class Server:
    name: str
    host: str
    username: str
    port: int = 22
    auth_method: AuthMethod = AuthMethod.AGENT
    key_id: int | None = None
    private_key_path: str = ""
    group_name: str = "Default"
    description: str = ""
    extra_options: str = ""
    connect_timeout: int = 10
    keepalive_interval: int = 30
    favorite: bool = False
    id: int | None = None
    created_at: str = ""
    updated_at: str = ""
    last_connected_at: str | None = None

    @property
    def target(self) -> str:
        return f"{self.username}@{self.host}" + (f":{self.port}" if self.port != 22 else "")

    @classmethod
    def from_row(cls, row: Any) -> "Server":
        return cls(
            id=row["id"], name=row["name"], host=row["host"], port=row["port"],
            username=row["username"], auth_method=AuthMethod(row["auth_method"]),
            key_id=row["key_id"], private_key_path=row["private_key_path"] or "",
            group_name=row["group_name"], description=row["description"],
            extra_options=row["extra_options"], connect_timeout=row["connect_timeout"],
            keepalive_interval=row["keepalive_interval"], favorite=bool(row["favorite"]),
            created_at=row["created_at"], updated_at=row["updated_at"],
            last_connected_at=row["last_connected_at"],
        )


@dataclass
class SSHKey:
    name: str
    private_key_path: str
    key_type: str = ""
    bits: int | None = None
    public_key_path: str | None = None
    fingerprint: str = ""
    comment: str = ""
    has_passphrase: bool = False
    id: int | None = None
    created_at: str = ""

    @classmethod
    def from_row(cls, row: Any) -> "SSHKey":
        return cls(
            id=row["id"], name=row["name"], key_type=row["key_type"], bits=row["bits"],
            private_key_path=row["private_key_path"], public_key_path=row["public_key_path"],
            fingerprint=row["fingerprint"], comment=row["comment"],
            has_passphrase=bool(row["has_passphrase"]), created_at=row["created_at"],
        )


@dataclass
class ConnectionRecord:
    server_name: str
    host: str
    kind: str
    status: str
    server_id: int | None = None
    message: str = ""
    started_at: str = ""
    ended_at: str | None = None
    duration_seconds: float | None = None
    id: int | None = None

    @classmethod
    def from_row(cls, row: Any) -> "ConnectionRecord":
        return cls(**{k: row[k] for k in row.keys()})


@dataclass
class ActivityEntry:
    ts: str
    level: str
    category: str
    message: str
    server_id: int | None = None
    id: int | None = None

    @classmethod
    def from_row(cls, row: Any) -> "ActivityEntry":
        return cls(**{k: row[k] for k in row.keys()})


@dataclass
class Snippet:
    """A saved shell command that can be pasted or run in a terminal session.

    Stored in plain text in the local database, so it must never contain passwords."""
    name: str
    command: str
    id: int | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: Any) -> "Snippet":
        return cls(**{k: row[k] for k in row.keys()})


@dataclass
class Tunnel:
    """SSH local port forward: ``bind:local_port`` on this PC -> server -> ``remote_host:remote_port``."""
    name: str
    server_id: int
    local_port: int
    remote_port: int
    remote_host: str = "localhost"
    share_on_lan: bool = False          # bind 0.0.0.0 so other devices on the network can use it
    auto_start: bool = False
    id: int | None = None
    created_at: str = ""

    @property
    def bind_address(self) -> str:
        return "0.0.0.0" if self.share_on_lan else "127.0.0.1"

    @property
    def spec(self) -> str:
        host = f"[{self.remote_host}]" if ":" in self.remote_host else self.remote_host
        return f"{self.bind_address}:{self.local_port}:{host}:{self.remote_port}"

    @classmethod
    def from_row(cls, row: Any) -> "Tunnel":
        return cls(id=row["id"], name=row["name"], server_id=row["server_id"], local_port=row["local_port"],
                   remote_host=row["remote_host"], remote_port=row["remote_port"],
                   share_on_lan=bool(row["share_on_lan"]), auto_start=bool(row["auto_start"]),
                   created_at=row["created_at"])


@dataclass
class MonitoringSnapshot:
    server_id: int
    ts: str
    ssh_ok: bool
    latency_ms: float | None = None
    cpu_percent: float | None = None
    mem_total_kb: int | None = None
    mem_used_kb: int | None = None
    mem_percent: float | None = None
    swap_percent: float | None = None
    disk_total_kb: int | None = None
    disk_used_kb: int | None = None
    disk_percent: float | None = None
    net_rx_bytes: int | None = None
    net_tx_bytes: int | None = None
    net_rx_rate: float | None = None
    net_tx_rate: float | None = None
    load1: float | None = None
    load5: float | None = None
    load15: float | None = None
    uptime_seconds: float | None = None
    cpu_count: int | None = None
    error: str = ""
    id: int | None = None
    hostname: str = field(default="", compare=False)
    mounts: list[dict] = field(default_factory=list, compare=False)
    error_kind: str = field(default="", compare=False)   # SSHError.kind of a failed sample (not stored)

    DB_FIELDS = ("server_id", "ts", "ssh_ok", "latency_ms", "cpu_percent", "mem_total_kb",
                 "mem_used_kb", "mem_percent", "swap_percent", "disk_total_kb", "disk_used_kb",
                 "disk_percent", "net_rx_bytes", "net_tx_bytes", "net_rx_rate", "net_tx_rate",
                 "load1", "load5", "load15", "uptime_seconds", "cpu_count", "error")

    @classmethod
    def from_row(cls, row: Any) -> "MonitoringSnapshot":
        data = {k: row[k] for k in row.keys() if k in cls.DB_FIELDS or k == "id"}
        data["ssh_ok"] = bool(data["ssh_ok"])
        return cls(**data)


@dataclass
class RemoteEntry:
    name: str
    path: str
    is_dir: bool
    size: int
    permissions: str
    modified: str
    owner: str = ""
    group: str = ""
    is_link: bool = False

    @property
    def mode_exact(self) -> bool:
        """False when the client masked bits (Windows sftp.exe shows ``rwx******``)."""
        return "*" not in self.permissions

    @property
    def mode(self) -> int:
        """Numeric permission bits parsed from the ``rwx`` string (masked bits count as 0)."""
        bits = 0
        perm = self.permissions[1:10].ljust(9, "-")
        for i, ch in enumerate(perm):
            if ch in "rwxst":
                bits |= 1 << (8 - i)
        return bits
