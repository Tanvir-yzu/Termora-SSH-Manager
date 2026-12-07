from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest

from app.core.errors import DatabaseError
from app.database.db import SCHEMA_VERSION, Database
from app.models.models import AuthMethod, MonitoringSnapshot, SSHKey
from app.repositories.repositories import (ActivityRepository, HistoryRepository, KeyRepository,
                                           MonitoringRepository, ServerRepository, SettingsRepository)


def test_schema_created_and_versioned(db):
    tables = {r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"servers", "ssh_keys", "connection_history", "monitoring_snapshots", "settings",
            "activity_logs"} <= tables
    assert db.schema_version() == SCHEMA_VERSION
    assert db.query_one("PRAGMA foreign_keys")[0] == 1


def test_migration_is_idempotent(tmp_path):
    p = tmp_path / "m.db"
    Database(p).close()
    d = Database(p)
    assert d.schema_version() == SCHEMA_VERSION
    d.close()


def test_server_crud(db, make_server):
    repo = ServerRepository(db)
    s = repo.create(make_server(name="web-1", host="10.0.0.5", group_name="Prod"))
    assert s.id and s.created_at and s.group_name == "Prod"
    s.port = 2222
    s.description = "frontend"
    s2 = repo.update(s)
    assert s2.port == 2222 and s2.description == "frontend"
    assert repo.get_by_name("web-1").id == s.id
    assert [x.name for x in repo.list(search="frontend")] == ["web-1"]
    assert [x.name for x in repo.list(group="Prod")] == ["web-1"]
    assert repo.groups() == ["Prod"]
    repo.delete(s.id)
    assert repo.get(s.id) is None


def test_server_unique_name(db, make_server):
    repo = ServerRepository(db)
    repo.create(make_server(name="dup"))
    with pytest.raises(DatabaseError, match="already exists"):
        repo.create(make_server(name="dup"))


def test_server_port_check_constraint(db, make_server):
    repo = ServerRepository(db)
    with pytest.raises(DatabaseError):
        repo.create(make_server(port=70000))


def test_foreign_keys_cascade_and_set_null(db, make_server):
    servers, keys = ServerRepository(db), KeyRepository(db)
    mon, hist = MonitoringRepository(db), HistoryRepository(db)
    k = keys.create(SSHKey(name="k", private_key_path="C:/k/id"))
    s = servers.create(make_server(auth_method=AuthMethod.KEY, key_id=k.id, private_key_path="C:/k/id"))
    mon.add(MonitoringSnapshot(server_id=s.id, ts=datetime.now().isoformat(), ssh_ok=True, cpu_percent=5))
    rid = hist.start(s, "terminal")
    keys.delete(k.id)
    assert servers.get(s.id).key_id is None  # ON DELETE SET NULL
    servers.delete(s.id)
    assert mon.history(s.id) == []  # ON DELETE CASCADE
    rec = hist.recent()[0]
    assert rec.id == rid and rec.server_id is None and rec.server_name == s.name


def test_transaction_rollback(db, make_server):
    repo = ServerRepository(db)
    with pytest.raises(RuntimeError):
        with db.transaction():
            repo.create(make_server(name="inside"))
            raise RuntimeError("boom")
    assert repo.get_by_name("inside") is None


def test_history_and_activity(db, make_server):
    s = ServerRepository(db).create(make_server())
    hist = HistoryRepository(db)
    rid = hist.start(s, "test")
    hist.finish(rid, "success", "ok")
    r = hist.recent()[0]
    assert r.status == "success" and r.duration_seconds is not None and r.ended_at
    act = ActivityRepository(db)
    act.log("servers", "Created server", server_id=s.id)
    act.log("security", "Trusted host key", level="warning")
    assert len(act.recent()) == 2
    assert act.recent(level="warning")[0].category == "security"
    act.clear()
    hist.clear()
    assert act.recent() == [] and hist.recent() == []


def test_monitoring_history_and_prune(db, make_server):
    s = ServerRepository(db).create(make_server())
    mon = MonitoringRepository(db)
    old = (datetime.now() - timedelta(days=10)).isoformat(timespec="seconds")
    mon.add(MonitoringSnapshot(server_id=s.id, ts=old, ssh_ok=True, cpu_percent=1))
    mon.add(MonitoringSnapshot(server_id=s.id, ts=datetime.now().isoformat(timespec="seconds"), ssh_ok=True,
                               cpu_percent=50))
    assert len(mon.history(s.id)) == 2
    assert mon.latest(s.id).cpu_percent == 50
    assert mon.latest_all()[s.id].cpu_percent == 50
    assert mon.prune(7) == 1
    assert len(mon.history(s.id)) == 1


def test_settings_roundtrip(db):
    st = SettingsRepository(db)
    assert st.get("theme") == "dark"
    st.set("theme", "light")
    st.set("monitor_interval", 30)
    st2 = SettingsRepository(db)
    assert st2.get("theme") == "light" and st2.get("monitor_interval") == 30


def test_backup_and_restore(tmp_path, make_server):
    d = Database(tmp_path / "live.db")
    repo = ServerRepository(d)
    repo.create(make_server(name="before-backup"))
    bak = d.backup(tmp_path / "b" / "backup.db")
    repo.create(make_server(name="after-backup"))
    d.restore(bak)
    names = [s.name for s in ServerRepository(d).list()]
    assert names == ["before-backup"]
    assert list(tmp_path.glob("pre_restore_*.db"))
    d.close()


def test_restore_rejects_foreign_db(tmp_path, db):
    other = tmp_path / "other.db"
    c = sqlite3.connect(other)
    c.execute("CREATE TABLE x (a)")
    c.commit()
    c.close()
    with pytest.raises(DatabaseError, match="not a Termora"):
        db.restore(other)
    with pytest.raises(DatabaseError):
        db.restore(tmp_path / "missing.db")
