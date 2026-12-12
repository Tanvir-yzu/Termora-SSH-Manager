"""SQLite access layer: connection management, migrations, transactions, backup/restore.

A single connection is shared by the UI thread and background workers; all
access is serialised through a re-entrant lock which keeps SQLite usage safe
while avoiding "database is locked" surprises.
"""
from __future__ import annotations

import logging
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Sequence

from app.core.errors import DatabaseError

log = logging.getLogger(__name__)

MIGRATIONS: list[tuple[int, str]] = [
    (1, """
    CREATE TABLE IF NOT EXISTS ssh_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        key_type TEXT NOT NULL DEFAULT '',
        bits INTEGER,
        private_key_path TEXT NOT NULL UNIQUE,
        public_key_path TEXT,
        fingerprint TEXT NOT NULL DEFAULT '',
        comment TEXT NOT NULL DEFAULT '',
        has_passphrase INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS servers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        host TEXT NOT NULL,
        port INTEGER NOT NULL DEFAULT 22 CHECK (port BETWEEN 1 AND 65535),
        username TEXT NOT NULL,
        auth_method TEXT NOT NULL CHECK (auth_method IN ('key', 'agent', 'password')),
        key_id INTEGER REFERENCES ssh_keys(id) ON DELETE SET NULL,
        private_key_path TEXT NOT NULL DEFAULT '',
        group_name TEXT NOT NULL DEFAULT 'Default',
        description TEXT NOT NULL DEFAULT '',
        extra_options TEXT NOT NULL DEFAULT '',
        connect_timeout INTEGER NOT NULL DEFAULT 10 CHECK (connect_timeout BETWEEN 1 AND 300),
        keepalive_interval INTEGER NOT NULL DEFAULT 30,
        favorite INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_connected_at TEXT
    );
    CREATE INDEX IF NOT EXISTS ix_servers_group ON servers(group_name);

    CREATE TABLE IF NOT EXISTS connection_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        server_id INTEGER REFERENCES servers(id) ON DELETE SET NULL,
        server_name TEXT NOT NULL,
        host TEXT NOT NULL,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        started_at TEXT NOT NULL,
        ended_at TEXT,
        duration_seconds REAL
    );
    CREATE INDEX IF NOT EXISTS ix_history_started ON connection_history(started_at);

    CREATE TABLE IF NOT EXISTS monitoring_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        ts TEXT NOT NULL,
        ssh_ok INTEGER NOT NULL,
        latency_ms REAL,
        cpu_percent REAL,
        mem_total_kb INTEGER,
        mem_used_kb INTEGER,
        mem_percent REAL,
        swap_percent REAL,
        disk_total_kb INTEGER,
        disk_used_kb INTEGER,
        disk_percent REAL,
        net_rx_bytes INTEGER,
        net_tx_bytes INTEGER,
        net_rx_rate REAL,
        net_tx_rate REAL,
        load1 REAL,
        load5 REAL,
        load15 REAL,
        uptime_seconds REAL,
        cpu_count INTEGER,
        error TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS ix_snap_server_ts ON monitoring_snapshots(server_id, ts);

    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS activity_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        level TEXT NOT NULL,
        category TEXT NOT NULL,
        message TEXT NOT NULL,
        server_id INTEGER REFERENCES servers(id) ON DELETE SET NULL
    );
    CREATE INDEX IF NOT EXISTS ix_activity_ts ON activity_logs(ts);
    """),
    (2, """
    CREATE TABLE IF NOT EXISTS snippets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        command TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_snippets_name ON snippets(name COLLATE NOCASE);
    """),
    (3, """
    CREATE TABLE IF NOT EXISTS command_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        command TEXT NOT NULL,
        use_count INTEGER NOT NULL DEFAULT 1,
        last_used_at TEXT NOT NULL,
        UNIQUE (server_id, command)
    );
    CREATE INDEX IF NOT EXISTS ix_cmdhist_server_used ON command_history(server_id, last_used_at);
    """),
    (4, """
    CREATE TABLE IF NOT EXISTS local_command_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        shell TEXT NOT NULL,
        command TEXT NOT NULL,
        use_count INTEGER NOT NULL DEFAULT 1,
        last_used_at TEXT NOT NULL,
        UNIQUE (shell, command)
    );
    CREATE INDEX IF NOT EXISTS ix_localhist_shell_used ON local_command_history(shell, last_used_at);
    """),
    (5, """
    CREATE TABLE IF NOT EXISTS ai_provider_configs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL UNIQUE,
        provider_type TEXT NOT NULL,
        model_id TEXT NOT NULL DEFAULT '',
        base_url TEXT NOT NULL DEFAULT '',
        credential_ref TEXT NOT NULL DEFAULT '',
        headers_ref TEXT NOT NULL DEFAULT '',
        has_custom_headers INTEGER NOT NULL DEFAULT 0,
        timeout INTEGER NOT NULL DEFAULT 60 CHECK (timeout BETWEEN 1 AND 600),
        is_enabled INTEGER NOT NULL DEFAULT 1,
        is_default INTEGER NOT NULL DEFAULT 0,
        is_fallback INTEGER NOT NULL DEFAULT 0,
        allow_private_network INTEGER NOT NULL DEFAULT 0,
        max_output_tokens INTEGER NOT NULL DEFAULT 2048,
        temperature REAL,
        input_price_per_mtok REAL,
        output_price_per_mtok REAL,
        last_connection_status TEXT NOT NULL DEFAULT '',
        last_connection_message TEXT NOT NULL DEFAULT '',
        last_latency_ms REAL,
        last_tested_at TEXT,
        last_connected_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS ux_ai_single_default ON ai_provider_configs(is_default) WHERE is_default = 1;
    CREATE UNIQUE INDEX IF NOT EXISTS ux_ai_single_fallback ON ai_provider_configs(is_fallback) WHERE is_fallback = 1;

    CREATE TABLE IF NOT EXISTS ai_model_cache (
        config_id INTEGER NOT NULL REFERENCES ai_provider_configs(id) ON DELETE CASCADE,
        model_id TEXT NOT NULL,
        display_name TEXT NOT NULL DEFAULT '',
        context_length INTEGER,
        input_price_per_mtok REAL,
        output_price_per_mtok REAL,
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (config_id, model_id)
    );

    CREATE TABLE IF NOT EXISTS ai_request_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_id TEXT NOT NULL,
        config_id INTEGER REFERENCES ai_provider_configs(id) ON DELETE SET NULL,
        config_name TEXT NOT NULL,
        provider_type TEXT NOT NULL,
        model_id TEXT NOT NULL DEFAULT '',
        task TEXT NOT NULL DEFAULT 'chat',
        status TEXT NOT NULL,
        error_kind TEXT NOT NULL DEFAULT '',
        input_tokens INTEGER,
        output_tokens INTEGER,
        total_tokens INTEGER,
        reported_cost REAL,
        estimated_cost REAL,
        latency_ms REAL,
        fallback_from TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_ai_log_created ON ai_request_log(created_at);
    CREATE INDEX IF NOT EXISTS ix_ai_log_config ON ai_request_log(config_id, created_at);
    """),
    (6, """
    CREATE TABLE IF NOT EXISTS tunnels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        local_port INTEGER NOT NULL CHECK (local_port BETWEEN 1 AND 65535),
        remote_host TEXT NOT NULL DEFAULT 'localhost',
        remote_port INTEGER NOT NULL CHECK (remote_port BETWEEN 1 AND 65535),
        share_on_lan INTEGER NOT NULL DEFAULT 0,
        auto_start INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_tunnels_server ON tunnels(server_id);
    """),
    (7, """
    CREATE TABLE IF NOT EXISTS android_devices (
        serial TEXT PRIMARY KEY,
        nickname TEXT NOT NULL DEFAULT '',
        manufacturer TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        android_version TEXT NOT NULL DEFAULT '',
        connection TEXT NOT NULL DEFAULT 'usb',
        last_address TEXT NOT NULL DEFAULT '',
        auto_reconnect INTEGER NOT NULL DEFAULT 1,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS android_transfers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        serial TEXT NOT NULL,
        device_name TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL CHECK (direction IN ('upload', 'download')),
        local_path TEXT NOT NULL,
        remote_path TEXT NOT NULL,
        size INTEGER,
        status TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_android_transfers_created ON android_transfers(created_at);
    """),
    (8, """
    CREATE TABLE IF NOT EXISTS android_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        serial TEXT NOT NULL,
        device_name TEXT NOT NULL DEFAULT '',
        connection TEXT NOT NULL DEFAULT '',
        event TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_android_events_created ON android_events(created_at);
    CREATE INDEX IF NOT EXISTS ix_android_events_serial ON android_events(serial, created_at);
    """),
    (9, """
    ALTER TABLE android_devices ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE android_devices ADD COLUMN tags TEXT NOT NULL DEFAULT '[]';
    ALTER TABLE android_devices ADD COLUMN group_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE android_devices ADD COLUMN settings TEXT NOT NULL DEFAULT '{}';
    CREATE TABLE IF NOT EXISTS android_device_groups (
        name TEXT PRIMARY KEY,
        color TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS android_installs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        serial TEXT NOT NULL,
        device_name TEXT NOT NULL DEFAULT '',
        apk_path TEXT NOT NULL DEFAULT '',
        package TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL CHECK (action IN ('install', 'uninstall')),
        status TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_android_installs_created ON android_installs(created_at);
    CREATE TABLE IF NOT EXISTS android_media (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        serial TEXT NOT NULL,
        device_name TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL CHECK (kind IN ('screenshot', 'recording')),
        path TEXT NOT NULL,
        size INTEGER,
        duration REAL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_android_media_serial ON android_media(serial, created_at);
    CREATE TABLE IF NOT EXISTS automation_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        steps TEXT NOT NULL DEFAULT '[]',
        targets TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS automation_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER REFERENCES automation_tasks(id) ON DELETE SET NULL,
        task_name TEXT NOT NULL,
        status TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        summary TEXT NOT NULL DEFAULT '',
        log TEXT NOT NULL DEFAULT '[]'
    );
    CREATE INDEX IF NOT EXISTS ix_automation_runs_started ON automation_runs(started_at);
    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        category TEXT NOT NULL,
        title TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        level TEXT NOT NULL DEFAULT 'info',
        serial TEXT NOT NULL DEFAULT '',
        read INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_notifications_created ON notifications(created_at);
    """),
    (10, """
    CREATE TABLE IF NOT EXISTS plugins (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        version TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        author TEXT NOT NULL DEFAULT '',
        api_version INTEGER NOT NULL,
        path TEXT NOT NULL,
        manifest TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'zip',
        enabled INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        installed_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS plugin_permissions (
        plugin_id TEXT NOT NULL REFERENCES plugins(id) ON DELETE CASCADE,
        permission TEXT NOT NULL,
        granted INTEGER NOT NULL DEFAULT 0,
        decided_at TEXT,
        PRIMARY KEY (plugin_id, permission)
    );
    CREATE TABLE IF NOT EXISTS plugin_settings (
        plugin_id TEXT NOT NULL REFERENCES plugins(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        value TEXT NOT NULL,
        PRIMARY KEY (plugin_id, key)
    );
    CREATE TABLE IF NOT EXISTS plugin_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plugin_id TEXT NOT NULL,
        level TEXT NOT NULL,
        message TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_plugin_logs ON plugin_logs(plugin_id, id);
    """),
    # Plugin Store (GitHub registry). Additive only: the v10 plugin tables are untouched apart from a new
    # nullable-default column. `plugins` stays the record of what is installed; `installed_plugins` adds the
    # store provenance (registry, release, digest, previous version for rollback) for store installs.
    (11, """
    CREATE TABLE IF NOT EXISTS plugin_sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        catalog_url TEXT NOT NULL UNIQUE,
        enabled INTEGER NOT NULL DEFAULT 1,
        is_default INTEGER NOT NULL DEFAULT 0,
        etag TEXT NOT NULL DEFAULT '',
        catalog_generated_at TEXT NOT NULL DEFAULT '',
        last_fetch_at TEXT,
        last_success_at TEXT,
        last_error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS plugin_catalog_cache (
        source_id INTEGER NOT NULL REFERENCES plugin_sources(id) ON DELETE CASCADE,
        plugin_id TEXT NOT NULL,
        version TEXT NOT NULL,
        channel TEXT NOT NULL,
        verification TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        name TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '',
        data TEXT NOT NULL,
        cached_at TEXT NOT NULL,
        PRIMARY KEY (source_id, plugin_id)
    );
    CREATE INDEX IF NOT EXISTS ix_plugin_catalog_plugin ON plugin_catalog_cache(plugin_id);
    CREATE INDEX IF NOT EXISTS ix_plugin_catalog_channel ON plugin_catalog_cache(channel, status);
    CREATE TABLE IF NOT EXISTS installed_plugins (
        plugin_id TEXT PRIMARY KEY REFERENCES plugins(id) ON DELETE CASCADE,
        source_id INTEGER REFERENCES plugin_sources(id) ON DELETE SET NULL,
        channel TEXT NOT NULL,
        verification TEXT NOT NULL,
        repository TEXT NOT NULL,
        release_tag TEXT NOT NULL,
        asset_name TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        files_digest TEXT NOT NULL DEFAULT '',
        version TEXT NOT NULL,
        previous_version TEXT NOT NULL DEFAULT '',
        previous_sha256 TEXT NOT NULL DEFAULT '',
        previous_release_tag TEXT NOT NULL DEFAULT '',
        previous_files_digest TEXT NOT NULL DEFAULT '',
        acknowledged_unsandboxed INTEGER NOT NULL DEFAULT 0,
        installed_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_installed_plugins_source ON installed_plugins(source_id);
    CREATE TABLE IF NOT EXISTS plugin_install_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plugin_id TEXT NOT NULL,
        action TEXT NOT NULL,
        from_version TEXT NOT NULL DEFAULT '',
        to_version TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        sha256 TEXT NOT NULL DEFAULT '',
        success INTEGER NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_plugin_install_history ON plugin_install_history(plugin_id, id);
    CREATE TABLE IF NOT EXISTS plugin_runtime_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plugin_id TEXT NOT NULL,
        event TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        sandbox TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_plugin_runtime_logs ON plugin_runtime_logs(plugin_id, id);
    ALTER TABLE plugin_permissions ADD COLUMN scope TEXT NOT NULL DEFAULT '';
    """),
]

# Reverse migrations, where practical: version -> SQL that undoes it (see Database.downgrade).
DOWNGRADES: dict[int, str] = {
    11: """
    ALTER TABLE plugin_permissions DROP COLUMN scope;
    DROP TABLE IF EXISTS plugin_runtime_logs;
    DROP TABLE IF EXISTS plugin_install_history;
    DROP TABLE IF EXISTS installed_plugins;
    DROP TABLE IF EXISTS plugin_catalog_cache;
    DROP TABLE IF EXISTS plugin_sources;
    """,
    10: """
    DROP TABLE IF EXISTS plugin_logs;
    DROP TABLE IF EXISTS plugin_settings;
    DROP TABLE IF EXISTS plugin_permissions;
    DROP TABLE IF EXISTS plugins;
    """,
    9: """
    DROP TABLE IF EXISTS notifications;
    DROP TABLE IF EXISTS automation_runs;
    DROP TABLE IF EXISTS automation_tasks;
    DROP TABLE IF EXISTS android_media;
    DROP TABLE IF EXISTS android_installs;
    DROP TABLE IF EXISTS android_device_groups;
    ALTER TABLE android_devices DROP COLUMN settings;
    ALTER TABLE android_devices DROP COLUMN group_name;
    ALTER TABLE android_devices DROP COLUMN tags;
    ALTER TABLE android_devices DROP COLUMN favorite;
    """,
    8: "DROP TABLE IF EXISTS android_events;",
    7: "DROP TABLE IF EXISTS android_transfers; DROP TABLE IF EXISTS android_devices;",
    6: "DROP TABLE IF EXISTS tunnels;",
    5: """
    DROP TABLE IF EXISTS ai_request_log;
    DROP TABLE IF EXISTS ai_model_cache;
    DROP TABLE IF EXISTS ai_provider_configs;
    """,
}

SCHEMA_VERSION = MIGRATIONS[-1][0]
REQUIRED_TABLES = {"servers", "ssh_keys", "connection_history", "monitoring_snapshots",
                   "settings", "activity_logs"}


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path) if str(path) != ":memory:" else path
        self._lock = threading.RLock()
        self._conn = self._open()
        self.migrate()

    # -- connection ----------------------------------------------------------
    def _open(self) -> sqlite3.Connection:
        try:
            if isinstance(self.path, Path):
                self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=15,
                                   isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if isinstance(self.path, Path):
                conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            return conn
        except sqlite3.Error as e:
            raise DatabaseError(f"Could not open database: {e}") from e

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    # -- migrations ------------------------------------------------------------
    def schema_version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> None:
        with self._lock:
            current = self.schema_version()
            for version, sql in MIGRATIONS:
                if version <= current:
                    continue
                log.info("Applying database migration %s", version)
                try:
                    self._conn.execute("BEGIN")
                    for stmt in _split_sql(sql):
                        self._conn.execute(stmt)
                    self._conn.execute(f"PRAGMA user_version = {int(version)}")
                    self._conn.execute("COMMIT")
                except sqlite3.Error as e:
                    self._conn.execute("ROLLBACK")
                    raise DatabaseError(f"Database migration {version} failed: {e}") from e

    def downgrade(self, to_version: int) -> None:
        """Undo migrations above ``to_version`` (only those with a DOWNGRADES entry)."""
        with self._lock:
            current = self.schema_version()
            for version in range(current, to_version, -1):
                sql = DOWNGRADES.get(version)
                if sql is None:
                    raise DatabaseError(f"Migration {version} cannot be reversed automatically.")
                log.warning("Reverting database migration %s", version)
                try:
                    self._conn.execute("BEGIN")
                    for stmt in _split_sql(sql):
                        self._conn.execute(stmt)
                    self._conn.execute(f"PRAGMA user_version = {int(version) - 1}")
                    self._conn.execute("COMMIT")
                except sqlite3.Error as e:
                    self._conn.execute("ROLLBACK")
                    raise DatabaseError(f"Reverting migration {version} failed: {e}") from e

    # -- queries -----------------------------------------------------------------
    def execute(self, sql: str, params: Sequence[Any] | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            try:
                return self._conn.execute(sql, params)
            except sqlite3.IntegrityError as e:
                raise DatabaseError(_integrity_message(e)) from e
            except sqlite3.Error as e:
                raise DatabaseError(f"Database error: {e}") from e

    def query(self, sql: str, params: Sequence[Any] | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Sequence[Any] | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.execute(sql, params).fetchone()

    @contextmanager
    def transaction(self) -> Iterator["Database"]:
        """Atomic block. Re-entrant: nested blocks join the outermost transaction (only it commits;
        an exception anywhere rolls back everything)."""
        with self._lock:
            depth = getattr(self, "_tx_depth", 0)
            if depth:
                self._tx_depth = depth + 1
                try:
                    yield self
                finally:
                    self._tx_depth = depth
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield self
            except BaseException:
                self._tx_depth = 0
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._tx_depth = 0
                self._conn.execute("COMMIT")

    # -- backup / restore ----------------------------------------------------------
    def backup(self, dest: Path | str) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            try:
                target = sqlite3.connect(str(dest))
                with target:
                    self._conn.backup(target)
                target.close()
            except sqlite3.Error as e:
                raise DatabaseError(f"Backup failed: {e}") from e
        log.info("Database backed up to %s", dest)
        return dest

    @staticmethod
    def validate_backup(src: Path | str) -> None:
        src = Path(src)
        if not src.is_file():
            raise DatabaseError("Backup file does not exist.")
        try:
            conn = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
            try:
                ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                version = conn.execute("PRAGMA user_version").fetchone()[0]
            finally:
                conn.close()
        except sqlite3.Error as e:
            raise DatabaseError(f"Not a valid Termora backup: {e}") from e
        if ok != "ok":
            raise DatabaseError(f"Backup failed integrity check: {ok}")
        if not REQUIRED_TABLES.issubset(tables):
            raise DatabaseError("Backup file is not a Termora database.")
        if version > SCHEMA_VERSION:
            raise DatabaseError("Backup was created by a newer version of Termora.")
        Database._validate_backup_servers(src)

    @staticmethod
    def _validate_backup_servers(src: Path) -> None:
        """Server rows end up on the ssh command line: a backup is only restored if every row passes the same
        checks as the server dialog (a crafted backup could otherwise smuggle in options or hosts)."""
        from app.core.errors import ValidationError
        from app.security.validation import (parse_extra_options, validate_host, validate_port,
                                             validate_username)
        try:
            conn = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
            try:
                rows = conn.execute("SELECT name, host, port, username, extra_options FROM servers").fetchall()
            finally:
                conn.close()
        except sqlite3.Error as e:
            raise DatabaseError(f"Not a valid Termora backup: {e}") from e
        bad: list[str] = []
        for name, host, port, username, extra in rows:
            try:
                validate_host(str(host or ""))
                validate_port(port)
                validate_username(str(username or ""))
                parse_extra_options(str(extra or ""))
            except ValidationError as e:
                bad.append(f"{str(name)[:60]}: {e.user_message}")
        if bad:
            raise DatabaseError("The backup was not restored: these saved servers have settings Termora does not "
                                "allow (" + "; ".join(bad[:5]) + (" …" if len(bad) > 5 else "") + ").")

    def restore(self, src: Path | str) -> None:
        """Replace the live database content with ``src`` (after validation).
        A safety copy of the current database is made first."""
        self.validate_backup(src)
        if isinstance(self.path, Path):
            safety = self.path.with_name(f"pre_restore_{datetime.now():%Y%m%d_%H%M%S}.db")
            self.backup(safety)
        with self._lock:
            try:
                source = sqlite3.connect(str(src))
                source.backup(self._conn)
                source.close()
            except sqlite3.Error as e:
                raise DatabaseError(f"Restore failed: {e}") from e
            self._conn.execute("PRAGMA foreign_keys = ON")
        self.migrate()
        log.info("Database restored from %s", src)


def _split_sql(script: str) -> list[str]:
    return [s.strip() for s in script.split(";") if s.strip()]


def _integrity_message(e: sqlite3.IntegrityError) -> str:
    msg = str(e)
    if "UNIQUE" in msg and "servers.name" in msg:
        return "A server with this name already exists."
    if "UNIQUE" in msg and "private_key_path" in msg:
        return "This key is already registered."
    if "CHECK" in msg:
        return "A value is outside of the allowed range."
    return f"Database constraint violated: {msg}"


def copy_file(src: Path, dst: Path) -> None:  # small helper used by restore UI
    shutil.copy2(src, dst)
