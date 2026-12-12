"""Plugin Manager UI and the bundled Broadcast Command plugin, driven through the real main window."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.models.models import AuthMethod, Server
from tests.plugins.conftest import make_plugin, zip_plugin

BROADCAST = "com.termora.broadcast"


@pytest.fixture
def window(qtbot, ctx):
    from app.ui.main_window import MainWindow
    ctx.settings.set("confirm_on_close_sessions", False)
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1300, 850)
    w.show()
    yield w
    w.shutdown()


def _servers(ctx):
    return [ctx.servers.create(Server(name=n, host=h, username="root", auth_method=AuthMethod.AGENT))
            for n, h in (("web1", "10.0.0.1"), ("web2", "10.0.0.2"), ("db1", "10.0.0.3"))]


def _start_broadcast(qtbot, w):
    pm = w.plugins
    found = {d["manifest"].id: d for d in pm.discover()}
    assert BROADCAST in found, "the Broadcast plugin is bundled and discoverable"
    p = pm.install_bundled(found[BROADCAST]["path"])
    assert pm.permissions.pending(p.id)                                  # nothing granted by default
    pm.set_permissions(p.id, {perm: True for perm in p.manifest.permissions})
    pm.set_enabled(p.id, True)
    key = f"plugin:{BROADCAST}:broadcast"
    qtbot.waitUntil(lambda: key in w.plugin_pages and w.plugin_pages[key].view.isVisibleTo(w.plugin_pages[key]),
                    timeout=30000)
    return w.plugin_pages[key]


def test_broadcast_runs_on_selected_servers_with_separate_outputs(qtbot, window, ctx, monkeypatch):
    _servers(ctx)

    def fake_run(server, command, timeout=None, cancel_event=None, input_text=None):
        if server.name == "db1":
            from app.core.errors import SSHError
            raise SSHError("Authentication failed.", SSHError.AUTH)
        return SimpleNamespace(returncode=0, stdout=f"{server.name}: up 3 days\n", stderr="")

    monkeypatch.setattr(ctx.ssh, "run", fake_run)
    approvals = []
    window.plugins.api.approver = lambda name, cmd, srvs, assessment: approvals.append(
        (name, cmd, sorted(s.name for s in srvs))) or True
    page = _start_broadcast(qtbot, window)
    assert "Broadcast" in window.nav_buttons[f"plugin:{BROADCAST}:broadcast"].text()
    view = page.view
    qtbot.waitUntil(lambda: "servers" in view.elements, timeout=10000)
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidget, QPlainTextEdit, QTabWidget
    lst = view.elements["servers"][1].findChild(QListWidget)
    assert lst.count() == 3
    for i in range(3):                                                 # tick web1 and db1
        if lst.item(i).text().startswith(("web1", "db1")):
            lst.item(i).setCheckState(Qt.Checked)
    view.elements["command"][1].findChild(QPlainTextEdit).setPlainText("uptime")
    view.elements["run"][1].click()
    tabs = view.elements["outputs"][1]
    assert isinstance(tabs, QTabWidget)
    qtbot.waitUntil(lambda: "Done:" in view.elements["status"][1].text(), timeout=20000)
    assert approvals == [("Broadcast Command", "uptime", ["db1", "web1"])]
    assert view.elements["status"][1].text() == "Done: 1 succeeded, 1 failed"
    titles = sorted(tabs.tabText(i) for i in range(tabs.count()))
    assert titles == ["✓ web1", "✗ db1"][::-1] or titles == sorted(["✓ web1", "✗ db1"])
    texts = {tabs.tabText(i): tabs.widget(i).toPlainText() for i in range(tabs.count())}
    assert "web1: up 3 days" in texts["✓ web1"] and "Authentication failed" in texts["✗ db1"]
    qtbot.waitUntil(lambda: any(n.category == "plugin" and "1 succeeded" in n.message
                                for n in ctx.notifications.list()), timeout=10000)


def test_broadcast_denied_and_cancel(qtbot, window, ctx, monkeypatch):
    _servers(ctx)

    def slow_run(server, command, timeout=None, cancel_event=None, input_text=None):
        for _ in range(200):
            if cancel_event.is_set():
                from app.core.errors import SSHError
                raise SSHError("Operation cancelled.", SSHError.CANCELLED)
            time.sleep(0.05)
        return SimpleNamespace(returncode=0, stdout="late", stderr="")

    monkeypatch.setattr(ctx.ssh, "run", slow_run)
    answers = [False, True]
    window.plugins.api.approver = lambda *a: answers.pop(0)
    page = _start_broadcast(qtbot, window)
    view = page.view
    qtbot.waitUntil(lambda: "servers" in view.elements, timeout=10000)
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidget, QPlainTextEdit
    lst = view.elements["servers"][1].findChild(QListWidget)
    lst.item(0).setCheckState(Qt.Checked)
    view.elements["command"][1].findChild(QPlainTextEdit).setPlainText("sleep 10")
    view.elements["run"][1].click()
    qtbot.waitUntil(lambda: "Not approved" in view.elements["status"][1].text(), timeout=15000)
    # The plugin sends the status text first and re-enables Run in a second update; clicking a
    # still-disabled button does nothing, so wait for Run to be enabled again.
    qtbot.waitUntil(lambda: view.elements["run"][1].isEnabled(), timeout=15000)
    view.elements["run"][1].click()
    qtbot.waitUntil(lambda: view.elements["cancel"][1].isEnabled(), timeout=15000)
    view.elements["cancel"][1].click()
    qtbot.waitUntil(lambda: "cancelled" in view.elements["status"][1].text(), timeout=15000)


def test_server_context_menu_entry_from_plugin(qtbot, window, ctx):
    a, *_ = _servers(ctx)
    _start_broadcast(qtbot, window)
    entries = window.plugin_context_actions("server", {"server": a})
    assert [t for t, _cb in entries] == ["-", "Add to Broadcast"]
    entries[1][1]()                                                    # run the plugin command
    page = window.plugin_pages[f"plugin:{BROADCAST}:broadcast"]
    qtbot.waitUntil(lambda: "Added web1" in page.view.elements["status"][1].text(), timeout=15000)
    assert window.plugin_context_actions("terminal", {"server": None}) == []


def _accept_unsandboxed_install(monkeypatch):
    """Install from ZIP now asks first when there is no OS sandbox (H1); these tests answer "Install anyway"."""
    from app.ui.components.plugins import settings_panel
    monkeypatch.setattr(settings_panel, "confirm", lambda *a, **k: True)


def test_settings_panel_install_zip_permissions_enable_uninstall(qtbot, window, ctx, tmp_path, monkeypatch):
    _accept_unsandboxed_install(monkeypatch)
    src = make_plugin(tmp_path / "hello", plugin_id="com.test.hello", name="Hello",
                      permissions=["register_sidebar"],
                      contributes={"sidebar_panels": [{"id": "main", "title": "Hello panel"}]},
                      code="import termora_plugin as tp\ndef activate(ctx):\n"
                           "    ctx.panel('main').render(tp.ui.column(tp.ui.heading('Hi from the plugin')))\n")
    archive = zip_plugin(src, tmp_path / "hello.zip", nested=True)
    window.navigate("settings")
    window.pages["settings"].show_plugins()
    panel = window.pages["settings"].plugins_panel
    panel.install_zip(str(archive))
    assert window.plugins.get("com.test.hello") is not None
    assert panel.current_id() == "com.test.hello"
    assert set(panel.perm_checks) == {"register_sidebar"} and not panel.perm_checks["register_sidebar"].isChecked()
    panel.perm_checks["register_sidebar"].setChecked(True)
    panel._save_permissions("com.test.hello")
    panel._toggle()                                                    # enable
    qtbot.waitUntil(lambda: "plugin:com.test.hello:main" in window.plugin_pages, timeout=30000)
    qtbot.waitUntil(lambda: window.plugin_pages["plugin:com.test.hello:main"].view.isVisibleTo(
        window.plugin_pages["plugin:com.test.hello:main"]), timeout=10000)
    panel.reload("com.test.hello")
    assert panel.state_badge.text() == "Running"
    panel._toggle()                                                    # disable → sidebar entry goes away
    qtbot.waitUntil(lambda: "plugin:com.test.hello:main" not in window.plugin_pages, timeout=15000)
    window.plugins.uninstall("com.test.hello")
    assert window.plugins.get("com.test.hello") is None
    assert not (window.plugins.lifecycle.folder("com.test.hello")).exists()


def test_invalid_zip_is_rejected_with_message(qtbot, window, ctx, tmp_path, monkeypatch):
    _accept_unsandboxed_install(monkeypatch)
    bad = tmp_path / "bad.zip"
    import zipfile
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("termora-plugin.json", '{"id": "x", "name": "Bad"}')
    toasts = []
    ctx.bus.toast.connect(lambda m, lvl: toasts.append((m, lvl)))
    window.navigate("settings")
    window.pages["settings"].plugins_panel.install_zip(str(bad))
    assert toasts and toasts[-1][1] == "error" and "reverse-DNS" in toasts[-1][0]
    assert window.plugins.plugins() == []


def _fake_sandbox(monkeypatch, isolated: bool):
    from app.plugins import sandbox as sb
    cap = sb.SandboxCapability("linux" if isolated else "windows", "bubblewrap" if isolated else "job_object",
                               isolated, isolated, True)
    monkeypatch.setattr(sb, "detect", lambda force=False: cap)


def test_install_zip_without_sandbox_warns_and_cancel_installs_nothing(qtbot, window, ctx, tmp_path, monkeypatch):
    from app.ui.components.plugins import settings_panel
    _fake_sandbox(monkeypatch, isolated=False)
    asked = []

    def fake_confirm(parent, title, text, confirm_text="Confirm", danger=False, detail=""):
        asked.append((text, danger))
        return False
    monkeypatch.setattr(settings_panel, "confirm", fake_confirm)
    src = make_plugin(tmp_path / "hello", plugin_id="com.test.cancel", name="Cancel me")
    archive = zip_plugin(src, tmp_path / "c.zip")
    window.navigate("settings")
    window.pages["settings"].plugins_panel.install_zip(str(archive))
    assert len(asked) == 1 and asked[0][1] is True
    assert "saved server passwords" in asked[0][0] and "whatever permissions" in asked[0][0]
    assert window.plugins.get("com.test.cancel") is None


def test_install_zip_with_sandbox_does_not_ask(qtbot, window, ctx, tmp_path, monkeypatch):
    from app.ui.components.plugins import settings_panel
    _fake_sandbox(monkeypatch, isolated=True)

    def fail(*a, **k):
        raise AssertionError("must not ask when an OS sandbox is active")
    monkeypatch.setattr(settings_panel, "confirm", fail)
    src = make_plugin(tmp_path / "hello", plugin_id="com.test.sandboxed", name="Sandboxed")
    window.navigate("settings")
    window.pages["settings"].plugins_panel.install_zip(str(zip_plugin(src, tmp_path / "s.zip")))
    assert window.plugins.get("com.test.sandboxed") is not None


def test_permissions_box_says_api_only_without_sandbox(qtbot, window, ctx, tmp_path, monkeypatch):
    src = make_plugin(tmp_path / "hello", plugin_id="com.test.perm", name="Perm",
                      permissions=["register_sidebar"],
                      contributes={"sidebar_panels": [{"id": "main", "title": "P"}]})
    window.plugins.install_zip(zip_plugin(src, tmp_path / "p.zip"))
    panel = window.pages["settings"].plugins_panel
    _fake_sandbox(monkeypatch, isolated=False)
    panel.reload("com.test.perm")
    assert "only enforced for Termora's plugin API" in panel.os_enforcement_note.text()
    _fake_sandbox(monkeypatch, isolated=True)
    panel.os_enforcement_note = None
    panel.reload("com.test.perm")
    assert panel.os_enforcement_note is None
