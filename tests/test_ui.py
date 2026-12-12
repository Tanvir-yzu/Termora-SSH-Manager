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
