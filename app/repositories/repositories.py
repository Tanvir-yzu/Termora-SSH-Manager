"""Repository classes: the only place that knows SQL for each table."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any

from app.database.db import Database, now_iso
from app.models.models import (ActivityEntry, ConnectionRecord, MonitoringSnapshot, Server, Snippet,
                               SSHKey, Tunnel)

_SERVER_COLUMNS = ("name", "host", "port", "username", "auth_method", "key_id", "private_key_path",
                   "group_name", "description", "extra_options", "connect_timeout",
                   "keepalive_interval", "favorite")


class ServerRepository:
    def __init__(self, db: Database):
        self.db = db

    def _values(self, s: Server) -> list[Any]:
        return [s.name.strip(), s.host.strip(), int(s.port), s.username.strip(), s.auth_method.value,
                s.key_id, s.private_key_path, s.group_name.strip() or "Default", s.description,
                s.extra_options, int(s.connect_timeout), int(s.keepalive_interval), int(s.favorite)]

    def create(self, s: Server) -> Server:
        ts = now_iso()
        cols = ", ".join(_SERVER_COLUMNS)
        marks = ", ".join("?" for _ in _SERVER_COLUMNS)
        cur = self.db.execute(
            f"INSERT INTO servers ({cols}, created_at, updated_at) VALUES ({marks}, ?, ?)",
            [*self._values(s), ts, ts])
        return self.get(cur.lastrowid)  # type: ignore[arg-type,return-value]

    def update(self, s: Server) -> Server:
        if s.id is None:
            raise ValueError("Server has no id")
        assigns = ", ".join(f"{c} = ?" for c in _SERVER_COLUMNS)
        self.db.execute(f"UPDATE servers SET {assigns}, updated_at = ? WHERE id = ?",
                        [*self._values(s), now_iso(), s.id])
        return self.get(s.id)  # type: ignore[return-value]

    def delete(self, server_id: int) -> None:
        self.db.execute("DELETE FROM servers WHERE id = ?", (server_id,))

    def get(self, server_id: int) -> Server | None:
        row = self.db.query_one("SELECT * FROM servers WHERE id = ?", (server_id,))
        return Server.from_row(row) if row else None

    def get_by_name(self, name: str) -> Server | None:
        row = self.db.query_one("SELECT * FROM servers WHERE name = ?", (name,))
        return Server.from_row(row) if row else None

    def list(self, search: str = "", group: str | None = None) -> list[Server]:
        sql = "SELECT * FROM servers WHERE 1=1"
        params: list[Any] = []
        if search:
            like = f"%{search.strip()}%"
            sql += " AND (name LIKE ? OR host LIKE ? OR username LIKE ? OR description LIKE ? OR group_name LIKE ?)"
            params += [like] * 5
        if group:
            sql += " AND group_name = ?"
            params.append(group)
        sql += " ORDER BY favorite DESC, group_name COLLATE NOCASE, name COLLATE NOCASE"
        return [Server.from_row(r) for r in self.db.query(sql, params)]

    def groups(self) -> list[str]:
        return [r[0] for r in self.db.query(
            "SELECT DISTINCT group_name FROM servers ORDER BY group_name COLLATE NOCASE")]

    def count(self) -> int:
        return int(self.db.query_one("SELECT COUNT(*) FROM servers")[0])

    def touch_connected(self, server_id: int) -> None:
        self.db.execute("UPDATE servers SET last_connected_at = ? WHERE id = ?", (now_iso(), server_id))

    def unlink_key(self, key_id: int) -> None:
        self.db.execute("UPDATE servers SET key_id = NULL WHERE key_id = ?", (key_id,))


class KeyRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, k: SSHKey) -> SSHKey:
        cur = self.db.execute(
            "INSERT INTO ssh_keys (name, key_type, bits, private_key_path, public_key_path, fingerprint,"
            " comment, has_passphrase, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (k.name, k.key_type, k.bits, k.private_key_path, k.public_key_path, k.fingerprint,
             k.comment, int(k.has_passphrase), k.created_at or now_iso()))
        return self.get(cur.lastrowid)  # type: ignore[arg-type,return-value]

    def update(self, k: SSHKey) -> SSHKey:
        self.db.execute(
            "UPDATE ssh_keys SET name=?, key_type=?, bits=?, private_key_path=?, public_key_path=?,"
            " fingerprint=?, comment=?, has_passphrase=? WHERE id=?",
            (k.name, k.key_type, k.bits, k.private_key_path, k.public_key_path, k.fingerprint,
             k.comment, int(k.has_passphrase), k.id))
        return self.get(k.id)  # type: ignore[arg-type,return-value]

    def get(self, key_id: int) -> SSHKey | None:
        row = self.db.query_one("SELECT * FROM ssh_keys WHERE id = ?", (key_id,))
        return SSHKey.from_row(row) if row else None

    def get_by_path(self, path: str) -> SSHKey | None:
        row = self.db.query_one("SELECT * FROM ssh_keys WHERE lower(private_key_path) = lower(?)", (path,))
        return SSHKey.from_row(row) if row else None

    def list(self) -> list[SSHKey]:
        return [SSHKey.from_row(r) for r in self.db.query("SELECT * FROM ssh_keys ORDER BY name COLLATE NOCASE")]

    def delete(self, key_id: int) -> None:
        self.db.execute("DELETE FROM ssh_keys WHERE id = ?", (key_id,))


class HistoryRepository:
    def __init__(self, db: Database):
        self.db = db

    def start(self, server: Server, kind: str, status: str = "connecting", message: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO connection_history (server_id, server_name, host, kind, status, message, started_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (server.id, server.name, server.host, kind, status, message, now_iso()))
        return int(cur.lastrowid)  # type: ignore[arg-type]

    def finish(self, record_id: int, status: str, message: str = "") -> None:
        row = self.db.query_one("SELECT started_at FROM connection_history WHERE id = ?", (record_id,))
        if not row:
            return
        ended = datetime.now()
        try:
            duration = (ended - datetime.fromisoformat(row["started_at"])).total_seconds()
        except ValueError:
            duration = None
        self.db.execute(
            "UPDATE connection_history SET status=?, message=?, ended_at=?, duration_seconds=? WHERE id=?",
            (status, message[:500], ended.isoformat(timespec="seconds"), duration, record_id))

    def recent(self, limit: int = 50, search: str = "", kind: str | None = None) -> list[ConnectionRecord]:
        sql = "SELECT * FROM connection_history WHERE 1=1"
        params: list[Any] = []
        if search:
            sql += " AND (server_name LIKE ? OR host LIKE ? OR message LIKE ?)"
            params += [f"%{search}%"] * 3
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return [ConnectionRecord.from_row(r) for r in self.db.query(sql, params)]

    def clear(self) -> None:
        self.db.execute("DELETE FROM connection_history")

    def prune(self, days: int) -> None:
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        self.db.execute("DELETE FROM connection_history WHERE started_at < ?", (cutoff,))


class ActivityRepository:
    def __init__(self, db: Database):
        self.db = db

    def log(self, category: str, message: str, level: str = "info", server_id: int | None = None) -> ActivityEntry:
        ts = now_iso()
        cur = self.db.execute(
            "INSERT INTO activity_logs (ts, level, category, message, server_id) VALUES (?,?,?,?,?)",
            (ts, level, category, message[:1000], server_id))
        return ActivityEntry(ts=ts, level=level, category=category, message=message,
                             server_id=server_id, id=cur.lastrowid)

    def recent(self, limit: int = 100, search: str = "", level: str | None = None) -> list[ActivityEntry]:
        sql = "SELECT * FROM activity_logs WHERE 1=1"
        params: list[Any] = []
        if search:
            sql += " AND (message LIKE ? OR category LIKE ?)"
            params += [f"%{search}%"] * 2
        if level:
            sql += " AND level = ?"
            params.append(level)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return [ActivityEntry.from_row(r) for r in self.db.query(sql, params)]

    def clear(self) -> None:
        self.db.execute("DELETE FROM activity_logs")

    def prune(self, days: int) -> None:
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        self.db.execute("DELETE FROM activity_logs WHERE ts < ?", (cutoff,))


class MonitoringRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, s: MonitoringSnapshot) -> int:
        cols = MonitoringSnapshot.DB_FIELDS
        vals = [getattr(s, c) for c in cols]
        vals[cols.index("ssh_ok")] = int(s.ssh_ok)
        cur = self.db.execute(
            f"INSERT INTO monitoring_snapshots ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", vals)
        return int(cur.lastrowid)  # type: ignore[arg-type]

    def history(self, server_id: int, since: datetime | None = None, limit: int = 5000) -> list[MonitoringSnapshot]:
        sql = "SELECT * FROM monitoring_snapshots WHERE server_id = ?"
        params: list[Any] = [server_id]
        if since:
            sql += " AND ts >= ?"
            params.append(since.isoformat(timespec="seconds"))
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(limit)
        rows = self.db.query(sql, params)
        return [MonitoringSnapshot.from_row(r) for r in reversed(rows)]

    def latest(self, server_id: int) -> MonitoringSnapshot | None:
        row = self.db.query_one(
            "SELECT * FROM monitoring_snapshots WHERE server_id = ? ORDER BY id DESC LIMIT 1", (server_id,))
        return MonitoringSnapshot.from_row(row) if row else None

    def latest_all(self) -> dict[int, MonitoringSnapshot]:
        rows = self.db.query(
            "SELECT m.* FROM monitoring_snapshots m JOIN (SELECT server_id, MAX(id) AS mid FROM monitoring_snapshots"
            " WHERE ssh_ok = 1 GROUP BY server_id) x ON m.id = x.mid")
        return {r["server_id"]: MonitoringSnapshot.from_row(r) for r in rows}

    def prune(self, days: int) -> int:
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        return self.db.execute("DELETE FROM monitoring_snapshots WHERE ts < ?", (cutoff,)).rowcount

    def clear(self, server_id: int | None = None) -> None:
        if server_id is None:
            self.db.execute("DELETE FROM monitoring_snapshots")
        else:
            self.db.execute("DELETE FROM monitoring_snapshots WHERE server_id = ?", (server_id,))


class SnippetRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, s: Snippet) -> Snippet:
        ts = now_iso()
        cur = self.db.execute("INSERT INTO snippets (name, command, created_at, updated_at) VALUES (?, ?, ?, ?)",
                              (s.name.strip(), s.command, ts, ts))
        return self.get(cur.lastrowid)  # type: ignore[arg-type,return-value]

    def update(self, s: Snippet) -> Snippet:
        if s.id is None:
            raise ValueError("Snippet has no id")
        self.db.execute("UPDATE snippets SET name = ?, command = ?, updated_at = ? WHERE id = ?",
                        (s.name.strip(), s.command, now_iso(), s.id))
        return self.get(s.id)  # type: ignore[return-value]

    def delete(self, snippet_id: int) -> None:
        self.db.execute("DELETE FROM snippets WHERE id = ?", (snippet_id,))

    def get(self, snippet_id: int) -> Snippet | None:
        row = self.db.query_one("SELECT * FROM snippets WHERE id = ?", (snippet_id,))
        return Snippet.from_row(row) if row else None

    def list(self, search: str = "") -> list[Snippet]:
        sql, params = "SELECT * FROM snippets", []
        if search.strip():
            term = search.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_")
            like = f"%{term}%"
            sql += " WHERE name LIKE ? ESCAPE '!' OR command LIKE ? ESCAPE '!'"
            params = [like, like]
        return [Snippet.from_row(r) for r in self.db.query(sql + " ORDER BY name COLLATE NOCASE, id", params)]

    def count(self) -> int:
        return int(self.db.query_one("SELECT COUNT(*) FROM snippets")[0])


class TunnelRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, t: Tunnel) -> Tunnel:
        cur = self.db.execute(
            "INSERT INTO tunnels (name, server_id, local_port, remote_host, remote_port, share_on_lan, auto_start, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (t.name.strip(), t.server_id, t.local_port, t.remote_host.strip(), t.remote_port, int(t.share_on_lan),
             int(t.auto_start), now_iso()))
        return self.get(cur.lastrowid)  # type: ignore[arg-type,return-value]

    def update(self, t: Tunnel) -> Tunnel:
        if t.id is None:
            raise ValueError("Tunnel has no id")
        self.db.execute(
            "UPDATE tunnels SET name = ?, server_id = ?, local_port = ?, remote_host = ?, remote_port = ?, "
            "share_on_lan = ?, auto_start = ? WHERE id = ?",
            (t.name.strip(), t.server_id, t.local_port, t.remote_host.strip(), t.remote_port, int(t.share_on_lan),
             int(t.auto_start), t.id))
        return self.get(t.id)  # type: ignore[return-value]

    def delete(self, tunnel_id: int) -> None:
        self.db.execute("DELETE FROM tunnels WHERE id = ?", (tunnel_id,))

    def get(self, tunnel_id: int) -> Tunnel | None:
        row = self.db.query_one("SELECT * FROM tunnels WHERE id = ?", (tunnel_id,))
        return Tunnel.from_row(row) if row else None

    def list(self) -> list[Tunnel]:
        return [Tunnel.from_row(r) for r in self.db.query("SELECT * FROM tunnels ORDER BY name COLLATE NOCASE, id")]


def _like_prefix(text: str) -> str:
    """LIKE pattern matching ``text`` literally as a prefix (use with ESCAPE '!')."""
    return text.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


class CommandHistoryRepository:
    """Commands typed in terminal sessions, used for autocomplete suggestions.

    ``scope`` is either a server id (SSH sessions; suggestions fall back to other servers) or
    ``"local:<shell>"`` for local CMD/PowerShell sessions (kept separately per shell).
    """

    MAX_PER_SERVER = 2000

    def __init__(self, db: Database):
        self.db = db
        self._last_ts = datetime.min

    def _stamp(self) -> str:
        # Windows' clock can return the same value for quick successive calls; keep order strict.
        now = datetime.now()
        if now <= self._last_ts:
            now = self._last_ts + timedelta(microseconds=1)
        self._last_ts = now
        return now.isoformat(timespec="microseconds")

    @staticmethod
    def _local(scope: int | str | None) -> str | None:
        if isinstance(scope, str):
            if not scope.startswith("local:") or len(scope) <= 6:
                raise ValueError(f"invalid history scope: {scope!r}")
            return scope[6:]
        return None

    # Commands that still look like they carry a secret after redaction are not kept at all.
    _SECRET_HINTS = re.compile(
        r"(?i)(?:^|[\s;|&(])(?:mysql\w*|mariadb[\w-]*|sshpass)\b[^;|&]*\s-p\S"   # mysql -pSecret, sshpass -pX
        r"|password\s*[=:]|--password[\s=]\S|\w*token\s*=|authorization\s*:")

    @classmethod
    def looks_secret(cls, command: str) -> bool:
        return bool(cls._SECRET_HINTS.search(command))

    def record(self, scope: int | str, command: str) -> None:
        from app.core.logging_setup import redact
        command = redact(command)
        if self.looks_secret(command):
            return                       # never store e.g. "mysql -pS3cret" or "curl -H 'Authorization: …'"
        shell = self._local(scope)
        if shell is None:
            table, col, key = "command_history", "server_id", scope
        else:
            table, col, key = "local_command_history", "shell", shell
        self.db.execute(
            f"INSERT INTO {table} ({col}, command, last_used_at) VALUES (?, ?, ?) "
            f"ON CONFLICT({col}, command) DO UPDATE SET use_count = use_count + 1, "
            "last_used_at = excluded.last_used_at",
            (key, command, self._stamp()))
        self.db.execute(
            f"DELETE FROM {table} WHERE {col} = ? AND id NOT IN ("
            f"SELECT id FROM {table} WHERE {col} = ? ORDER BY last_used_at DESC LIMIT ?)",
            (key, key, self.MAX_PER_SERVER))

    def suggest(self, scope: int | str | None, prefix: str, limit: int = 8) -> list[str]:
        """Commands starting with ``prefix`` (case-sensitive, like a shell), most recent first.
        For a server, its own commands come first, then the same command used on other servers."""
        if not prefix:
            return []
        shell = self._local(scope)
        if shell is not None:
            rows = self.db.query(
                "SELECT command FROM local_command_history WHERE shell = ? AND command LIKE ? ESCAPE '!' "
                "AND command != ? AND substr(command, 1, ?) = ? ORDER BY last_used_at DESC LIMIT ?",
                (shell, _like_prefix(prefix), prefix, len(prefix), prefix, limit))
            return [r["command"] for r in rows]
        rows = self.db.query(
            "SELECT command, MAX(server_id IS ?) AS mine, MAX(last_used_at) AS used FROM command_history "
            "WHERE command LIKE ? ESCAPE '!' AND command != ? AND substr(command, 1, ?) = ? "
            "GROUP BY command ORDER BY mine DESC, used DESC LIMIT ?",
            (scope, _like_prefix(prefix), prefix, len(prefix), prefix, limit))
        return [r["command"] for r in rows]

    def count(self, scope: int | str | None = None) -> int:
        if scope is None:
            return int(self.db.query_one("SELECT (SELECT COUNT(*) FROM command_history) + "
                                         "(SELECT COUNT(*) FROM local_command_history)")[0])
        shell = self._local(scope)
        if shell is not None:
            return int(self.db.query_one("SELECT COUNT(*) FROM local_command_history WHERE shell = ?",
                                         (shell,))[0])
        return int(self.db.query_one("SELECT COUNT(*) FROM command_history WHERE server_id = ?", (scope,))[0])

    def delete(self, scope: int | str | None, command: str) -> None:
        shell = self._local(scope)
        if shell is not None:
            self.db.execute("DELETE FROM local_command_history WHERE shell = ? AND command = ?", (shell, command))
        elif scope is None:
            self.db.execute("DELETE FROM command_history WHERE command = ?", (command,))
            self.db.execute("DELETE FROM local_command_history WHERE command = ?", (command,))
        else:
            self.db.execute("DELETE FROM command_history WHERE server_id = ? AND command = ?", (scope, command))

    def clear(self, scope: int | str | None = None) -> None:
        shell = self._local(scope)
        if shell is not None:
            self.db.execute("DELETE FROM local_command_history WHERE shell = ?", (shell,))
        elif scope is None:
            self.db.execute("DELETE FROM command_history")
            self.db.execute("DELETE FROM local_command_history")
        else:
            self.db.execute("DELETE FROM command_history WHERE server_id = ?", (scope,))


class SettingsRepository:
    """Typed key/value settings stored as JSON."""

    DEFAULTS: dict[str, Any] = {
        "theme": "dark",
        "startup_intro": True,
        "openssh_dir": "",
        "known_hosts_file": "",
        "strict_host_key_checking": "yes",
        "default_connect_timeout": 10,
        "server_alive_interval": 30,
        "monitor_interval": 10,
        "status_probe_interval": 60,
        "history_retention_days": 90,
        "monitoring_retention_days": 7,
        "terminal_font_family": "Cascadia Mono",
        "terminal_font_size": 13,
        "terminal_scrollback": 5000,
        "terminal_copy_on_select": False,
        "terminal_snippets_visible": False,
        "terminal_suggestions": True,
        "terminal_default_profile": "powershell",
        "terminal_engine": "auto",              # "auto" | "python" | "rust" (app/terminal/engine/config.py)
        "terminal_engine_fallback": True,       # use the Python engine if the Rust engine cannot start
        "terminal_rust_enabled": True,
        "terminal_native_ssh": False,           # experimental: Rust SSH client instead of ssh.exe
        "ai_max_retries": 2,
        "ai_fallback_enabled": False,
        "ai_command_execution": "ask",        # "ask" (approve each command) or "disabled"
        "ai_include_terminal_context": True,
        "ai_error_hints": True,               # show "Explain error" in terminal panes
        "terminal_side_tab": "snippets",
        "terminal_color_scheme": "auto",
        "launcher_shell": "cmd",          # shell opened by "termora" / "Open in Termora"
        "confirm_on_close_sessions": True,
        "sftp_show_hidden": False,
        "sftp_quick_access_visible": True,
        "sftp_local_view": "details",            # "details" or "icons" (Large icons, grouped by date)
        "sftp_remote_visible": True,             # Remote pane shown next to the Local pane
        "sftp_pinned_folders": [],
        "share_files": [],                       # LAN Share: files offered to other devices
        "share_allow_uploads": False,    # new installs; a saved choice is kept
        "share_receive_dir": "",                 # "" = Downloads\Termora Received
        "share_port": 8765,
        "share_upload_quota_gb": 20,             # LAN Share: total GB received per sharing session
        "share_loclx_path": "",                  # loclx.exe chosen in Settings → Internet Sharing
        "keys_directory": "",
        # Remote Devices (Android / ADB)
        "adb_path": "",                          # "" = auto-detect
        "scrcpy_path": "",
        "adb_auto_detect": True,                 # watch for USB / Wi-Fi devices while Termora runs
        "adb_use_server_socket": True,           # list devices via the ADB server socket (no adb.exe per scan)
        "adb_transfer_concurrency": 2,           # simultaneous transfers per device
        "adb_dashboard_sort": "status",          # status | name | recent | battery
        "adb_dashboard_group": True,             # group cards by connection
        "adb_keep_awake": True,                  # raise the phone's screen timeout while its screen is shown
        "adb_saved_screen_timeouts": {},         # originals to restore (serial -> ms), survives a crash
        "adb_media_dir": "",                     # "" = Pictures\Termora (screenshots, recordings)
        "adb_record_bitrate_mbps": 8,
        "adb_record_seconds": 180,               # Android's screenrecord maximum
        "notify_toasts": True,                   # pop-up toast for device notifications
        "notify_muted_categories": [],           # notification categories without a toast
        "scrcpy_side_toolbar": True,             # dock a control toolbar to the right of the screen window
        "scrcpy_tile_windows": True,             # place several screen windows side by side
        "scrcpy_auto_recover": True,             # reopen the screen when a device comes back
        "adb_poll_seconds": 2,
        "adb_info_refresh_seconds": 30,          # battery / storage refresh for connected devices
        "adb_auto_reconnect": True,              # reconnect remembered Wi-Fi devices
        "adb_default_connection": "usb",         # preferred device when several are connected: usb | wifi
        "adb_remote_start_dir": "/sdcard",
        "adb_download_dir": "",                  # "" = Downloads\Termora Devices
        "adb_confirm_overwrite": True,
        "adb_transfer_retention_days": 90,
        "adb_logcat_max_lines": 20000,
        "adb_logcat_tail": 500,
        "adb_card_view": "grid",
        "scrcpy_audio": True,
        "scrcpy_stay_awake": True,
        "scrcpy_turn_screen_off": False,
        "scrcpy_show_touches": False,
        "scrcpy_always_on_top": False,
        "scrcpy_max_size": 0,
        "scrcpy_bitrate_mbps": 8,
        "scrcpy_max_fps": 0,
        # Plugin Store (GitHub registry) and plugin isolation
        "plugin_store_registry_url": "https://raw.githubusercontent.com/Tanvir-yzu/Termora-Plugin-Registry/main/"
                                     "catalog/v1/index.json",
        "app_auto_update": True,
        "plugin_store_auto_refresh": True,        # refresh the catalog when the store opens / every N hours
        "plugin_store_refresh_hours": 12,
        "plugin_store_timeout": 20,               # seconds per network request
        "plugin_store_max_download_mb": 20,       # never above the plugin archive limit (20 MB)
        "plugin_store_community_policy": "block",  # block | allow_reviewed | allow_all (when no OS sandbox)
        "plugin_store_show_unreviewed": True,
        "plugin_store_github_user": "",           # Developer Center → submission status
        "plugin_sandbox_enabled": True,           # use bubblewrap on Linux when it works
        "nav_devices_expanded": True,             # sidebar: Remote Devices sub-items folded open
    }

    def __init__(self, db: Database):
        self.db = db
        self._cache: dict[str, Any] = {}
        for row in self.db.query("SELECT key, value FROM settings"):
            try:
                self._cache[row["key"]] = json.loads(row["value"])
            except ValueError:
                continue

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._cache:
            return self._cache[key]
        if default is not None:
            return default
        return self.DEFAULTS.get(key)

    def set(self, key: str, value: Any) -> None:
        self.db.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, json.dumps(value)))
        self._cache[key] = value

    def all(self) -> dict[str, Any]:
        out = dict(self.DEFAULTS)
        out.update(self._cache)
        return out

    def reload(self) -> None:
        self.__init__(self.db)  # type: ignore[misc]
