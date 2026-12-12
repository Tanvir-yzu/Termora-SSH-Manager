"""Migration v11 (Plugin Store tables): additive upgrade from v10 with data preserved, constraints, downgrade,
backups."""
from __future__ import annotations

import json

import pytest

from app.core.errors import DatabaseError
from app.database.db import MIGRATIONS, SCHEMA_VERSION, Database, now_iso
from app.services.plugin_store.repository import StoreRepository

V11_TABLES = {"plugin_sources", "plugin_catalog_cache", "installed_plugins", "plugin_install_history",
              "plugin_runtime_logs"}


def tables(db: Database) -> set[str]:
    return {r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_upgrade_from_v10_preserves_plugins(tmp_path):
    path = tmp_path / "old.db"
    db = Database(path)
    db.migrate()
    db.downgrade(10)                                          # a database as Termora with plugin system v10 left it
    assert db.schema_version() == 10 and not (V11_TABLES & tables(db))
    assert MIGRATIONS[-1][0] == SCHEMA_VERSION
    ts = now_iso()
    db.execute("INSERT INTO plugins (id, name, version, api_version, path, manifest, installed_at, updated_at) "
               "VALUES ('com.a.b', 'A', '1.0.0', 1, '/x', ?, ?, ?)", (json.dumps({"id": "com.a.b"}), ts, ts))
    db.execute("INSERT INTO plugin_permissions (plugin_id, permission, granted) VALUES ('com.a.b', 'read_servers', 1)")
    db.execute("INSERT INTO plugin_settings (plugin_id, key, value) VALUES ('com.a.b', 'k', '1')")
    db.close()

    db = Database(path)
    db.migrate()
    assert db.schema_version() == SCHEMA_VERSION >= 11
    assert V11_TABLES <= tables(db)
    row = db.query_one("SELECT granted, scope FROM plugin_permissions WHERE plugin_id = 'com.a.b'")
    assert row["granted"] == 1 and row["scope"] == ""
    assert db.query_one("SELECT value FROM plugin_settings WHERE plugin_id = 'com.a.b'")["value"] == "1"
    db.close()


def test_constraints_and_cascades(tmp_path):
    db = Database(tmp_path / "c.db")
    db.migrate()
    repo = StoreRepository(db)
    src = repo.ensure_default_source("https://raw.githubusercontent.com/a/b/main/catalog/v1/index.json")
    with pytest.raises(DatabaseError, match="FOREIGN KEY"):  # store provenance needs an installed plugin
        repo.upsert_store_install("com.missing", source_id=src.id, channel="official", verification="reviewed",
                                  repository="https://github.com/a/b", release_tag="v1", asset_name="a.zip",
                                  sha256="0" * 64, files_digest="", version="1.0.0", keep_previous=False,
                                  acknowledged_unsandboxed=False)
    ts = now_iso()
    db.execute("INSERT INTO plugins (id, name, version, api_version, path, manifest, installed_at, updated_at) "
               "VALUES ('com.a.b', 'A', '1.0.0', 1, '/x', '{}', ?, ?)", (ts, ts))
    repo.upsert_store_install("com.a.b", source_id=src.id, channel="official", verification="reviewed",
                              repository="https://github.com/a/b", release_tag="v1", asset_name="a.zip",
                              sha256="0" * 64, files_digest="d", version="1.0.0", keep_previous=False,
                              acknowledged_unsandboxed=False)
    repo.upsert_store_install("com.a.b", source_id=src.id, channel="official", verification="reviewed",
                              repository="https://github.com/a/b", release_tag="v2", asset_name="a.zip",
                              sha256="1" * 64, files_digest="e", version="2.0.0", keep_previous=True,
                              acknowledged_unsandboxed=False)
    si = repo.store_install("com.a.b")
    assert (si.version, si.previous_version, si.previous_sha256) == ("2.0.0", "1.0.0", "0" * 64)
    repo.swap_previous("com.a.b")
    assert repo.store_install("com.a.b").version == "1.0.0"
    repo.replace_catalog(src.id, [{"id": "com.a.b", "version": "1.0.0", "channel": "official",
                                   "verification": "reviewed", "name": "A"}], etag='"x"', generated_at="")
    assert repo.cached_count(src.id) == 1 and repo.source(src.id).etag == '"x"'
    repo.add_history("com.a.b", "install", success=True)
    db.execute("DELETE FROM plugins WHERE id = 'com.a.b'")   # uninstall: provenance cascades, history stays
    assert repo.store_install("com.a.b") is None
    assert repo.history("com.a.b")
    db.execute("DELETE FROM plugin_sources WHERE id = ?", (src.id,))
    assert repo.cached_count() == 0                          # catalog cache cascades with its source
    db.close()


def test_downgrade_v11_keeps_v10_data(tmp_path):
    db = Database(tmp_path / "d.db")
    db.migrate()
    ts = now_iso()
    db.execute("INSERT INTO plugins (id, name, version, api_version, path, manifest, installed_at, updated_at) "
               "VALUES ('com.a.b', 'A', '1.0.0', 1, '/x', '{}', ?, ?)", (ts, ts))
    db.downgrade(10)
    assert db.schema_version() == 10
    assert not (V11_TABLES & tables(db))
    assert db.query_one("SELECT id FROM plugins")["id"] == "com.a.b"
    db.migrate()
    assert db.schema_version() == SCHEMA_VERSION
    db.close()


def test_backup_contains_store_tables(tmp_path):
    db = Database(tmp_path / "b.db")
    db.migrate()
    StoreRepository(db).ensure_default_source("https://raw.githubusercontent.com/a/b/main/catalog/v1/index.json")
    dest = db.backup(tmp_path / "backup.db")
    Database.validate_backup(dest)
    copy = Database(dest)
    assert copy.query_one("SELECT COUNT(*) FROM plugin_sources")[0] == 1
    copy.close()
    db.close()
