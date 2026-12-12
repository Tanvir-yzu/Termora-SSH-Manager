"""Plugin Store UI with a real MainWindow and the fake GitHub: discovery, search, details, install dialog,
permission review, installed plugins, updates, offline state."""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QCheckBox, QDialog, QPushButton

from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from app.services.plugin_store.store_service import PluginStoreService
from app.ui.components.plugin_store.dialogs import InstallDialog, PermissionsDialog
from tests.plugin_store.conftest import publish


@pytest.fixture
def window(qtbot, tmp_path, memory_keyring, registry, monkeypatch):
    from app.ui.main_window import MainWindow
    ctx = AppContext(tmp_path / "ui.db", credentials=CredentialStore("StoreUITest"),
                     openssh=detect(probe_version=False))
    ctx.settings.set("plugin_sandbox_enabled", False)
    ctx.settings.set("plugin_store_auto_refresh", False)
    import config
    monkeypatch.setattr(config, "data_dir", lambda: tmp_path / "data")
    real_init = PluginStoreService.__init__

    def init(self, c, plugins, cache_root=None, registry_=None):      # point the window's store at fake GitHub
        real_init(self, c, plugins, cache_root=tmp_path / "cache", registry=registry)
    monkeypatch.setattr(PluginStoreService, "__init__", init)
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    yield w
    for p in w.pages.values():
        p.shutdown()
    w.plugins.shutdown()
    ctx.close()


def buttons(widget, text):
    return [b for b in widget.findChildren(QPushButton) if b.text() == text and b.isVisible()]


def load(qtbot, window, fake_github, tmp_path, **kw):
    entry, _ = publish(fake_github, tmp_path, **kw)
    fake_github.catalog = {"schema_version": 1, "plugins": [entry]}
    page = window.pages["store"]
    window.navigate("store")
    window.show()
    qtbot.waitUntil(lambda: page.store.catalog is not None and bool(page.discover.items), timeout=15000)
    return page, entry


def test_discover_search_and_details(qtbot, window, fake_github, tmp_path):
    page, entry = load(qtbot, window, fake_github, tmp_path)
    assert page.status_chip.text() == "Online"
    assert [i.entry.id for i in page.discover.visible_items()] == [entry["id"]]
    page.discover.search.setText("nothing-matches-this")
    assert page.discover.visible_items() == []
    page.discover.search.setText("sample")
    page.discover._set_filter("community")
    assert page.discover.visible_items() == []               # the sample is Official
    page.discover._set_filter("official")
    item = page.discover.visible_items()[0]
    page.open_details(item)
    assert page.discover_stack.currentWidget() is page.details
    qtbot.waitUntil(lambda: bool(buttons(page.details, "Install")), timeout=5000)


def test_install_dialog_permission_review(qtbot, window, fake_github, tmp_path):
    page, entry = load(qtbot, window, fake_github, tmp_path,
                       permissions=["show_notifications", "read_servers"])
    item = page.discover.visible_items()[0]
    dlg = InstallDialog(page.store, item.entry, "install", page)
    qtbot.waitUntil(lambda: dlg.pages.currentWidget() is dlg.review, timeout=15000)
    checks = {c.text(): c for c in dlg.review.findChildren(QCheckBox)}
    servers = next(c for t, c in checks.items() if "saved servers" in t)
    assert not servers.isChecked()                            # sensitive-ish permissions are not pre-ticked
    servers.setChecked(True)
    dlg._commit()
    assert dlg.installed is not None and dlg.installed.version == "1.0.0"
    pm = window.plugins
    assert pm.granted(entry["id"]) == {"read_servers", "show_notifications"}
    assert not pm.get(entry["id"]).enabled
    dlg.accept()
    page.show_tab("installed")
    qtbot.waitUntil(lambda: bool(buttons(page.installed, "Enable") and buttons(page.installed, "Repair")),
                    timeout=5000)


def test_permissions_dialog_revoke(qtbot, window, fake_github, tmp_path):
    page, entry = load(qtbot, window, fake_github, tmp_path, permissions=["show_notifications"])
    prepared = page.store.prepare(page.store.catalog.get(entry["id"]))
    page.store.commit(prepared, {"show_notifications": True})
    dlg = PermissionsDialog(window.plugins, entry["id"], False, page)
    dlg._revoke_all()
    assert window.plugins.granted(entry["id"]) == set()
    assert dlg.result() == QDialog.Accepted


def test_updates_tab_counts_and_offline(qtbot, window, fake_github, tmp_path):
    page, entry = load(qtbot, window, fake_github, tmp_path)
    page.store.commit(page.store.prepare(page.store.catalog.get(entry["id"])), {})
    e2, _ = publish(fake_github, tmp_path, version="1.1.0", permissions=["show_notifications", "read_servers"])
    fake_github.catalog = {"schema_version": 1, "plugins": [e2]}
    page.refresh_catalog(force=True)
    qtbot.waitUntil(lambda: page.tab_buttons["updates"].text() == "Updates (1)", timeout=15000)
    page.show_tab("updates")
    qtbot.waitUntil(lambda: bool(buttons(page.updates, "Update")), timeout=5000)
    fake_github.mode["api"] = fake_github.mode["raw"] = "down"
    page.refresh_catalog(force=True)
    qtbot.waitUntil(lambda: "Offline" in page.status_chip.text(), timeout=20000)
    assert page.banner.isVisible() and page.discover.items      # cached catalog still shown


def test_error_state_without_cache(qtbot, window, fake_github):
    fake_github.mode["api"] = fake_github.mode["raw"] = "down"
    page = window.pages["store"]
    window.navigate("store")
    window.show()
    qtbot.waitUntil(lambda: page.discover.stack.currentWidget() is page.discover.empty_host, timeout=20000)
    qtbot.waitUntil(lambda: bool(buttons(page.discover, "Retry")), timeout=5000)


def test_developer_validator(qtbot, window, tmp_path):
    from tests.plugins.conftest import make_plugin, zip_plugin
    z = zip_plugin(make_plugin(tmp_path / "dev", "com.example.devplug", permissions=["execute_command"]),
                   tmp_path / "dev.zip")
    page = window.pages["store"]
    page.show_tab("developer")
    dev = page.developer
    from app.services.plugin_store import submission as subm
    dev._show_report(subm.inspect_package(z))
    assert "Valid plugin" in dev.result.text() and "SHA-256" in dev.result.text()
    assert "sensitive permission" in dev.result.text()
    dev.f_repo.setText("https://github.com/someone/devplug")
    dev.f_asset.setText("devplug-1.0.0.zip")
    dev._generate()
    assert '"com.example.devplug"' in dev.sub_out.toPlainText() and dev.open_btn.isEnabled()
