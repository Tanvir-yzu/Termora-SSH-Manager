"""Port forwarding (SSH tunnels): reach services that listen only on a server (a database on
localhost:5432, an admin panel …) as if they ran on this PC."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFormLayout, QHeaderView,
                               QLineEdit, QMenu, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from app.core.errors import ValidationError
from app.models.models import Tunnel
from app.services.lan_share import lan_addresses
from app.services.tunnel_service import (FAILED, PRESETS, RUNNING, STARTING, STOPPED, TunnelManager,
                                         validate_tunnel)
from app.ui.components.widgets import (Card, EmptyState, PageHeader, StatusDot, button, confirm, error_text,
                                       hbox, label, show_error)
from app.ui.flows import ensure_host_trusted
from app.ui.pages.base import Page

STATE_TEXT = {STOPPED: "Stopped", STARTING: "Starting…", RUNNING: "Running", FAILED: "Failed"}
STATE_DOT = {STOPPED: "unknown", STARTING: "connecting", RUNNING: "online", FAILED: "error"}


class TunnelDialog(QDialog):
    def __init__(self, ctx, tunnel: Tunnel | None, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.tunnel = tunnel
        self.setWindowTitle("Edit tunnel" if tunnel else "New tunnel")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(label("Edit tunnel" if tunnel else "New tunnel", "h2"))
        lay.addWidget(label("Traffic to the local port on this PC is carried through SSH to the server, which "
                            "connects to the remote host and port. “localhost” means the server itself.",
                            "muted", wrap=True))
        form = QFormLayout()
        form.setSpacing(10)
        self.name = QLineEdit(tunnel.name if tunnel else "")
        self.name.setPlaceholderText("e.g. Production database")
        self.server = QComboBox()
        for s in ctx.servers.list():
            self.server.addItem(f"{s.name}  ·  {s.target}", s.id)
        if tunnel:
            self.server.setCurrentIndex(max(0, self.server.findData(tunnel.server_id)))
        self.preset = QComboBox()
        self.preset.addItem("Custom", None)
        for name, port in PRESETS:
            self.preset.addItem(f"{name}  ({port})", port)
        self.preset.activated.connect(self._apply_preset)
        self.remote_host = QLineEdit(tunnel.remote_host if tunnel else "localhost")
        self.remote_port = QSpinBox()
        self.remote_port.setRange(1, 65535)
        self.remote_port.setValue(tunnel.remote_port if tunnel else 5432)
        self.local_port = QSpinBox()
        self.local_port.setRange(1, 65535)
        self.local_port.setValue(tunnel.local_port if tunnel else 5432)
        self.lan = QCheckBox("Let other devices on my network use this tunnel")
        self.lan.setChecked(bool(tunnel and tunnel.share_on_lan))
        self.lan.setToolTip("Listens on all network interfaces (0.0.0.0) instead of only this PC (127.0.0.1). "
                            "Anyone on the same network can then reach the server-side service.")
        self.auto = QCheckBox("Start automatically when Termora opens")
        self.auto.setChecked(bool(tunnel and tunnel.auto_start))
        form.addRow("Name", self.name)
        form.addRow("Server", self.server)
        form.addRow("Service", self.preset)
        form.addRow("Remote host", self.remote_host)
        form.addRow("Remote port", self.remote_port)
        form.addRow("Local port", self.local_port)
        lay.addLayout(form)
        lay.addWidget(self.lan)
        self.lan_warn = label("⚠ Only on networks you trust: the service is not protected by Termora.", "subtle",
                              wrap=True)
        self.lan_warn.setVisible(self.lan.isChecked())
        self.lan.toggled.connect(self.lan_warn.setVisible)
        lay.addWidget(self.lan_warn)
        lay.addWidget(self.auto)
        self.error = label("", "danger", wrap=True, selectable=True)
        self.error.hide()
        lay.addWidget(self.error)
        lay.addLayout(hbox(None, button("Cancel", on_click=self.reject),
                           button("Save", "save", "primary", on_click=self._save)))

    def _apply_preset(self) -> None:
        port = self.preset.currentData()
        if port:
            self.remote_port.setValue(port)
            self.local_port.setValue(port)
            if not self.name.text().strip():
                self.name.setText(self.preset.currentText().split("  (")[0])

    def value(self) -> Tunnel:
        t = Tunnel(name=self.name.text().strip(), server_id=self.server.currentData(),
                   local_port=self.local_port.value(), remote_port=self.remote_port.value(),
                   remote_host=self.remote_host.text().strip() or "localhost", share_on_lan=self.lan.isChecked(),
                   auto_start=self.auto.isChecked())
        if self.tunnel:
            t.id = self.tunnel.id
        return t

    def _save(self) -> None:
        try:
            if self.server.currentData() is None:
                raise ValidationError("Add a server first.")
            validate_tunnel(self.value())
        except ValidationError as e:
            self.error.setText(error_text(e))
            self.error.show()
            return
        self.accept()


class TunnelsPage(Page):
    key = "tunnels"
    title = "Port Forwarding"
    COLS = ["Name", "Server", "On this PC", "On the server", "Status", ""]

    def __init__(self, shell):
        super().__init__(shell)
        self.manager = TunnelManager(self.ctx.builder, self)
        self.manager.state_changed.connect(self._state_changed)
        add = button("New tunnel", "plus", "primary", on_click=self.add_tunnel)
        self.root.addWidget(PageHeader("Port Forwarding", "SSH tunnels: open a service that only runs on a server "
                                       "(database, admin panel …) as if it ran on this PC.", [add]))
        card = Card(margins=12, spacing=8)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        self.table.verticalHeader().setDefaultSectionSize(46)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.Fixed)
        self.table.setColumnWidth(5, 116)
        for i, w in enumerate((200, 180, 170, 190)):
            self.table.setColumnWidth(i, w)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.table.cellDoubleClicked.connect(lambda r, _c: self._edit_row(r))
        self.empty = EmptyState("link", "No tunnels yet",
                                "Example: Server → localhost:5432 makes the server's PostgreSQL reachable at "
                                "localhost:5432 on this PC.",
                                button("New tunnel", "plus", "primary", on_click=self.add_tunnel))
        card.lay.addWidget(self.table, 1)
        card.lay.addWidget(self.empty, 1)
        self.root.addWidget(card, 1)
        self.root.addWidget(label("Tunnels run through OpenSSH (ssh -N -L) with the server's normal login and "
                                  "host-key checks, and stop when Termora closes.", "subtle", wrap=True))
        self._tunnels: list[Tunnel] = []
        self.ctx.bus.servers_changed.connect(self.reload)
        self.reload()
        self._auto_timer = QTimer(self, singleShot=True, interval=1500)
        self._auto_timer.timeout.connect(self._auto_start)
        self._auto_timer.start()

    # -- data ---------------------------------------------------------------------------------------------
    def reload(self) -> None:
        self._tunnels = self.ctx.tunnels.list()
        self.table.setRowCount(len(self._tunnels))
        for r, t in enumerate(self._tunnels):
            s = self.ctx.servers.get(t.server_id)
            local = f"{'0.0.0.0' if t.share_on_lan else 'localhost'}:{t.local_port}"
            cells = [t.name, s.name if s else "?", local, f"{t.remote_host}:{t.remote_port}"]
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                it.setData(Qt.UserRole, t.id)
                if c == 2 and t.share_on_lan:
                    it.setToolTip("Also open to other devices on your network")
                self.table.setItem(r, c, it)
            self._fill_state(r, t)
        has = bool(self._tunnels)
        self.table.setVisible(has)
        self.empty.setVisible(not has)

    def _row_of(self, tunnel_id: int) -> int:
        return next((i for i, t in enumerate(self._tunnels) if t.id == tunnel_id), -1)

    def _fill_state(self, row: int, t: Tunnel) -> None:
        state, msg = self.manager.state(t.id)
        status = QWidget()
        h = hbox(StatusDot(STATE_DOT[state]), spacing=8, margins=0)
        text = label(STATE_TEXT[state] + (f" — {msg}" if msg else ""), "muted" if state == STOPPED else None)
        text.setToolTip(msg)
        h.addWidget(text, 1)
        h.setContentsMargins(6, 0, 6, 0)
        status.setLayout(h)
        self.table.setCellWidget(row, 4, status)
        active = state in (STARTING, RUNNING)
        btn = button("Stop" if active else "Start", "stop" if active else "play",
                     None if active else "primary",
                     on_click=lambda tid=t.id: self.toggle(tid))
        btn.setObjectName("TunnelToggle")
        btn.setMinimumWidth(92)
        wrap = QWidget()
        wh = hbox(btn, spacing=0, margins=0)
        wh.setContentsMargins(6, 4, 6, 4)
        wrap.setLayout(wh)
        self.table.setCellWidget(row, 5, wrap)

    def _state_changed(self, tunnel_id: int, state: str, message: str) -> None:
        r = self._row_of(tunnel_id)
        if r >= 0:
            self._fill_state(r, self._tunnels[r])
        t = self.ctx.tunnels.get(tunnel_id)
        if not t:
            return
        if state == RUNNING and not message.startswith("Running, but"):
            self.ctx.log_activity("tunnel", f"Tunnel {t.name} started ({t.spec})", "info",
                                  self.ctx.servers.get(t.server_id))
        elif state == FAILED:
            self.ctx.log_activity("tunnel", f"Tunnel {t.name} failed: {message}", "warning",
                                  self.ctx.servers.get(t.server_id))
            self.toast(f"Tunnel {t.name}: {message}", "error")

    # -- actions ------------------------------------------------------------------------------------------
    def toggle(self, tunnel_id: int) -> None:
        if self.manager.is_active(tunnel_id):
            self.manager.stop(tunnel_id)
        else:
            self.start(tunnel_id)

    def start(self, tunnel_id: int, quiet: bool = False) -> None:
        t = self.ctx.tunnels.get(tunnel_id)
        s = self.ctx.servers.get(t.server_id) if t else None
        if not t or not s:
            return

        def go() -> None:
            try:
                self.manager.start(t, s)
            except Exception as e:  # noqa: BLE001
                if quiet:
                    self.toast(f"Tunnel {t.name}: {error_text(e)}", "error")
                else:
                    show_error(self, f"Start tunnel {t.name}", e)

        ensure_host_trusted(self.ctx, s, self, go)

    def _auto_start(self) -> None:
        for t in self.ctx.tunnels.list():
            if t.auto_start and not self.manager.is_active(t.id):
                self.start(t.id, quiet=True)

    def add_tunnel(self) -> None:
        if not self.ctx.servers.list():
            self.toast("Add a server first, then create a tunnel through it.", "warning")
            return
        dlg = TunnelDialog(self.ctx, None, self)
        if dlg.exec() == QDialog.Accepted:
            t = self.ctx.tunnels.create(dlg.value())
            self.reload()
            self.start(t.id)

    def _edit_row(self, row: int) -> None:
        if 0 <= row < len(self._tunnels):
            self.edit_tunnel(self._tunnels[row].id)

    def edit_tunnel(self, tunnel_id: int) -> None:
        t = self.ctx.tunnels.get(tunnel_id)
        if not t:
            return
        dlg = TunnelDialog(self.ctx, t, self)
        if dlg.exec() != QDialog.Accepted:
            return
        was_active = self.manager.is_active(tunnel_id)
        self.ctx.tunnels.update(dlg.value())
        self.reload()
        if was_active:
            self.manager.stop(tunnel_id)
            QTimer.singleShot(800, lambda: self.start(tunnel_id))

    def delete_tunnel(self, tunnel_id: int) -> None:
        t = self.ctx.tunnels.get(tunnel_id)
        if not t or not confirm(self, "Delete tunnel?", f"Delete the tunnel “{t.name}”?", "Delete", danger=True):
            return
        self.manager.stop(tunnel_id)
        self.ctx.tunnels.delete(tunnel_id)
        self.reload()

    def addresses(self, t: Tunnel) -> list[str]:
        out = [f"localhost:{t.local_port}"]
        if t.share_on_lan:
            out += [f"{ip}:{t.local_port}" for ip in lan_addresses()]
        return out

    def _menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        t = self._tunnels[row]
        m = QMenu(self)
        m.addAction("Stop" if self.manager.is_active(t.id) else "Start", lambda: self.toggle(t.id))
        m.addAction("Open in browser", lambda: QDesktopServices.openUrl(QUrl(f"http://localhost:{t.local_port}/")))
        for addr in self.addresses(t):
            m.addAction(f"Copy {addr}", lambda a=addr: (QGuiApplication.clipboard().setText(a),
                                                       self.toast(f"Copied {a}", "success")))
        m.addSeparator()
        m.addAction("Edit…", lambda: self.edit_tunnel(t.id))
        m.addAction("Delete…", lambda: self.delete_tunnel(t.id))
        m.exec(self.table.viewport().mapToGlobal(pos))

    def shutdown(self) -> None:
        self._auto_timer.stop()
        self.manager.stop_all()
