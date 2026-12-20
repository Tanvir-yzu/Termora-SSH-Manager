"""Server list, live status filters and actions in the details pane."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt

from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from app.services.monitoring_service import ProbeResult
from app.ui.pages.servers_page import ServersPage
from app.workers.managers import StatusMonitor


@pytest.fixture
def page(tmp_path, memory_keyring, qtbot, monkeypatch):
    ctx = AppContext(tmp_path / "servers.db", credentials=CredentialStore("ServersTest"),
                     openssh=detect(probe_version=False))
    status = StatusMonitor(ctx)
    monkeypatch.setattr(status, "probe_all", lambda: None)
    view = ServersPage(SimpleNamespace(ctx=ctx, status=status))
    qtbot.addWidget(view)
    view.resize(1200, 830)
    view.show()
    yield view
    ctx.close()


def report(page, server, online):
    probe = ProbeResult(online, 12 if online else None, error="" if online else "Timed out")
    page.shell.status.status[server.id] = probe
    page.ctx.bus.server_status.emit(server.id, probe)


def test_search_groups_and_favorites(page, make_server):
    assert page.empty.isVisible() and not page.split.isVisible()
    api = page.ctx.servers.create(make_server(name="API", group_name="Ops", favorite=True, port=2222))
    page.ctx.servers.create(make_server(name="Backup", group_name="Storage"))
    page.reload()
    page.filters["favorite"].click()
    assert page.selected().id == api.id and page.table.rowCount() == 1
    assert page.d_target.text() == "ssh -p 2222 deploy@example.com"
    page.groups.setCurrentIndex(page.groups.findData("Storage"))
    assert page.no_results.isVisible() and page.selected() is None
    assert not page.details.isVisible() and not page.btn_connect.isEnabled()
    page.search.setText("missing")
    page._clear_filters()
    assert page.table.rowCount() == 2 and page.filters["all"].isChecked()
    page.search.setText("DEPLOY@EXAMPLE.COM:2222")
    assert page.selected().id == api.id and page.table.rowCount() == 1
    page.star.click()
    assert not page.ctx.servers.get(api.id).favorite
    assert page.filters["favorite"].value.text() == "0"


def test_live_filters_follow_status_changes(page, make_server):
    api = page.ctx.servers.create(make_server(name="API"))
    page.reload()
    assert page.filters["unknown"].value.text() == "1"
    page.filters["online"].click()
    assert page.no_results.isVisible()
    report(page, api, True)
    assert page.d_status.text() == "Online · 12 ms" and page.details.isVisible()
    report(page, api, False)
    assert page.table.rowCount() == 0 and not page.details.isVisible()
    assert page.filters["offline"].value.text() == "1"
    page.filters["offline"].click()
    assert page.d_error.text() == "Timed out" and page.d_error.isVisible()
    report(page, api, True)
    assert page.selected() is None


def test_duplicate_reveals_unchecked_profile_in_online_view(page, make_server):
    api = page.ctx.servers.create(make_server(name="API"))
    page.reload()
    report(page, api, True)
    page.filters["online"].click()
    page.duplicate_server(page.selected())
    assert page.selected().name == "API (copy)" and page.selected().id != api.id
    assert page.filters["all"].isChecked() and page.table.rowCount() == 2
    assert page.d_status.text() == "Unchecked"


def test_sort_keeps_actions_on_selected_server(page, make_server, monkeypatch):
    api = page.ctx.servers.create(make_server(name="API", port=2222))
    db = page.ctx.servers.create(make_server(name="Database", port=22))
    page.reload()
    page.select_server(api.id)
    page._sort_menu()
    page.sort_menu.actions()[3].trigger()
    assert page.table.item(0, 1).data(Qt.UserRole) == db.id
    page.table.sortItems(0, Qt.AscendingOrder)
    report(page, api, True)
    report(page, db, False)
    assert page.table.item(0, 1).data(Qt.UserRole) == db.id
    assert page.selected().id == api.id and page.d_name.text() == api.name
    opened = []
    monkeypatch.setattr(page, "open_terminal", lambda s: opened.append(s.id))
    page.btn_connect.click()
    assert opened == [api.id]


def test_compact_layout_retains_connection_details(page, qtbot, make_server):
    page.ctx.servers.create(make_server(name="API", group_name="Operations"))
    page.reload()
    qtbot.waitUntil(lambda: not page.table.isColumnHidden(6))
    page.resize(860, 650)
    qtbot.waitUntil(lambda: page.table.isColumnHidden(6))
    assert not page.table.isColumnHidden(1) and not page.table.isColumnHidden(0)
    assert page.d_fields["Group"].text() == "Operations"
    assert page.btn_connect.isVisible() and page.table.horizontalScrollBar().maximum() == 0
