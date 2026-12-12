"""Smoke tests for UI construction and the server dialog."""
from __future__ import annotations

import pytest

from app.core.context import AppContext
from app.core.openssh import detect
from app.models.models import AuthMethod
from app.security.credentials import CredentialStore


@pytest.fixture
def ctx(tmp_path, memory_keyring):
    c = AppContext(tmp_path / "ui.db", credentials=CredentialStore("UITest"), openssh=detect(probe_version=False))
    yield c
    c.close()


def test_server_dialog_validation_and_result(qtbot, ctx, tmp_path):
    from app.ui.dialogs.server_dialog import ServerDialog
    d = ServerDialog(ctx)
    qtbot.addWidget(d)
    d.name.setText("web")
    d.host.setText("-oProxyCommand=calc")
    d.username.setText("root")
    d._accept()
    assert d.error.isVisibleTo(d) and "start with" in d.error.text()
    d.host.setText("web.example.com")
    d.auth.setCurrentIndex(d.auth.findData(AuthMethod.PASSWORD.value))
    d.pw.setText("secret")
    d.extra.setPlainText("Compression=yes")
    d._accept()
    s = d.server
    assert s.host == "web.example.com" and s.auth_method is AuthMethod.PASSWORD
    assert d.password == "secret" and "secret" not in repr(s)


def test_main_window_builds_all_pages(qtbot, ctx):
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    assert set(w.pages) == {"dashboard", "servers", "terminal", "sftp", "tunnels", "share", "keys", "monitoring", "ai", "history",
                            "devices", "devmonitor", "transfers", "media", "automation", "notifications",
                            "store", "settings", "about"}
    for key in w.pages:
        w.navigate(key)
        assert w.stack.currentWidget() is w.pages[key]
    w.set_theme("light")
    w.set_theme("dark")
    w.shutdown()


def test_remote_devices_section_folds_and_remembers(qtbot, ctx):
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.show()
    sub = w.nav_sub_buttons["devices:usb"]
    assert w.devices_expanded and sub.isVisible()                       # open by default
    w.device_toggle.click()
    qtbot.waitUntil(lambda: not w.device_sub_box.isVisible(), timeout=3000)
    assert not sub.isVisible() and ctx.settings.get("nav_devices_expanded") is False
    w2 = MainWindow(ctx)                                                # the folded state is remembered
    qtbot.addWidget(w2)
    w2.show()
    assert not w2.devices_expanded and not w2.device_sub_box.isVisible()
    w2.navigate("transfers")                                            # a device sub-page opens the section
    qtbot.waitUntil(lambda: w2.nav_sub_buttons["transfers"].isVisible(), timeout=3000)
    assert w2.devices_expanded and w2.nav_sub_buttons["transfers"].isChecked()
    for win in (w, w2):
        win.plugins.shutdown()
        for p in win.pages.values():
            p.shutdown()
