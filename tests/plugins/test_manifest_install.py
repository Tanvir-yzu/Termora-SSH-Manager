"""Manifest validation, installation (incl. hostile archives), upgrades, migrations, restart persistence."""
from __future__ import annotations

import json
import zipfile

import pytest

from app.core.errors import ValidationError
from app.plugins import manifest as mf
from tests.plugins.conftest import make_plugin, zip_plugin

GOOD = {"id": "com.example.hello", "name": "Hello", "version": "1.2.3", "api_version": 1, "entry": "plugin.py"}


# ------------------------------------------------------------------------------ manifest validation
@pytest.mark.parametrize("patch, message", [
    ({"id": "Hello"}, "reverse-DNS"),
    ({"id": "com..x"}, "reverse-DNS"),
    ({"version": "1.0"}, "semantic version"),
    ({"api_version": 99}, "plugin API 99"),
    ({"entry": "../evil.py"}, "relative path"),
    ({"entry": "C:/x.py"}, "relative path"),
    ({"entry": "plugin.txt"}, ".py file"),
    ({"permissions": ["root_access"]}, "Unknown permission"),
    ({"hooks": ["on_everything"]}, "Unknown hook"),
    ({"homepage": "javascript:alert(1)"}, "http(s) URL"),
    ({"name": ""}, "'name' is required"),
    ({"contributes": {"sidebar_panels": [{"id": "p", "title": "P"}]}}, "register_sidebar"),
    ({"permissions": ["register_menu"],
      "contributes": {"menu_items": [{"id": "m", "title": "M", "command": "nope"}]}}, "not declared"),
    ({"contributes": {"widgets": []}}, "Unknown contribution"),
])
def test_invalid_manifests_are_rejected(patch, message):
    with pytest.raises(ValidationError) as e:
        mf.validate({**GOOD, **patch})
    assert message in e.value.user_message


def test_valid_manifest_with_contributions():
    m = mf.validate({**GOOD, "permissions": ["register_menu", "register_sidebar", "read_servers"],
                     "hooks": ["on_server_select"],
                     "contributes": {"commands": [{"id": "go", "title": "Go"}],
                                     "menu_items": [{"id": "go_m", "title": "Go", "command": "go"}],
                                     "context_menus": [{"id": "go_c", "title": "Go", "command": "go",
                                                        "context": "server"}],
                                     "sidebar_panels": [{"id": "main", "title": "Main", "icon": "users"}],
                                     "settings_page": {"fields": [
                                         {"key": "n", "type": "number", "label": "N", "default": 3, "min": 1},
                                         {"key": "mode", "type": "select", "label": "Mode", "options": ["a", "b"]}]}}})
    assert m.version_tuple == (1, 2, 3) and m.contributes["settings_page"]["fields"][1]["default"] == "a"
    with pytest.raises(ValidationError):
        mf.parse(b"{not json")


# ------------------------------------------------------------------------------ hostile archives
def _zip(path, entries: dict, symlink: str | None = None):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "/etc/passwd")
    return path


@pytest.mark.parametrize("entries, symlink, message", [
    ({"termora-plugin.json": json.dumps(GOOD), "plugin.py": "", "../../escape.py": "x"}, None, "Unsafe path"),
    ({"termora-plugin.json": json.dumps(GOOD), "plugin.py": "", "/abs.py": "x"}, None, "Unsafe path"),
    ({"termora-plugin.json": json.dumps(GOOD), "plugin.py": ""}, "link.py", "Symbolic links"),
    ({"termora-plugin.json": json.dumps(GOOD)}, None, "entry file plugin.py is missing"),
    ({"plugin.py": ""}, None, "not found at the root"),
])
def test_hostile_archives_are_rejected_before_extraction(manager, tmp_path, entries, symlink, message):
    archive = _zip(tmp_path / "x.zip", entries, symlink)
    with pytest.raises(ValidationError) as e:
        manager.install_zip(archive)
    assert message in e.value.user_message
    assert not (tmp_path / "escape.py").exists() and manager.plugins() == []
    assert not any(manager.lifecycle.installed_dir.iterdir()), "nothing left behind"


def test_not_a_zip(manager, tmp_path):
    f = tmp_path / "x.zip"
    f.write_text("hello")
    with pytest.raises(ValidationError, match="not a valid ZIP"):
        manager.install_zip(f)


# ------------------------------------------------------------------------------ install / upgrade / uninstall
def test_install_zip_nested_folder_upgrade_and_downgrade(manager, tmp_path):
    v1 = zip_plugin(make_plugin(tmp_path / "v1" / "hello", plugin_id="com.example.hello", version="1.0.0",
                                permissions=["read_servers"]), tmp_path / "v1.zip", nested=True)
    p = manager.install_zip(v1)
    assert p.version == "1.0.0" and (manager.lifecycle.folder(p.id) / "plugin.py").is_file()
    manager.set_permissions(p.id, {"read_servers": True})
    v2 = zip_plugin(make_plugin(tmp_path / "v2", plugin_id="com.example.hello", version="1.1.0",
                                permissions=["read_servers", "show_notifications"]), tmp_path / "v2.zip")
    p2 = manager.install_zip(v2)
    assert p2.version == "1.1.0"
    states = manager.permissions.states(p.id)
    assert states == {"read_servers": True, "show_notifications": False}     # grant kept, new one not granted
    with pytest.raises(ValidationError, match="already installed"):
        manager.install_zip(v1)
    assert manager.get(p.id).version == "1.1.0"
    manager.uninstall(p.id)
    assert manager.get(p.id) is None and not manager.lifecycle.folder(p.id).exists()
    assert manager.permissions.states(p.id) == {}


def test_enabled_plugin_starts_again_after_app_restart(qtbot, ctx, tmp_path):
    from app.plugins.manager import PluginManager
    root = tmp_path / "plugins"
    m1 = PluginManager(ctx, root=root, bundled=None)
    p = m1.install_bundled(make_plugin(tmp_path / "src", code="def activate(ctx):\n    ctx.log.info('up')\n"))
    m1.set_enabled(p.id, True)
    qtbot.waitUntil(lambda: m1.state(p.id)[0] == "running", timeout=30000)
    m1.shutdown()                                   # Termora closes
    m2 = PluginManager(ctx, root=root, bundled=None)
    assert m2.get(p.id).enabled
    m2.start()                                      # Termora starts again
    qtbot.waitUntil(lambda: m2.state(p.id)[0] == "running", timeout=30000)
    m2.shutdown()


def test_damaged_registry_row_does_not_hide_other_plugins(manager, tmp_path, ctx):
    a = manager.install_bundled(make_plugin(tmp_path / "a", plugin_id="com.test.a"))
    manager.install_bundled(make_plugin(tmp_path / "b", plugin_id="com.test.b"))
    ctx.db.execute("UPDATE plugins SET manifest = ? WHERE id = ?", ("{broken", a.id))
    manager.refresh()
    assert [p.id for p in manager.plugins()] == ["com.test.b"]


# ------------------------------------------------------------------------------ migrations
def test_migration_v10_creates_and_reverts_plugin_tables(tmp_path):
    from app.database.db import SCHEMA_VERSION, Database
    db = Database(tmp_path / "m.db")
    try:
        assert db.schema_version() == SCHEMA_VERSION >= 10
        tables = {r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"plugins", "plugin_permissions", "plugin_settings", "plugin_logs"} <= tables
        db.execute("INSERT INTO servers (name, host, username, port, auth_method, group_name, created_at, "
                   "updated_at) VALUES ('keep', 'h', 'u', 22, 'agent', 'Default', 'x', 'x')")
        db.downgrade(9)
        tables = {r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not {"plugins", "plugin_permissions", "plugin_settings", "plugin_logs"} & tables
        assert db.query_one("SELECT name FROM servers WHERE name = 'keep'") is not None   # data untouched
    finally:
        db.close()
    db = Database(tmp_path / "m.db")                # upgrades again
    assert db.schema_version() == SCHEMA_VERSION
    db.close()


def test_plugin_settings_roundtrip(qtbot, manager, tmp_path):
    folder = make_plugin(tmp_path / "s", code="""
def activate(ctx):
    @ctx.on_settings_changed
    def changed(values):
        ctx.log.info("SETTINGS " + str(values.get("greeting")))
""", contributes={"settings_page": {"fields": [{"key": "greeting", "type": "text", "label": "Greeting",
                                                 "default": "Hi"}]}})
    p = manager.install_bundled(folder)
    assert manager.settings(p.id) == {"greeting": "Hi"}
    manager.set_enabled(p.id, True)
    qtbot.waitUntil(lambda: manager.state(p.id)[0] == "running", timeout=30000)
    manager.save_settings(p.id, {"greeting": "Hello"})
    qtbot.waitUntil(lambda: any(e["message"] == "SETTINGS Hello" for e in manager.logger.entries(p.id)),
                    timeout=10000)
    assert manager.settings(p.id) == {"greeting": "Hello"}
