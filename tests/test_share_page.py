"""LAN Share controls and rendered QR codes using a local-only test server."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt

from app.core.context import AppContext
from app.core.openssh import detect
from app.core.qr import encode
from app.security.credentials import CredentialStore
from app.services.public_tunnel import RUNNING, STOPPED, Provider
from app.ui.pages import share_page
from tests.test_qr import _read


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring, monkeypatch):
    ctx = AppContext(tmp_path / "share.db", credentials=CredentialStore("ShareTest"),
                     openssh=detect(probe_version=False))
    ctx.settings.set("share_receive_dir", str(tmp_path / "Received"))
    monkeypatch.setattr(share_page, "lan_addresses", lambda: ["127.0.0.1"])
    monkeypatch.setattr(share_page, "available_providers", list)
    view = share_page.SharePage(SimpleNamespace(ctx=ctx))
    start = view.server.start
    monkeypatch.setattr(view.server, "start", lambda _port: start(port=0, host="127.0.0.1"))
    qtbot.addWidget(view)
    view.resize(860, 650)
    view.show()
    yield view
    view.shutdown()
    ctx.close()


def test_drop_and_remove_items(page, tmp_path):
    folder = tmp_path / "Projects"
    folder.mkdir()
    doc = tmp_path / "Notes.txt"
    doc.write_text("test")
    assert page.list.hint.isVisible()
    page.list.files_dropped.emit([str(folder), str(doc)])
    assert page.count.text() == "1 folder  ·  1 file"
    assert not page.server.running and not page.list.hint.isVisible()
    assert not page.remove.isEnabled()
    page.list.setCurrentRow(0)
    assert page.count.text() == "1 selected"
    page.remove.click()
    assert page.count.text() == "1 file"
    assert page.ctx.settings.get("share_files") == [str(doc.resolve())]
    page.clear.click()
    assert page.list.hint.isVisible() and not page.server.files()
    assert folder.exists() and doc.read_text() == "test"


def read_displayed_qr(page):
    image = page.qr.pixmap().toImage()
    side = len(encode(page.current_url()))
    step = image.width() // (side + 8)
    centers = [(i + 4) * step + step // 2 for i in range(side)]
    return _read([[image.pixelColor(x, y).red() < 128 for x in centers] for y in centers])


def test_start_rotate_and_stop(page):
    assert page.phone.isVisible() and not page.btn_copy.isEnabled()
    page.btn_toggle.click()
    url = page.current_url()
    assert url.startswith("http://127.0.0.1:") and page.qr.isVisible()
    assert page.url.text() == read_displayed_qr(page) == url
    page.btn_new.click()
    assert page.current_url() != url and read_displayed_qr(page) == page.current_url()
    assert page.activity.isVisible() and not page.no_activity.isVisible()
    page.btn_toggle.click()
    assert page.phone.isVisible() and page.qr.pixmap().isNull()
    assert not page.url.text() and not page.url.toolTip() and not page.server.running
    assert not page.btn_new.isEnabled() and not page.btn_open.isEnabled()


def test_upload_settings_and_activity(page, tmp_path):
    page.allow.click()
    assert page.server.allow_uploads and page.ctx.settings.get("share_allow_uploads")
    assert not page.server.allow_public_uploads
    page.net_toggle.click()
    assert page.options.isVisible() and page.btn_guide.isVisible()
    assert not page.btn_net.isVisible() and not page.tunnel.active
    path = str(tmp_path / "sample.png")
    page._on_event("upload", {"client": "127.0.0.1", "path": path, "name": "sample.png", "size": 123})
    assert page.activity.item(0).data(Qt.UserRole) == path
    assert "sample.png" in page.activity.item(0).text()


def test_public_link_reveals_qr_and_keeps_status_visible(page, qtbot):
    page.btn_toggle.click()
    page.net_arrow.click()
    scroll = page.side_scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: scroll.value() > 0)
    page.tunnel.provider = Provider("ngrok", "ngrok", "ngrok", "")
    page.tunnel.state = RUNNING
    page.tunnel.url = "https://example.test"
    page._tunnel_changed(RUNNING, page.tunnel.url)
    assert scroll.value() == 0 and page.net_status.text() == "Live"
    assert read_displayed_qr(page) == page.current_url()
    page.address.setCurrentIndex(page.address.findData("127.0.0.1"))
    assert "internet" in page.status.text() and page.current_url().startswith("http://127.0.0.1:")
    page.tunnel.state, page.tunnel.url = STOPPED, ""
    page._tunnel_changed(STOPPED, "")
    assert page.net_status.text() == "Off" and not page.tunnel.active
