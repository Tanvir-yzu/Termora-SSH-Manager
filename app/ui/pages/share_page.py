"""LAN Share page: share files with phones and other devices on the same network by QR code or link,
and receive files from them."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFileIconProvider,
                               QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QScrollArea, QVBoxLayout,
                               QWidget)

from app.core import file_open
from app.core.qr import encode, to_qimage
from app.services.lan_share import DEFAULT_PORT, LanShareServer, fmt_size, lan_addresses
from app.services.public_tunnel import available_providers
from app.ui.components.widgets import (Card, IconLabel, PageHeader, button, confirm, error_text, hbox, label,
                                       show_error)
from app.ui.pages.base import Page


class _Bridge(QObject):
    event = Signal(str, dict)       # delivered on the GUI thread


class DropList(QListWidget):
    files_dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dragMoveEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragMoveEvent(e)

    def dropEvent(self, e) -> None:
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            e.acceptProposedAction()


QR_SIZE = 220


def default_receive_dir() -> Path:
    return Path.home() / "Downloads" / "Termora Received"


class SharePage(Page):
    key = "share"
    title = "LAN Share"

    def __init__(self, shell):
        super().__init__(shell)
        self._bridge = _Bridge(self)
        self._bridge.event.connect(self._on_event)
        from app.services.public_tunnel import set_custom_agent_path
        set_custom_agent_path("loclx", self.ctx.settings.get("share_loclx_path") or None)
        self.server = LanShareServer(self.receive_dir(), self._bridge.event.emit)
        self.server.allow_uploads = bool(self.ctx.settings.get("share_allow_uploads", False))
        try:
            quota_gb = max(1, int(self.ctx.settings.get("share_upload_quota_gb", 20) or 20))
        except (TypeError, ValueError):
            quota_gb = 20
        self.server.upload_quota = quota_gb * 1024 ** 3
        self._icons = QFileIconProvider()
        from app.services.public_tunnel import PublicTunnel
        self.tunnel = PublicTunnel(self)
        self.tunnel.state_changed.connect(self._tunnel_changed)
        self._net_timer = QTimer(self, singleShot=True)
        self._net_timer.timeout.connect(self._auto_stop_public)
        self._select_public = False
        self._build()
        self._refresh_public()
        for p in self.ctx.settings.get("share_files", []) or []:
            if Path(p).exists():
                try:
                    self.server.add(p)
                except (OSError, ValueError):
                    pass
        self._refresh_files()
        self._refresh_link()

    # -- build --------------------------------------------------------------------------------------------
    def _build(self) -> None:
        self.btn_toggle = button("Start sharing", "globe", "primary", on_click=self.toggle)
        self.root.addWidget(PageHeader("LAN Share", "Share files with phones and other devices on the same "
                                       "Wi-Fi or network: they scan the QR code — no app needed.",
                                       [self.btn_toggle]))
        body = QHBoxLayout()
        body.setSpacing(18)

        # shared files
        files = Card(margins=14, spacing=10)
        head = hbox(IconLabel("file", "accent", 16), label("Shared files", "h2"), None, spacing=8)
        self.count = label("", "subtle")
        head.addWidget(self.count)
        files.lay.addLayout(head)
        self.list = DropList()
        self.list.setObjectName("ShareList")
        self.list.files_dropped.connect(self.share_paths)
        self.list.itemDoubleClicked.connect(lambda it: file_open.open_with_default_app(it.data(Qt.UserRole + 1)))
        files.lay.addWidget(self.list, 1)
        self.drop_hint = label("Drag files or folders here. On the phone, folders open like a file browser "
                               "and can be downloaded as one ZIP; videos play right in the browser.",
                               "subtle", wrap=True)
        files.lay.addWidget(self.drop_hint)
        files.lay.addLayout(hbox(button("Add files…", "plus", on_click=self.add_files),
                                 button("Add folder…", "folder-plus", on_click=self.add_folder),
                                 button("Remove", "trash", on_click=self.remove_selected), None,
                                 button("Clear", on_click=self.clear_files)))
        body.addWidget(files, 3)

        # link + QR + receive
        side = QVBoxLayout()
        side.setSpacing(14)
        link = Card(margins=16, spacing=10)
        link.lay.addWidget(label("Open on another device", "h2"))
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignCenter)
        self.qr.setFixedSize(QR_SIZE, QR_SIZE)
        self.qr.setStyleSheet("background: #ffffff; border-radius: 10px; color: #6b7280;")
        link.lay.addWidget(self.qr, 0, Qt.AlignHCenter)
        self.address = QComboBox()
        self.address.currentIndexChanged.connect(lambda _i: self._refresh_link())
        link.lay.addWidget(self.address)
        self.url = label("", "mono", wrap=True, selectable=True)
        self.url.setAlignment(Qt.AlignCenter)
        link.lay.addWidget(self.url)
        self.btn_copy = button("Copy link", "copy", on_click=self.copy_link)
        self.btn_open = button("Open", "globe", on_click=lambda: QDesktopServices.openUrl(QUrl(self.current_url())))
        self.btn_new = button("New link", "refresh", tooltip="Make a new secret link; devices that had the old "
                                                            "one lose access", on_click=self.new_link)
        link.lay.addLayout(hbox(self.btn_copy, self.btn_open, self.btn_new))
        self.state = label("", "subtle", wrap=True)
        link.lay.addWidget(self.state)
        side.addWidget(link)

        net = Card(margins=16, spacing=8)
        net.lay.addLayout(hbox(IconLabel("globe", "accent", 16), label("Share over the internet", "h2"), None,
                               spacing=8))
        self.net_info = label("", "subtle", wrap=True)
        net.lay.addWidget(self.net_info)
        self.provider = QComboBox()
        for p in available_providers():
            self.provider.addItem(p.name, p.key)
        self.duration = QComboBox()
        for text, minutes in (("Stop after 30 minutes", 30), ("Stop after 1 hour", 60), ("Stop after 4 hours", 240),
                              ("Keep on until I stop it", 0)):
            self.duration.addItem(text, minutes)
        self.duration.setCurrentIndex(1)
        self.public_uploads = QCheckBox("Also let internet visitors send files to this PC")
        self.public_uploads.toggled.connect(lambda on: setattr(self.server, "allow_public_uploads", on))
        self.btn_net = button("Share over the internet", "globe", on_click=self.toggle_public)
        net.lay.addWidget(self.provider)
        net.lay.addWidget(self.duration)
        net.lay.addWidget(self.public_uploads)
        net.lay.addWidget(self.btn_net)
        self.btn_guide = button("Setup guide (ngrok / Cloudflare)", "info",
                                on_click=lambda: self.shell.pages["settings"].show_internet_sharing())
        net.lay.addWidget(self.btn_guide)
        side.addWidget(net)

        recv = Card(margins=16, spacing=8)
        recv.lay.addWidget(label("Receive files", "h2"))
        self.allow = QCheckBox("Let devices send files to this PC")
        self.allow.setChecked(self.server.allow_uploads)
        self.allow.toggled.connect(self._set_allow)
        recv.lay.addWidget(self.allow)
        self.recv_dir = label(str(self.receive_dir()), "subtle", wrap=True, selectable=True)
        recv.lay.addWidget(self.recv_dir)
        recv.lay.addLayout(hbox(button("Open folder", "folder", on_click=self.open_receive_dir),
                                button("Change…", on_click=self.change_receive_dir), None))
        side.addWidget(recv)

        act = Card(margins=16, spacing=8)
        act.lay.addWidget(label("Activity", "h2"))
        self.activity = QListWidget()
        self.activity.setObjectName("ShareActivity")
        self.activity.itemDoubleClicked.connect(self._activity_open)
        self.activity.setMinimumHeight(110)
        act.lay.addWidget(self.activity, 1)
        side.addWidget(act, 1)

        holder = QWidget()
        holder.setObjectName("ScrollContent")
        holder.setLayout(side)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(holder)
        scroll.setMinimumWidth(360)
        scroll.setMaximumWidth(440)
        body.addWidget(scroll, 2)
        self.root.addLayout(body, 1)

    # -- files --------------------------------------------------------------------------------------------
    def receive_dir(self) -> Path:
        return Path(self.ctx.settings.get("share_receive_dir") or default_receive_dir())

    def share_paths(self, paths: list[str]) -> None:
        files = folders = 0
        for p in paths:
            try:
                item = self.server.add(p)
            except (OSError, ValueError) as e:
                self.toast(str(e) if isinstance(e, ValueError) else f"Not found: {p}", "warning")
                continue
            if item.is_dir:
                folders += 1
            else:
                files += 1
        self._save_files()
        self._refresh_files()
        if files or folders:
            parts = ([f"{folders} folder{'s' if folders != 1 else ''}"] if folders else []) + \
                    ([f"{files} file{'s' if files != 1 else ''}"] if files else [])
            self.toast(f"Sharing {' and '.join(parts)}" + ("" if self.server.running else " — click Start sharing"),
                       "success")

    def add_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Share a folder", str(Path.home()))
        if d:
            self.share_paths([d])

    def add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Share files", str(Path.home()))
        if paths:
            self.share_paths(paths)

    def remove_selected(self) -> None:
        for it in self.list.selectedItems():
            self.server.remove(it.data(Qt.UserRole))
        self._save_files()
        self._refresh_files()

    def clear_files(self) -> None:
        for f in self.server.files():
            self.server.remove(f.id)
        self._save_files()
        self._refresh_files()

    def _save_files(self) -> None:
        self.ctx.settings.set("share_files", [f.path for f in self.server.files()])

    def _refresh_files(self) -> None:
        from PySide6.QtCore import QFileInfo
        self.list.clear()
        files = self.server.files()
        for f in files:
            detail = "folder" if f.is_dir else fmt_size(f.size)
            it = QListWidgetItem(self._icons.icon(QFileInfo(f.path)), f"{f.name}    ·    {detail}")
            it.setData(Qt.UserRole, f.id)
            it.setData(Qt.UserRole + 1, f.path)
            it.setToolTip(f.path)
            self.list.addItem(it)
        self.count.setText(f"{len(files)} file{'s' if len(files) != 1 else ''}")

    def on_show(self) -> None:
        self.reload_providers()

    def reload_providers(self) -> None:
        """Look for ngrok/cloudflared again (e.g. installed while Termora was open)."""
        if self.tunnel.active:
            return
        current = self.provider.currentData()
        self.provider.clear()
        for p in available_providers():
            self.provider.addItem(p.name, p.key)
        i = self.provider.findData(current)
        if i >= 0:
            self.provider.setCurrentIndex(i)
        self._refresh_public()

    # -- internet ----------------------------------------------------------------------------------------
    def _provider(self):
        key = self.provider.currentData()
        return next((p for p in available_providers() if p.key == key), None)

    def toggle_public(self) -> None:
        if self.tunnel.active:
            self.tunnel.stop()
            return
        provider = self._provider()
        if provider is None:
            return
        n = len(self.server.files())
        uploads = "Internet visitors can also send files to this PC." if self.public_uploads.isChecked() else \
            "Internet visitors can only view and download; they cannot send files."
        if not confirm(self, "Share over the internet?",
                       f"Anyone in the world who gets the link can open the {n} shared item(s) until you stop "
                       f"sharing. The traffic passes through {provider.name}'s servers (encrypted with https on "
                       f"the way). {uploads}",
                       "Share over the internet", danger=True,
                       detail=f"{provider.note} {self.duration.currentText()}. Use “New link” to cut off "
                              "everyone who has the current link."):
            return
        if not self.server.running:
            self.toggle()
            if not self.server.running:
                return
        # The tunnel points at a separate 127.0.0.1-only listener: everyone arriving there is an internet
        # visitor, whatever headers the request carries.
        self.tunnel.start(provider, self.server.start_public())
        self.ctx.log_activity("share", f"Internet sharing started via {provider.name} ({n} items)", "warning")
        self._refresh_public()

    def _tunnel_changed(self, state: str, text: str) -> None:
        if getattr(self, "_closed", False):
            return
        self._tunnel_msg = text
        from app.services.public_tunnel import FAILED, RUNNING, STOPPED
        if state == RUNNING:
            minutes = self.duration.currentData() or 0
            if minutes:
                self._net_timer.start(minutes * 60 * 1000)
            self._log(f"Internet link ready ({self.tunnel.provider.name})")
            self.toast("Internet link ready — share the link or QR code", "success")
            self._select_public = True
        elif state == FAILED:
            self.server.stop_public()
            self._net_timer.stop()
            self._log("Internet sharing failed")
            show_error(self, "Internet sharing failed", text)
        elif state == STOPPED:
            self.server.stop_public()
            self._net_timer.stop()
            self._log("Internet sharing stopped")
            self.ctx.log_activity("share", "Internet sharing stopped")
        self._refresh_public()
        self._rebuild_addresses()
        self._refresh_link()

    def _auto_stop_public(self) -> None:
        if self.tunnel.active:
            self.tunnel.stop()
            self.toast("Internet sharing stopped (time limit reached)", "info")

    def _refresh_public(self) -> None:
        from app.services.public_tunnel import STARTING
        has = self.provider.count() > 0
        active = self.tunnel.active
        for w in (self.provider, self.duration, self.public_uploads):
            w.setVisible(has)
            w.setEnabled(not active)
        self.btn_net.setVisible(has)
        self.btn_net.setText("Connecting…" if self.tunnel.state == STARTING else
                             "Stop internet sharing" if active else "Share over the internet")
        self.btn_net.setProperty("variant", "danger" if active else None)
        self.btn_net.style().unpolish(self.btn_net)
        self.btn_net.style().polish(self.btn_net)
        if not has:
            self.net_info.setText("To share with people outside your Wi-Fi, install one of these (free), then "
                                  "come back to this page:\n• Cloudflare (no account): winget install "
                                  "Cloudflare.cloudflared\n• ngrok: winget install ngrok.ngrok, then ngrok config "
                                  "add-authtoken <token>")
        elif self.tunnel.state == STARTING:
            self.net_info.setText(getattr(self, "_tunnel_msg", "") or "Connecting…")
        elif self.tunnel.url:
            self.net_info.setText(f"Live on the internet: {self.tunnel.url}  ·  pick “Internet” under the QR code.")
        else:
            self.net_info.setText("Get an https link that works from anywhere (mobile data, another city…). "
                                  "Off until you start it.")

    def _rebuild_addresses(self) -> None:
        current = self.address.currentData()
        self.address.blockSignals(True)
        self.address.clear()
        if self.server.running:
            if self.tunnel.url:
                self.address.addItem(f"Internet  {self.tunnel.url.replace('https://', '')}", "public")
            for ip in lan_addresses() or ["localhost"]:
                self.address.addItem(f"Wi-Fi / network  {ip}", ip)
            want = "public" if getattr(self, "_select_public", False) else current
            self._select_public = False
            i = self.address.findData(want)
            self.address.setCurrentIndex(i if i >= 0 else 0)
        self.address.blockSignals(False)

    # -- sharing ------------------------------------------------------------------------------------------
    def toggle(self) -> None:
        if self.server.running:
            if self.tunnel.active:
                self.tunnel.stop()
            self.server.stop()
            self._log("Stopped sharing")
        else:
            try:
                port = self.server.start(int(self.ctx.settings.get("share_port", DEFAULT_PORT) or DEFAULT_PORT))
            except OSError as e:
                show_error(self, "Could not start sharing", error_text(e))
                return
            self._log(f"Sharing on port {port}")
            self.ctx.log_activity("share", f"LAN share started on port {port} ({len(self.server.files())} files)")
        self._refresh_link()

    def new_link(self) -> None:
        self.server.new_link()
        self._refresh_link()
        self.toast("New link created. Old links and QR codes no longer work.", "info")

    def current_url(self) -> str:
        if not self.server.running:
            return ""
        host = self.address.currentData() or "localhost"
        if host == "public" and self.tunnel.url:
            return f"{self.tunnel.url}/{self.server.public_token}/"     # never the LAN secret
        return self.server.url(host)

    def _refresh_link(self) -> None:
        running = self.server.running
        if (running and self.address.count() == 0) or (not running and self.address.count()):
            self._rebuild_addresses()
        self.address.setVisible(running and self.address.count() > 1)
        for b in (self.btn_copy, self.btn_open, self.btn_new):
            b.setEnabled(running)
        self.btn_toggle.setText("Stop sharing" if running else "Start sharing")
        self.btn_toggle.setProperty("variant", "danger" if running else "primary")
        self.btn_toggle.style().unpolish(self.btn_toggle)
        self.btn_toggle.style().polish(self.btn_toggle)
        if running:
            url = self.current_url()
            img = to_qimage(encode(url), scale=7, border=3)
            self.qr.setPixmap(QPixmap.fromImage(img).scaled(QR_SIZE - 8, QR_SIZE - 8, Qt.KeepAspectRatio,
                                                            Qt.FastTransformation))
            self.url.setText(url)
            if self.address.currentData() == "public":
                self.state.setText("Internet link: works from anywhere. Anyone who gets it can open the shared "
                                   "files — stop internet sharing when you are done.")
            else:
                self.state.setText("Phones must be on the same Wi-Fi. If they can't connect, allow Termora in "
                                   "Windows Firewall for private networks. Anyone with this link on your network "
                                   "can open the shared files.")
        else:
            self.qr.clear()
            self.qr.setText("Click “Start sharing”\nto get a QR code")
            self.url.setText("")
            self.state.setText("Not sharing. Nothing on this PC is reachable from the network.")

    def copy_link(self) -> None:
        QGuiApplication.clipboard().setText(self.current_url())
        self.toast("Link copied", "success")

    # -- receive ------------------------------------------------------------------------------------------
    def _set_allow(self, on: bool) -> None:
        self.server.allow_uploads = on
        self.ctx.settings.set("share_allow_uploads", on)

    def open_receive_dir(self) -> None:
        d = self.receive_dir()
        d.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def change_receive_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Save received files in", str(self.receive_dir()))
        if d:
            self.ctx.settings.set("share_receive_dir", d)
            self.server.receive_dir = Path(d)
            self.recv_dir.setText(d)

    # -- events -------------------------------------------------------------------------------------------
    def _log(self, text: str, path: str = "") -> None:
        it = QListWidgetItem(f"{time.strftime('%H:%M')}  {text}")
        if path:
            it.setData(Qt.UserRole, path)
            it.setToolTip(f"{path}\nDouble-click to show in File Explorer")
        self.activity.insertItem(0, it)
        while self.activity.count() > 100:
            self.activity.takeItem(self.activity.count() - 1)

    def _on_event(self, kind: str, info: dict) -> None:
        who = info.get("client", "?")
        if kind == "upload":
            self._log(f"Received {info['name']} ({fmt_size(info['size'])}) from {who}", info["path"])
            self.ctx.log_activity("share", f"Received {info['name']} ({fmt_size(info['size'])}) from {who}")
            self.toast(f"Received {info['name']} from {who}", "success")
        elif kind == "download":
            self._log(f"{who} opened {info['name']}")

    def _activity_open(self, it: QListWidgetItem) -> None:
        path = it.data(Qt.UserRole)
        if path and Path(path).exists():
            file_open.show_in_explorer(path)

    def shutdown(self) -> None:
        self._net_timer.stop()
        self._closed = True             # late "stopped" signals must not touch the closed database
        self.tunnel.stop()
        self.server.stop()
