"""SQLite access for the Plugin Store (migration v11).

* ``plugin_sources``: configured registries (the Settings URL is the default source) with ETag / fetch state
* ``plugin_catalog_cache``: last valid catalog per source, one row per plugin (kept apart from installs)
* ``installed_plugins``: store provenance of installed plugins (``plugins`` from v10 stays the install record)
* ``plugin_install_history``: every install / update / rollback / repair / uninstall attempt
* ``plugin_runtime_logs``: lifecycle events (started, stopped, crashed, blocked by policy, sandbox level)
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from app.database.db import Database, now_iso

log = logging.getLogger("termora.plugin_store")

MAX_HISTORY_ROWS = 5000
MAX_RUNTIME_ROWS_PER_PLUGIN = 1000


@dataclass
class Source:
    id: int
    name: str
    catalog_url: str
    enabled: bool
    is_default: bool
    etag: str
    catalog_generated_at: str
    last_fetch_at: str | None
    last_success_at: str | None
    last_error: str


@dataclass
class StoreInstall:
    plugin_id: str
    source_id: int | None
    channel: str
    verification: str
    repository: str
    release_tag: str
    asset_name: str
    sha256: str
    files_digest: str
    version: str
    previous_version: str
    previous_sha256: str
    previous_release_tag: str
    previous_files_digest: str
    acknowledged_unsandboxed: bool
    installed_at: str
    updated_at: str


class StoreRepository:
    def __init__(self, db: Database):
        self.db = db

    # -- sources ------------------------------------------------------------------------------------------
    def ensure_default_source(self, url: str) -> Source:
        """Make ``url`` the default source (created on first use; switching keeps the old row's cache apart)."""
        with self.db.transaction():
            row = self.db.query_one("SELECT id FROM plugin_sources WHERE catalog_url = ?", (url,))
            if row is None:
                self.db.execute("INSERT INTO plugin_sources (name, catalog_url, enabled, is_default, created_at) "
                                "VALUES (?, ?, 1, 0, ?)", ("Termora Plugin Registry", url, now_iso()))
            self.db.execute("UPDATE plugin_sources SET is_default = (catalog_url = ?)", (url,))
        return self.source_by_url(url)

    def source_by_url(self, url: str) -> Source:
        r = self.db.query_one("SELECT * FROM plugin_sources WHERE catalog_url = ?", (url,))
        return _source(r)

    def source(self, source_id: int) -> Source | None:
        r = self.db.query_one("SELECT * FROM plugin_sources WHERE id = ?", (source_id,))
        return _source(r) if r else None

    def sources(self) -> list[Source]:
        return [_source(r) for r in self.db.query("SELECT * FROM plugin_sources ORDER BY is_default DESC, id")]

    def record_fetch(self, source_id: int, *, ok: bool, etag: str | None = None, generated_at: str | None = None,
                     error: str = "") -> None:
        ts = now_iso()
        if ok:
            self.db.execute("UPDATE plugin_sources SET last_fetch_at = ?, last_success_at = ?, last_error = '', "
                            "etag = COALESCE(?, etag), catalog_generated_at = COALESCE(?, catalog_generated_at) "
                            "WHERE id = ?", (ts, ts, etag, generated_at, source_id))
        else:
            self.db.execute("UPDATE plugin_sources SET last_fetch_at = ?, last_error = ? WHERE id = ?",
                            (ts, error[:500], source_id))

    # -- catalog cache ------------------------------------------------------------------------------------
    def replace_catalog(self, source_id: int, entries: list[dict], *, etag: str, generated_at: str) -> None:
        """Atomically replace the cached catalog of a source (only ever called with validated entries)."""
        ts = now_iso()
        with self.db.transaction():
            self.db.execute("DELETE FROM plugin_catalog_cache WHERE source_id = ?", (source_id,))
            for e in entries:
                self.db.execute(
                    "INSERT INTO plugin_catalog_cache (source_id, plugin_id, version, channel, verification, status, "
                    "name, category, updated_at, data, cached_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (source_id, e["id"], e["version"], e["channel"], e["verification"], e.get("status", "active"),
                     e["name"], e.get("category", ""), e.get("updated_at", ""), json.dumps(e, sort_keys=True), ts))
            self.record_fetch(source_id, ok=True, etag=etag, generated_at=generated_at)

    def cached_entries(self, source_id: int) -> list[dict]:
        out = []
        for r in self.db.query("SELECT data FROM plugin_catalog_cache WHERE source_id = ? ORDER BY name COLLATE "
                               "NOCASE", (source_id,)):
            try:
                out.append(json.loads(r["data"]))
            except ValueError:
                continue
        return out

    def cached_count(self, source_id: int | None = None) -> int:
        if source_id is None:
            row = self.db.query_one("SELECT COUNT(*) FROM plugin_catalog_cache")
        else:
            row = self.db.query_one("SELECT COUNT(*) FROM plugin_catalog_cache WHERE source_id = ?", (source_id,))
        return int(row[0]) if row else 0

    def clear_catalog_cache(self) -> None:
        with self.db.transaction():
            self.db.execute("DELETE FROM plugin_catalog_cache")
            self.db.execute("UPDATE plugin_sources SET etag = '', catalog_generated_at = ''")

    # -- store installs -----------------------------------------------------------------------------------
    def store_install(self, plugin_id: str) -> StoreInstall | None:
        r = self.db.query_one("SELECT * FROM installed_plugins WHERE plugin_id = ?", (plugin_id,))
        return _install(r) if r else None

    def store_installs(self) -> dict[str, StoreInstall]:
        return {r["plugin_id"]: _install(r) for r in self.db.query("SELECT * FROM installed_plugins")}

    def upsert_store_install(self, plugin_id: str, *, source_id: int | None, channel: str, verification: str,
                             repository: str, release_tag: str, asset_name: str, sha256: str, files_digest: str,
                             version: str, keep_previous: bool, acknowledged_unsandboxed: bool) -> None:
        """Record where an installed plugin came from. With ``keep_previous`` the current values move to the
        previous_* columns (an update that can be rolled back)."""
        ts = now_iso()
        old = self.store_install(plugin_id)
        prev = (old.version, old.sha256, old.release_tag, old.files_digest) if (old and keep_previous) else \
            ((old.previous_version, old.previous_sha256, old.previous_release_tag, old.previous_files_digest)
             if old else ("", "", "", ""))
        self.db.execute(
            "INSERT INTO installed_plugins (plugin_id, source_id, channel, verification, repository, release_tag, "
            "asset_name, sha256, files_digest, version, previous_version, previous_sha256, previous_release_tag, "
            "previous_files_digest, acknowledged_unsandboxed, installed_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(plugin_id) DO UPDATE SET source_id = excluded.source_id, channel = excluded.channel, "
            "verification = excluded.verification, repository = excluded.repository, "
            "release_tag = excluded.release_tag, asset_name = excluded.asset_name, sha256 = excluded.sha256, "
            "files_digest = excluded.files_digest, version = excluded.version, "
            "previous_version = excluded.previous_version, previous_sha256 = excluded.previous_sha256, "
            "previous_release_tag = excluded.previous_release_tag, "
            "previous_files_digest = excluded.previous_files_digest, "
            "acknowledged_unsandboxed = excluded.acknowledged_unsandboxed, updated_at = excluded.updated_at",
            (plugin_id, source_id, channel, verification, repository, release_tag, asset_name, sha256, files_digest,
             version, *prev, int(acknowledged_unsandboxed), ts, ts))

    def swap_previous(self, plugin_id: str) -> None:
        """After a rollback: the previous version becomes current and vice versa."""
        self.db.execute(
            "UPDATE installed_plugins SET version = previous_version, previous_version = version, "
            "sha256 = previous_sha256, previous_sha256 = sha256, release_tag = previous_release_tag, "
            "previous_release_tag = release_tag, files_digest = previous_files_digest, "
            "previous_files_digest = files_digest, updated_at = ? WHERE plugin_id = ? AND previous_version != ''",
            (now_iso(), plugin_id))

    def clear_previous(self, plugin_id: str) -> None:
        self.db.execute("UPDATE installed_plugins SET previous_version = '', previous_sha256 = '', "
                        "previous_release_tag = '', previous_files_digest = '' WHERE plugin_id = ?", (plugin_id,))

    def set_acknowledged(self, plugin_id: str, value: bool) -> None:
        self.db.execute("UPDATE installed_plugins SET acknowledged_unsandboxed = ? WHERE plugin_id = ?",
                        (int(value), plugin_id))

    def set_verification(self, plugin_id: str, channel: str, verification: str) -> None:
        self.db.execute("UPDATE installed_plugins SET channel = ?, verification = ? WHERE plugin_id = ?",
                        (channel, verification, plugin_id))

    # -- history / runtime logs ---------------------------------------------------------------------------
    def add_history(self, plugin_id: str, action: str, *, from_version: str = "", to_version: str = "",
                    source: str = "", sha256: str = "", success: bool, message: str = "") -> None:
        try:
            cur = self.db.execute(
                "INSERT INTO plugin_install_history (plugin_id, action, from_version, to_version, source, sha256, "
                "success, message, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (plugin_id, action, from_version, to_version, source, sha256, int(success), message[:1000],
                 now_iso()))
            if cur.lastrowid and cur.lastrowid % 500 == 0:
                self.db.execute("DELETE FROM plugin_install_history WHERE id <= ?",
                                (cur.lastrowid - MAX_HISTORY_ROWS,))
        except Exception as e:  # noqa: BLE001 - history must never break an install
            log.warning("Install history not stored: %s", e)

    def history(self, plugin_id: str | None = None, limit: int = 200) -> list[dict]:
        if plugin_id:
            rows = self.db.query("SELECT * FROM plugin_install_history WHERE plugin_id = ? ORDER BY id DESC LIMIT ?",
                                 (plugin_id, limit))
        else:
            rows = self.db.query("SELECT * FROM plugin_install_history ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def add_runtime_event(self, plugin_id: str, event: str, detail: str = "", sandbox: str = "") -> None:
        try:
            cur = self.db.execute("INSERT INTO plugin_runtime_logs (plugin_id, event, detail, sandbox, created_at) "
                                  "VALUES (?, ?, ?, ?, ?)", (plugin_id, event, detail[:1000], sandbox, now_iso()))
            if cur.lastrowid and cur.lastrowid % 200 == 0:
                self.db.execute("DELETE FROM plugin_runtime_logs WHERE plugin_id = ? AND id <= ?",
                                (plugin_id, cur.lastrowid - MAX_RUNTIME_ROWS_PER_PLUGIN * 4))
        except Exception as e:  # noqa: BLE001
            log.debug("Runtime event not stored: %s", e)

    def runtime_events(self, plugin_id: str, limit: int = 200) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM plugin_runtime_logs WHERE plugin_id = ? "
                                               "ORDER BY id DESC LIMIT ?", (plugin_id, limit))]


def _source(r) -> Source:
    return Source(r["id"], r["name"], r["catalog_url"], bool(r["enabled"]), bool(r["is_default"]), r["etag"],
                  r["catalog_generated_at"], r["last_fetch_at"], r["last_success_at"], r["last_error"])


def _install(r) -> StoreInstall:
    return StoreInstall(r["plugin_id"], r["source_id"], r["channel"], r["verification"], r["repository"],
                        r["release_tag"], r["asset_name"], r["sha256"], r["files_digest"], r["version"],
                        r["previous_version"], r["previous_sha256"], r["previous_release_tag"],
                        r["previous_files_digest"], bool(r["acknowledged_unsandboxed"]), r["installed_at"],
                        r["updated_at"])
