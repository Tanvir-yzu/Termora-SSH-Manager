"""Plugin Store install workflow end to end: fake GitHub → download → verify → review → atomic install."""
from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile

import pytest

from app.core.errors import ValidationError
from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store.errors import (
    BlockedError,
    IncompatibleError,
    IntegrityError,
    InvalidDataError,
    TooLargeError,
)
from app.services.plugin_store.store_service import PluginStoreService
from tests.plugin_store.conftest import PUB, make_entry, publish


@pytest.fixture
def store(ctx, manager, registry, tmp_path):
    ctx.settings.set("plugin_sandbox_enabled", False)        # same behaviour with or without bubblewrap
    return PluginStoreService(ctx, manager, cache_root=tmp_path / "store-cache", registry=registry)


def set_catalog(gh, store, *entries):
    gh.catalog = {"schema_version": 1, "plugins": list(entries)}
    return store.refresh(force=True)


def entry_of(store, pid="com.termora.sample"):
    return store.catalog.get(pid)


def install(store, entry, decisions=None, ack=False, action="install"):
    prepared = store.prepare(entry, action)
    return prepared, store.commit(prepared, decisions or {}, acknowledge_unsandboxed=ack)


def raw_zip(files: dict[str, bytes], symlink: str | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "/etc/passwd")
    return buf.getvalue()


def publish_raw(gh, data: bytes, **entry_over) -> dict:
    entry = make_entry(sha=hashlib.sha256(data).hexdigest(), **entry_over)
    gh.add_release(PUB, "sample-plugin", entry["release"]["tag"], entry["release"]["asset"], data)
    return entry


MANIFEST = {"id": "com.termora.sample", "name": "Sample", "version": "1.0.0", "api_version": 1,
            "entry": "plugin.py", "permissions": ["show_notifications"]}


# ------------------------------------------------------------------------------------------- happy path
def test_install_from_registry(fake_github, store, manager, tmp_path):
    entry, data = publish(fake_github, tmp_path)
    set_catalog(fake_github, store, entry)
    prepared, ip = install(store, entry_of(store))
    assert prepared.action == "install" and prepared.added_permissions == ["show_notifications"]
    assert ip.version == "1.0.0" and ip.source == "store"
    assert not ip.enabled                                    # never started without explicit enablement
    assert manager.granted(ip.id) == set()                   # nothing granted without a decision
    prov = store.repo.store_install(ip.id)
    assert prov.sha256 == hashlib.sha256(data).hexdigest() and prov.release_tag == "v1.0.0"
    assert store.integrity_ok(ip.id)
    hist = store.repo.history(ip.id)
    assert hist[0]["action"] == "install" and hist[0]["success"] == 1
    assert not prepared.download.path.exists()               # temporary download removed
    assert not list(store.cache.downloads.glob("dl-*"))


def test_permission_decisions_apply(fake_github, store, manager, tmp_path):
    entry, _ = publish(fake_github, tmp_path, permissions=["show_notifications", "read_servers"])
    set_catalog(fake_github, store, entry)
    _, ip = install(store, entry_of(store), {"read_servers": True, "show_notifications": False})
    assert manager.granted(ip.id) == {"read_servers"}
    prepared = store.prepare(entry_of(store), "reinstall")
    with pytest.raises(ValidationError):                       # cannot grant what the plugin did not request
        store.commit(prepared, {"execute_command": True})


# ------------------------------------------------------------------------------------------- rejection
def test_sha256_mismatch(fake_github, store, manager, tmp_path):
    entry, _ = publish(fake_github, tmp_path)
    set_catalog(fake_github, store, entry)
    rel = fake_github.releases[(PUB, "sample-plugin", "v1.0.0")]
    rel["assets"][0].pop("digest")                             # GitHub reports no digest → only our check
    fake_github.mode["asset"] = "tamper"
    with pytest.raises(IntegrityError, match="SHA-256 mismatch"):
        store.prepare(entry_of(store))
    assert manager.get("com.termora.sample") is None
    assert not list(store.cache.downloads.glob("dl-*"))


def test_zip_traversal_rejected(fake_github, store, manager):
    data = raw_zip({"termora-plugin.json": json.dumps(MANIFEST).encode(), "plugin.py": b"def activate(c): pass\n",
                    "../evil.py": b"x"})
    set_catalog(fake_github, store, publish_raw(fake_github, data))
    with pytest.raises(InvalidDataError, match="Unsafe path"):
        store.prepare(entry_of(store))
    assert manager.get("com.termora.sample") is None


def test_symlink_rejected(fake_github, store):
    data = raw_zip({"termora-plugin.json": json.dumps(MANIFEST).encode(), "plugin.py": b"def activate(c): pass\n"},
                   symlink="link")
    set_catalog(fake_github, store, publish_raw(fake_github, data))
    with pytest.raises(InvalidDataError, match="Symbolic links"):
        store.prepare(entry_of(store))


def test_invalid_manifest_rejected(fake_github, store):
    data = raw_zip({"termora-plugin.json": b"{broken", "plugin.py": b""})
    set_catalog(fake_github, store, publish_raw(fake_github, data))
    with pytest.raises(InvalidDataError, match="not valid JSON"):
        store.prepare(entry_of(store))


def test_manifest_must_match_registry(fake_github, store, tmp_path):
    # the package asks for more than the registry entry declares
    entry, _ = publish(fake_github, tmp_path, permissions=["show_notifications", "execute_command"],
                       manifest_over={"permission_details": {"execute_command": {"reason": "x"}}})
    entry["permissions"] = ["show_notifications"]
    set_catalog(fake_github, store, entry)
    with pytest.raises(IntegrityError, match="does not match its registry entry"):
        store.prepare(entry_of(store))


def test_oversized_archive(fake_github, store, ctx, tmp_path):
    big = os.urandom(1536 * 1024)                              # incompressible 1.5 MB
    data = raw_zip({"termora-plugin.json": json.dumps(MANIFEST).encode(), "plugin.py": b"def activate(c): pass\n",
                    "blob.bin": big})
    set_catalog(fake_github, store, publish_raw(fake_github, data))
    ctx.settings.set("plugin_store_max_download_mb", 1)
    store.reconfigure()
    store.refresh()
    with pytest.raises(TooLargeError):
        store.prepare(entry_of(store))


def test_incompatible_and_dependencies(fake_github, store, tmp_path):
    entry, _ = publish(fake_github, tmp_path, entry_over={"min_termora_version": "99.0.0"})
    set_catalog(fake_github, store, entry)
    with pytest.raises(IncompatibleError, match="99.0.0"):
        store.prepare(entry_of(store))
    entry2, _ = publish(fake_github, tmp_path, pid="com.termora.dep",
                        entry_over={"dependencies": [{"id": "com.termora.base", "min_version": "1.0.0"}]})
    set_catalog(fake_github, store, entry2)
    with pytest.raises(IncompatibleError, match="com.termora.base"):
        store.prepare(entry_of(store, "com.termora.dep"))


def test_blocked_entry(fake_github, store, tmp_path):
    entry, _ = publish(fake_github, tmp_path, entry_over={"status": "blocked", "status_message": "malware"})
    set_catalog(fake_github, store, entry)
    with pytest.raises(BlockedError, match="malware"):
        store.prepare(entry_of(store))


def test_sideloaded_plugin_is_not_replaced(fake_github, store, manager, tmp_path):
    from tests.plugins.conftest import make_plugin, zip_plugin
    manager.install_zip(zip_plugin(make_plugin(tmp_path / "side", "com.termora.sample"), tmp_path / "side.zip"))
    entry, _ = publish(fake_github, tmp_path, version="2.0.0")
    set_catalog(fake_github, store, entry)
    item = store.items()[0]
    assert item.replace_block and not item.installable
    with pytest.raises(IntegrityError, match="ZIP file"):
        store.prepare(entry_of(store))


# ------------------------------------------------------------------------------------------- atomicity
def test_failed_database_write_removes_new_install(fake_github, store, manager, tmp_path, monkeypatch):
    entry, _ = publish(fake_github, tmp_path)
    set_catalog(fake_github, store, entry)
    prepared = store.prepare(entry_of(store))

    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(store.repo, "upsert_store_install", boom)
    with pytest.raises(RuntimeError):
        store.commit(prepared, {})
    assert manager.get("com.termora.sample") is None
    assert not manager.lifecycle.folder("com.termora.sample").exists()
    assert store.repo.history("com.termora.sample")[0]["success"] == 0


def test_failed_update_keeps_working_version(fake_github, store, manager, tmp_path, monkeypatch):
    e1, _ = publish(fake_github, tmp_path, version="1.0.0")
    set_catalog(fake_github, store, e1)
    install(store, entry_of(store))
    e2, _ = publish(fake_github, tmp_path, version="1.1.0")
    set_catalog(fake_github, store, e2)
    prepared = store.prepare(entry_of(store))
    assert prepared.action == "update" and prepared.from_version == "1.0.0"
    monkeypatch.setattr(store.repo, "upsert_store_install", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        store.commit(prepared, {})
    assert manager.get("com.termora.sample").version == "1.0.0"
    assert manager.lifecycle.previous_manifest("com.termora.sample") is None


# ------------------------------------------------------------------------------------------- update / rollback
def test_update_permission_diff_and_rollback(fake_github, store, manager, tmp_path):
    e1, _ = publish(fake_github, tmp_path, version="1.0.0", permissions=["show_notifications"])
    set_catalog(fake_github, store, e1)
    install(store, entry_of(store), {"show_notifications": True})
    e2, _ = publish(fake_github, tmp_path, version="1.1.0", permissions=["show_notifications", "read_servers"])
    set_catalog(fake_github, store, e2)
    assert [i.entry.id for i in store.updates()] == ["com.termora.sample"]
    prepared = store.prepare(entry_of(store))
    assert prepared.added_permissions == ["read_servers"] and prepared.unchanged_permissions == ["show_notifications"]
    store.commit(prepared, {})                                  # new permission not approved
    pid = "com.termora.sample"
    assert manager.get(pid).version == "1.1.0"
    assert manager.granted(pid) == {"show_notifications"}       # old grant kept, new one needs approval
    assert manager.permissions.pending(pid) == ["read_servers"]
    assert store.can_rollback(pid) == "1.0.0"
    store.rollback(pid)
    assert manager.get(pid).version == "1.0.0"
    assert store.repo.store_install(pid).version == "1.0.0"
    assert store.can_rollback(pid) == "1.1.0"                   # the rollback can be undone
    assert [h["action"] for h in store.repo.history(pid)][:3] == ["rollback", "update", "install"]


def test_failed_start_after_update_rolls_back(qtbot, fake_github, store, manager, tmp_path):
    e1, _ = publish(fake_github, tmp_path, version="1.0.0")
    set_catalog(fake_github, store, e1)
    install(store, entry_of(store))
    pid = "com.termora.sample"
    started = []
    manager.set_enabled(pid, True, on_done=started.append)
    qtbot.waitUntil(lambda: bool(started), timeout=30000)
    assert started == [True]
    e2, _ = publish(fake_github, tmp_path, version="2.0.0", code="def activate(ctx):\n    raise RuntimeError('bad')\n")
    set_catalog(fake_github, store, e2)
    results = []
    store.commit(store.prepare(entry_of(store)), {}, on_started=lambda ok, msg: results.append((ok, msg)))
    qtbot.waitUntil(lambda: bool(results), timeout=40000)
    assert results[0][0] is False and "restored" in results[0][1]
    assert manager.get(pid).version == "1.0.0"
    assert store.repo.history(pid)[0]["action"] == "auto-rollback"


# ------------------------------------------------------------------------------------------- repair
def test_repair_restores_tampered_files(fake_github, store, manager, tmp_path):
    entry, _ = publish(fake_github, tmp_path)
    set_catalog(fake_github, store, entry)
    _, ip = install(store, entry_of(store))
    (manager.lifecycle.folder(ip.id) / "plugin.py").write_text("import os  # tampered\n", "utf-8")
    assert not store.integrity_ok(ip.id)
    prepared = store.prepare(store.entry_for_installed(ip.id), "repair")
    assert prepared.action == "repair"
    store.commit(prepared, {})
    assert store.integrity_ok(ip.id)


def test_entry_for_installed_after_catalog_moved_on(fake_github, store, tmp_path):
    e1, _ = publish(fake_github, tmp_path, version="1.0.0")
    set_catalog(fake_github, store, e1)
    install(store, entry_of(store))
    e2, _ = publish(fake_github, tmp_path, version="1.2.0")
    set_catalog(fake_github, store, e2)
    rebuilt = store.entry_for_installed("com.termora.sample")
    assert rebuilt.version == "1.0.0" and rebuilt.sha256 == e1["release"]["sha256"]
    assert store.prepare(rebuilt, "reinstall").action == "reinstall"


# ------------------------------------------------------------------------------------------- policy
def community(**over):
    return {"channel": "community", "verification": "reviewed", **over}


def test_community_blocked_without_sandbox(fake_github, store, ctx, tmp_path):
    entry, _ = publish(fake_github, tmp_path, entry_over=community())
    set_catalog(fake_github, store, entry)
    assert store.items()[0].policy_block
    with pytest.raises(BlockedError, match="no OS sandbox"):
        store.prepare(entry_of(store))
    ctx.settings.set("plugin_store_community_policy", "allow_reviewed")
    prepared = store.prepare(entry_of(store))
    assert prepared.needs_unsandboxed_ack
    with pytest.raises(BlockedError):
        store.commit(prepared, {})                              # no acknowledgement → refused
    prepared = store.prepare(entry_of(store))
    ip = store.commit(prepared, {}, acknowledge_unsandboxed=True)
    assert store.start_policy(ip.id) is None
    ctx.settings.set("plugin_store_community_policy", "block")
    assert "blocked" in store.start_policy(ip.id)


def test_unreviewed_needs_allow_all(fake_github, store, ctx, tmp_path):
    entry, _ = publish(fake_github, tmp_path, entry_over=community(verification="unreviewed"))
    set_catalog(fake_github, store, entry)
    ctx.settings.set("plugin_store_community_policy", "allow_reviewed")
    with pytest.raises(BlockedError, match="Unreviewed"):
        store.prepare(entry_of(store))
    ctx.settings.set("plugin_store_community_policy", "allow_all")
    assert store.prepare(entry_of(store)).needs_unsandboxed_ack


def test_registry_block_stops_installed_plugin(qtbot, fake_github, store, manager, tmp_path):
    entry, _ = publish(fake_github, tmp_path)
    set_catalog(fake_github, store, entry)
    _, ip = install(store, entry_of(store))
    set_catalog(fake_github, store, {**entry, "status": "blocked", "status_message": "steals data"})
    assert store.blocked_running() == [ip.id]
    assert "steals data" in store.start_policy(ip.id)
    results = []
    manager.set_enabled(ip.id, True, on_done=results.append)
    qtbot.waitUntil(lambda: bool(results), timeout=5000)
    assert results == [False]
    assert manager.state(ip.id)[0] != "running"
    events = [e["event"] for e in manager.logs.runtime_events(ip.id)]
    assert "blocked" in events


def test_official_claim_from_other_owner_rejected(fake_github, store, tmp_path):
    entry, _ = publish(fake_github, tmp_path)
    entry.update(repository="https://github.com/mallory/sample-plugin",
                 publisher={"name": "M", "github": "mallory"})
    result = set_catalog(fake_github, store, entry)
    assert result.catalog.entries == [] and any("approved publisher" in p for p in result.warnings)


def test_validate_entry_roundtrip_of_cached_catalog(fake_github, store, tmp_path):
    entry, _ = publish(fake_github, tmp_path)
    set_catalog(fake_github, store, entry)
    store.catalog = None
    cached = store.load_cached()
    assert cached.offline and cs.validate_entry(cached.catalog.entries[0].raw).id == entry["id"]
