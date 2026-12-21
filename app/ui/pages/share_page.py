"""LAN Share page: share files with phones and other devices on the same network by QR code or link,
and receive files from them."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.core import file_open
from app.core.qr import encode, to_qimage
from app.services.lan_share import (
    DEFAULT_PORT,
    LanShareServer,
    file_kind,
    fmt_size,
    lan_addresses,
)
from app.services.public_tunnel import available_providers
from app.ui.components.dashboard_widgets import Chip, Hero, hero_button
from app.ui.components.share_widgets import DETAIL, KIND, TRAILING, ShareArt, ShareRows
from app.ui.components.widgets import (
    Card,
    StatusDot,
    button,
    confirm,
    error_text,
    hbox,
    label,
    set_icon,
    show_error,
    tool_button,
)
from app.ui.pages.base import Page


class _Bridge(QObject):
    event = Signal(str, dict)       # delivered on the GUI thread


class DropList(QListWidget):
    files_dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setObjectName("ShareList")
        self.setAccessibleName("Shared files and folders")
        self.setItemDelegate(ShareRows(self))
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.hint = QFrame(self.viewport())
        self.hint.setObjectName("ShareDrop")
        self.hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self.hint)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(5)
        layout.addStretch()
        self.art = ShareArt()
        layout.addWidget(self.art, 0, Qt.AlignHCenter)
        layout.addWidget(label("Drop files or folders here", "h2"), 0, Qt.AlignHCenter)
        layout.addWidget(label("Folders can be browsed or saved as a ZIP.", "muted"), 0, Qt.AlignHCenter)
        layout.addStretch()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.hint.setGeometry(self.viewport().rect())
        self.art.setVisible(self.viewport().height() >= 178)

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


QR_SIZE = 196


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
        self.root.setContentsMargins(22, 18, 22, 16)
        self.root.setSpacing(14)
        title = label("LAN Share")
        title.setObjectName("PageTitle")
        self.status_dot = StatusDot("disconnected", 9)
        self.status = label("", "muted")
        self.btn_toggle = button("Start sharing", "wifi", "primary", on_click=self.toggle)
        self.root.addLayout(hbox(Chip("share", "accent", 44, 23), title, self.status_dot, self.status, None,
                                 self.btn_toggle, spacing=10))

        body = QHBoxLayout()
        body.setSpacing(14)
        self.root.addLayout(body, 1)
        left = QVBoxLayout()
        left.setSpacing(14)
        left.addWidget(self._files_card(), 2)
        left.addWidget(self._activity_card(), 1)
        body.addLayout(left, 3)

        holder = QWidget()
        holder.setObjectName("ScrollContent")
        side = QVBoxLayout(holder)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(12)
        side.addWidget(self._link_card())
        side.addWidget(self._receive_card())
        side.addWidget(self._internet_card())
        side.addStretch(1)
        self.side_scroll = QScrollArea()
        self.side_scroll.setWidgetResizable(True)
        self.side_scroll.setFrameShape(QScrollArea.NoFrame)
        self.side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.side_scroll.setWidget(holder)
        self.side_scroll.setMinimumWidth(348)
        self.side_scroll.setMaximumWidth(424)
        body.addWidget(self.side_scroll, 2)

    def _files_card(self):
        card = Card(margins=16, spacing=12)
        self.btn_files = button("Add files", "plus", on_click=self.add_files, icon_role="accent")
        self.btn_folder = button("Add folder", "folder-plus", on_click=self.add_folder, icon_role="accent")
        card.lay.addLayout(hbox(Chip("folder", "accent", 32, 17), label("Shared items", "h2"), None,
                                 self.btn_files, self.btn_folder))
        self.list = DropList()
        self.list.files_dropped.connect(self.share_paths)
        self.list.itemDoubleClicked.connect(lambda it: file_open.open_with_default_app(it.data(Qt.UserRole + 1)))
        self.list.itemSelectionChanged.connect(self._selection_changed)
        card.lay.addWidget(self.list, 1)
        self.count = label("", "muted")
        self.remove = button("Remove", "trash", "ghost", "Remove selected items from this share", self.remove_selected)
        self.clear = button("Clear all", "eraser", "ghost", "Remove all items from this share", self.clear_files)
        card.lay.addLayout(hbox(self.count, None, self.remove, self.clear, spacing=5))
        return card

    def _activity_card(self):
        card = Card(margins=16, spacing=8)
        card.lay.addLayout(hbox(Chip("activity", "cyan", 32, 17), label("Recent activity", "h2"), None))
        self.activity = QListWidget()
        self.activity.setObjectName("ShareActivity")
        self.activity.setAccessibleName("Sharing activity")
        self.activity.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.activity.setItemDelegate(ShareRows(self.activity, compact=True))
        self.activity.setMouseTracking(True)
        self.activity.itemDoubleClicked.connect(self._activity_open)
        self.activity.hide()
        card.lay.addWidget(self.activity, 1)
        self.no_activity = label("Activity will appear here when you start sharing.", "muted", wrap=True)
        self.no_activity.setAlignment(Qt.AlignCenter)
        card.lay.addWidget(self.no_activity, 1)
        return card

    def _link_card(self):
        panel = Hero()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        self.link_title = label("")
        self.link_title.setObjectName("ShareLinkTitle")
        layout.addWidget(self.link_title, 0, Qt.AlignHCenter)
        self.phone = ShareArt(phone=True)
        layout.addWidget(self.phone, 0, Qt.AlignHCenter)
        self.qr = QLabel()
        self.qr.setObjectName("ShareQR")
        self.qr.setAlignment(Qt.AlignCenter)
        self.qr.setFixedSize(QR_SIZE, QR_SIZE)
        layout.addWidget(self.qr, 0, Qt.AlignHCenter)
        self.state = label("", wrap=True)
        self.state.setAlignment(Qt.AlignCenter)
        self.state.setObjectName("HeroText")
        layout.addWidget(self.state)
        self.address = QComboBox()
        self.address.setAccessibleName("Link address")
        self.address.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.address.currentIndexChanged.connect(self._refresh_link)
        layout.addWidget(self.address)
        self.link_row = QWidget()
        self.link_row.setObjectName("ShareLinks")
        links = QVBoxLayout(self.link_row)
        links.setContentsMargins(0, 0, 0, 0)
        links.setSpacing(9)
        self.url = QLineEdit()
        self.url.setObjectName("ShareURL")
        self.url.setAccessibleName("Sharing link")
        self.url.setReadOnly(True)
        self.url.setAlignment(Qt.AlignCenter)
        links.addWidget(self.url)
        self.btn_copy = hero_button("Copy link", "copy", True, self.copy_link)
        self.btn_open = hero_button("Open", "globe", False, lambda: QDesktopServices.openUrl(QUrl(self.current_url())))
        self.btn_new = hero_button("New link", "refresh", False, self.new_link)
        self.btn_open.setToolTip("Open in browser")
        self.btn_new.setToolTip("Create a new link and revoke the old links and QR codes")
        links.addLayout(hbox(self.btn_copy, self.btn_open, self.btn_new, spacing=6))
        layout.addWidget(self.link_row)
        return panel

    def _receive_card(self):
        card = Card(margins=16, spacing=10)
        self.allow = QCheckBox("Allow devices on this network to send files")
        self.allow.setChecked(self.server.allow_uploads)
        self.allow.toggled.connect(self._set_allow)
        card.lay.addLayout(hbox(Chip("download", "success", 32, 17), label("Receive files", "h2"), None))
        card.lay.addWidget(self.allow)
        self.recv_dir = label(str(self.receive_dir()), "muted", wrap=True, selectable=True)
        self.recv_dir.setTextFormat(Qt.PlainText)
        self.recv_dir.setToolTip(self.recv_dir.text())
        self.recv_dir.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        card.lay.addWidget(self.recv_dir)
        card.lay.addLayout(hbox(button("Open folder", "folder", on_click=self.open_receive_dir),
                                button("Change", "edit", on_click=self.change_receive_dir), None))
        return card

    def _internet_card(self):
        card = Card(margins=16, spacing=10)
        self.net_toggle = button("Internet sharing", "globe", "ghost", on_click=self._toggle_options,
                                 icon_role="purple")
        self.net_toggle.setObjectName("ShareOptions")
        self.net_toggle.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.net_status = label("Off", "muted")
        self.net_arrow = tool_button("chevron-down", "Show internet sharing options", self._toggle_options)
        card.lay.addLayout(hbox(self.net_toggle, self.net_status, self.net_arrow))
        self.options = QWidget()
        net = QVBoxLayout(self.options)
        net.setContentsMargins(0, 0, 0, 0)
        net.setSpacing(9)
        self.net_info = label("", "muted", wrap=True)
        self.net_info.setTextFormat(Qt.PlainText)
        self.net_info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        net.addWidget(self.net_info)
        self.provider = QComboBox()
        self.provider.setAccessibleName("Internet sharing provider")
        self.provider.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for p in available_providers():
            self.provider.addItem(p.name, p.key)
        self.duration = QComboBox()
        self.duration.setAccessibleName("Internet sharing duration")
        for text, minutes in (("Stop after 30 minutes", 30), ("Stop after 1 hour", 60), ("Stop after 4 hours", 240),
                              ("Keep on until I stop it", 0)):
            self.duration.addItem(text, minutes)
        self.duration.setCurrentIndex(1)
        self.public_uploads = QCheckBox("Allow uploads from internet visitors")
        self.public_uploads.toggled.connect(lambda on: setattr(self.server, "allow_public_uploads", on))
        self.btn_net = button("Share over the internet", "globe", on_click=self.toggle_public)
        self.btn_guide = button("Setup guide", "info", on_click=lambda: self.shell.pages["settings"].show_internet_sharing())
        for w in (self.provider, self.duration, self.public_uploads, self.btn_net, self.btn_guide):
            net.addWidget(w)
        self.options.hide()
        card.lay.addWidget(self.options)
        return card

    def _toggle_options(self):
        expand = self.options.isHidden()
        self.options.setVisible(expand)
        self.net_arrow.setToolTip(("Hide" if expand else "Show") + " internet sharing options")
        set_icon(self.net_arrow, "chevrons-up" if expand else "chevron-down")
        if expand:
            QTimer.singleShot(0, self, lambda: self.side_scroll.ensureWidgetVisible(self.btn_guide))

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
            verb = "Sharing" if self.server.running else "Added"
            self.toast(f"{verb} {' and '.join(parts)}" + ("" if self.server.running else " — click Start sharing"),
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
        self.list.clear()
        files = self.server.files()
        folders = sum(f.is_dir for f in files)
        n = len(files) - folders
        counts = ((folders, "folder"), (n, "file"))
        self._item_summary = "  ·  ".join(f"{num} {kind}{'s' if num != 1 else ''}" for num, kind in counts if num)
        for f in files:
            detail = "Folder" if f.is_dir else fmt_size(f.size)
            it = QListWidgetItem(f.name)
            it.setData(Qt.UserRole, f.id)
            it.setData(Qt.UserRole + 1, f.path)
            it.setData(KIND, "folder" if f.is_dir else file_kind(f.name))
            it.setData(DETAIL, str(Path(f.path).parent))
            it.setData(TRAILING, detail)
            it.setData(Qt.AccessibleTextRole, f"{f.name}, {detail}")
            it.setToolTip(f.path)
            self.list.addItem(it)
        self.list.hint.setVisible(not files)
        self.clear.setVisible(bool(files))
        self.remove.setVisible(bool(files))
        self._selection_changed()

    def _selection_changed(self):
        selected = len(self.list.selectedItems())
        self.remove.setEnabled(bool(selected))
        self.count.setText(f"{selected} selected" if selected else self._item_summary)
        self.count.setVisible(bool(self.list.count()))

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
            self._log(f"Internet link ready ({self.tunnel.provider.name})", kind="internet")
            self.toast("Internet link ready — share the link or QR code", "success")
            self._select_public = True
        elif state == FAILED:
            self.server.stop_public()
            self._net_timer.stop()
            self._log("Internet sharing failed", kind="internet")
            show_error(self, "Internet sharing failed", text)
        elif state == STOPPED:
            self.server.stop_public()
            self._net_timer.stop()
            self._log("Internet sharing stopped", kind="internet")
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
        starting = self.tunnel.state == STARTING
        for w in (self.provider, self.duration, self.public_uploads):
            w.setVisible(has)
            w.setEnabled(not active)
        self.btn_net.setVisible(has or active)
        self.net_status.setText("Connecting…" if starting else "Live" if active else "Off")
        self.btn_net.setText("Cancel connection" if starting else
                             "Stop internet sharing" if active else "Share over the internet")
        self.btn_net.setProperty("variant", "danger" if active else None)
        set_icon(self.btn_net, "stop" if active else "globe", "danger" if active else "muted")
        self.btn_net.style().unpolish(self.btn_net)
        self.btn_net.style().polish(self.btn_net)
        if starting:
            self.net_info.setText(getattr(self, "_tunnel_msg", "") or "Connecting…")
        elif self.tunnel.url:
            self.net_info.setText("Anyone with the internet link can open these items. Stop sharing when finished.")
        elif not has:
            self.net_info.setText("Use the setup guide to connect an internet sharing provider, then return here.")
        else:
            self.net_info.setText("Create a public link for people outside your network.")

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
            self.address.setCurrentIndex(max(i, 0))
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
        public = bool(self.tunnel.url) and running
        self.status_dot.set_state("connecting" if public else "connected" if running else "disconnected")
        self.status.setText("LAN and internet sharing active" if public else
                            "Sharing on this network" if running else "Sharing off")
        self.status_dot.setToolTip(self.status.text())
        self.address.setVisible(running and self.address.count() > 1)
        self.address.setToolTip(self.address.currentText())
        self.qr.setVisible(running)
        self.phone.setVisible(not running)
        self.link_row.setVisible(running)
        for b in (self.btn_copy, self.btn_open, self.btn_new):
            b.setEnabled(running)
        self.btn_toggle.setText("Stop sharing" if running else "Start sharing")
        self.btn_toggle.setProperty("variant", "danger" if running else "primary")
        set_icon(self.btn_toggle, "stop" if running else "wifi", "danger" if running else "accent_text")
        self.btn_toggle.style().unpolish(self.btn_toggle)
        self.btn_toggle.style().polish(self.btn_toggle)
        if running:
            url = self.current_url()
            self.link_title.setText("Scan to open")
            modules = encode(url)
            # Integer module sizes preserve the quiet zone and crisp edges for phone cameras.
            scale = max(1, int((QR_SIZE - 12) * self.devicePixelRatioF()) // (len(modules) + 8))
            pixmap = QPixmap.fromImage(to_qimage(modules, scale=scale, border=4))
            pixmap.setDevicePixelRatio(self.devicePixelRatioF())
            self.qr.setPixmap(pixmap)
            if url != self.url.text():
                self.side_scroll.verticalScrollBar().setValue(0)
            self.url.setText(url)
            self.url.setCursorPosition(0)
            self.url.setToolTip(url)
            if self.address.currentData() == "public":
                self.state.setText("Anyone with this public link can open your shared items from the internet.")
            elif self.address.currentData() == "localhost":
                self.state.setText("This link works only on this PC. Connect to a network and restart sharing.")
            else:
                self.state.setText("Anyone on your network with this link can open the shared items.")
        else:
            self.link_title.setText("Connect a device")
            self.qr.clear()
            self.url.clear()
            self.url.setToolTip("")
            self.state.setText("Start sharing to get a QR code.\nScan it on a phone using the same Wi-Fi.")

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
            self.recv_dir.setToolTip(d)

    # -- events -------------------------------------------------------------------------------------------
    def _log(self, text: str, path: str = "", kind: str = "session") -> None:
        self.no_activity.hide()
        self.activity.show()
        stamp = time.strftime("%H:%M")
        it = QListWidgetItem(text)
        it.setData(TRAILING, stamp)
        it.setData(KIND, kind)
        it.setData(Qt.AccessibleTextRole, f"{stamp} {text}")
        it.setToolTip(text)
        if path:
            it.setData(Qt.UserRole, path)
            it.setToolTip(f"{path}\nDouble-click to show in File Explorer")
        self.activity.insertItem(0, it)
        while self.activity.count() > 100:
            self.activity.takeItem(self.activity.count() - 1)

    def _on_event(self, kind: str, info: dict) -> None:
        who = info.get("client", "?")
        if kind == "upload":
            self._log(f"Received {info['name']} ({fmt_size(info['size'])}) from {who}", info["path"], kind)
            self.ctx.log_activity("share", f"Received {info['name']} ({fmt_size(info['size'])}) from {who}")
            self.toast(f"Received {info['name']} from {who}", "success")
        elif kind == "download":
            self._log(f"{who} opened {info['name']}", kind=kind)

    def on_theme_changed(self):
        self.list.viewport().update()
        self.activity.viewport().update()
        self.list.art.update()

    def _activity_open(self, it: QListWidgetItem) -> None:
        path = it.data(Qt.UserRole)
        if path and Path(path).exists():
            file_open.show_in_explorer(path)

    def shutdown(self) -> None:
        self._net_timer.stop()
        self._closed = True             # late "stopped" signals must not touch the closed database
        self.tunnel.stop()
        self.server.stop()
