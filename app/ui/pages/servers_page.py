"""Server Manager: groups, searchable table, details panel and CRUD actions."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFormLayout, QHBoxLayout, QHeaderView,
                               QListWidget, QListWidgetItem, QMenu, QSplitter, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from app.models.models import AuthMethod, Server
from app.services.ssh_service import TestResult
from app.ui.components.widgets import (Card, EmptyState, SearchEdit, Spinner, StatusDot,
                                       button, confirm, error_text, hbox, label, show_error)
from app.ui.dialogs.server_dialog import ServerDialog
from app.ui.flows import ensure_host_trusted
from app.ui.pages.base import Page, dot_icon
from app.workers.tasks import run_task

COLS = ("", "Name", "Host", "Port", "User", "Auth", "Group", "Last connected")


class ServersPage(Page):
    key = "servers"
    title = "Server Manager"

    def __init__(self, shell):
        super().__init__(shell)
        self._servers: list[Server] = []
        self._build()
        self.ctx.bus.servers_changed.connect(self.reload)
        self.ctx.bus.server_status.connect(self._status_changed)
        self.reload()

    # -- UI -------------------------------------------------------------------------------------
    def _build(self) -> None:
        from app.ui.components.widgets import PageHeader
        add = button("Add server", "plus", "primary", on_click=self.add_server)
        self.root.addWidget(PageHeader("Servers", "Saved SSH server profiles, grouped and searchable.", [add]))

        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.root.addWidget(split, 1)

        # groups
        gcard = Card(margins=10, spacing=6)
        gcard.lay.addWidget(label("GROUPS", "subtle"))
        self.groups = QListWidget()
        self.groups.setStyleSheet("QListWidget { border: none; background: transparent; }")
        self.groups.currentRowChanged.connect(lambda _r: self._apply_filter())
        gcard.lay.addWidget(self.groups, 1)
        gcard.setMinimumWidth(170)
        gcard.setMaximumWidth(260)
        split.addWidget(gcard)

        # table
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(10)
        self.search = SearchEdit("Search name, host, user, description…")
        self.search.textChanged.connect(lambda _t: self._apply_filter())
        self.spinner = Spinner()
        self.btn_connect = button("Connect", "terminal", on_click=lambda: self._with_selected(self.open_terminal))
        self.btn_sftp = button("SFTP", "folder", on_click=lambda: self._with_selected(self.open_sftp))
        self.btn_test = button("Test", "zap", on_click=lambda: self._with_selected(self.test_server))
        ml.addLayout(hbox(self.search, self.spinner, self.btn_test, self.btn_sftp, self.btn_connect))
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.setSortingEnabled(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.doubleClicked.connect(lambda _i: self._with_selected(self.open_terminal))
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(True)
        hh.resizeSection(0, 34)
        hh.resizeSection(1, 190)
        hh.resizeSection(2, 170)
        hh.resizeSection(3, 60)
        hh.resizeSection(4, 100)
        hh.resizeSection(5, 90)
        hh.resizeSection(6, 110)
        self.table.verticalHeader().setDefaultSectionSize(38)
        ml.addWidget(self.table, 1)
        self.empty = EmptyState("server", "No servers yet",
                                "Add your first server profile to connect with the native OpenSSH client.",
                                button("Add server", "plus", "primary", on_click=self.add_server))
        ml.addWidget(self.empty, 1)
        split.addWidget(mid)

        # details
        self.details = Card(margins=18, spacing=10)
        self.details.setMinimumWidth(290)
        self.details.setMaximumWidth(360)
        self._build_details()
        split.addWidget(self.details)
        split.setStretchFactor(1, 1)

    def _build_details(self) -> None:
        d = self.details.lay
        head = QHBoxLayout()
        self.d_dot = StatusDot("unknown", 10)
        self.d_name = label("Select a server", "h2")
        self.d_name.setWordWrap(True)
        head.addWidget(self.d_dot, 0, Qt.AlignVCenter)
        head.addWidget(self.d_name, 1)
        d.addLayout(head)
        self.d_target = label("", "mono", selectable=True)
        self.d_target.setStyleSheet("color: gray;")
        d.addWidget(self.d_target)
        form = QFormLayout()
        form.setVerticalSpacing(8)
        form.setHorizontalSpacing(12)
        self.d_fields: dict[str, object] = {}
        for key in ("Status", "Auth", "Key", "Group", "Timeout", "Created", "Last connected"):
            v = label("—", wrap=True, selectable=True)
            self.d_fields[key] = v
            form.addRow(label(key, "muted"), v)
        d.addLayout(form)
        self.d_desc = label("", "muted", wrap=True)
        d.addWidget(self.d_desc)
        d.addStretch(1)
        grid = QVBoxLayout()
        grid.setSpacing(8)
        self.d_buttons = [
            button("Open terminal", "terminal", "primary", on_click=lambda: self._with_selected(self.open_terminal)),
            button("Open SFTP", "folder", on_click=lambda: self._with_selected(self.open_sftp)),
            button("Monitor", "activity", on_click=lambda: self._with_selected(self.open_monitor)),
        ]
        self.d_keylogin = button("Set up key login", "key", on_click=lambda: self._with_selected(self.setup_key_login),
                                 tooltip="Create an SSH key, add it to the server and switch this server to key "
                                         "login — no more passwords")
        self.d_buttons.append(self.d_keylogin)
        for b in self.d_buttons:
            grid.addWidget(b)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.d_edit = button("Edit", "edit", on_click=lambda: self._with_selected(self.edit_server))
        self.d_trust = button("Host key", "shield", on_click=lambda: self._with_selected(self.verify_host_key),
                              tooltip="Verify / re-trust the server host key")
        self.d_del = button("", "trash", "danger", tooltip="Delete server",
                            on_click=lambda: self._with_selected(self.delete_server))
        row.addWidget(self.d_edit, 1)
        row.addWidget(self.d_trust, 1)
        row.addWidget(self.d_del)
        grid.addLayout(row)
        d.addLayout(grid)
        self._set_details(None)

    # -- data ---------------------------------------------------------------------------------------------
    def reload(self) -> None:
        self._servers = self.ctx.servers.list()
        current = self.groups.currentItem().data(Qt.UserRole) if self.groups.currentItem() else None
        self.groups.blockSignals(True)
        self.groups.clear()
        all_item = QListWidgetItem(f"All servers  ({len(self._servers)})")
        all_item.setData(Qt.UserRole, None)
        self.groups.addItem(all_item)
        counts: dict[str, int] = {}
        for s in self._servers:
            counts[s.group_name] = counts.get(s.group_name, 0) + 1
        fav = sum(1 for s in self._servers if s.favorite)
        if fav:
            it = QListWidgetItem(f"★ Favorites  ({fav})")
            it.setData(Qt.UserRole, "__fav__")
            self.groups.addItem(it)
        select_row = 0
        for g in sorted(counts, key=str.lower):
            it = QListWidgetItem(f"{g}  ({counts[g]})")
            it.setData(Qt.UserRole, g)
            self.groups.addItem(it)
            if g == current:
                select_row = self.groups.count() - 1
        if current == "__fav__" and fav:
            select_row = 1
        self.groups.setCurrentRow(select_row)
        self.groups.blockSignals(False)
        self._apply_filter()

    def _apply_filter(self) -> None:
        text = self.search.text().strip().lower()
        item = self.groups.currentItem()
        group = item.data(Qt.UserRole) if item else None
        rows = []
        for s in self._servers:
            if group == "__fav__" and not s.favorite:
                continue
            if group and group != "__fav__" and s.group_name != group:
                continue
            hay = " ".join([s.name, s.host, s.username, s.description, s.group_name]).lower()
            if text and text not in hay:
                continue
            rows.append(s)
        selected = self.selected()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for r, s in enumerate(rows):
            state = self.shell.status.state(s.id)
            st = QTableWidgetItem()
            st.setIcon(dot_icon(state))
            st.setData(Qt.UserRole, s.id)
            st.setToolTip(state.capitalize())
            vals = [None, ("★ " if s.favorite else "") + s.name, s.host, str(s.port), s.username,
                    s.auth_method.label, s.group_name, (s.last_connected_at or "never").replace("T", " ")]
            self.table.setItem(r, 0, st)
            for c, v in enumerate(vals[1:], 1):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, s.id)
                if c == 3:
                    it.setData(Qt.DisplayRole, s.port)
                self.table.setItem(r, c, it)
        self.table.setSortingEnabled(True)
        has = bool(self._servers)
        self.table.setVisible(has)
        self.empty.setVisible(not has)
        if selected:
            self.select_server(selected.id)
        elif rows:
            self.table.selectRow(0)
        self._selection_changed()

    def _status_changed(self, server_id: int, _res) -> None:
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it and it.data(Qt.UserRole) == server_id:
                state = self.shell.status.state(server_id)
                it.setIcon(dot_icon(state))
                it.setToolTip(state.capitalize())
        sel = self.selected()
        if sel and sel.id == server_id:
            self._set_details(sel)

    def selected(self) -> Server | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        sid = self.table.item(rows[0].row(), 0).data(Qt.UserRole)
        return next((s for s in self._servers if s.id == sid), None)

    def select_server(self, server_id: int) -> None:
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).data(Qt.UserRole) == server_id:
                self.table.selectRow(r)
                return

    def _selection_changed(self) -> None:
        s = self.selected()
        self._set_details(s)
        if s is not None:
            self.ctx.bus.server_selected.emit(s)                   # plugin hook
        for b in (self.btn_connect, self.btn_sftp, self.btn_test):
            b.setEnabled(s is not None)

    def _set_details(self, s: Server | None) -> None:
        enabled = s is not None
        for b in [*self.d_buttons, self.d_edit, self.d_trust, self.d_del]:
            b.setEnabled(enabled)
        if not s:
            self.d_name.setText("Select a server")
            self.d_target.setText("")
            self.d_desc.setText("")
            for v in self.d_fields.values():
                v.setText("—")  # type: ignore[attr-defined]
            self.d_dot.set_state("unknown")
            return
        state = self.shell.status.state(s.id)
        probe = self.shell.status.status.get(s.id)
        self.d_dot.set_state(state)
        self.d_keylogin.setVisible(s.auth_method is not AuthMethod.KEY)
        self.d_name.setText(s.name)
        self.d_target.setText(f"ssh {s.username}@{s.host}" + (f" -p {s.port}" if s.port != 22 else ""))
        f = self.d_fields
        status = state.capitalize()
        if probe and probe.online and probe.latency_ms is not None:
            status += f" · {probe.latency_ms:.0f} ms"
        elif probe and not probe.online and probe.error:
            status += f" · {probe.error[:60]}"
        f["Status"].setText(status)  # type: ignore[attr-defined]
        f["Auth"].setText(s.auth_method.label + (" (saved)" if s.auth_method is AuthMethod.PASSWORD and s.id and self.ctx.credentials.has_password(s.id) else ""))  # type: ignore[attr-defined]
        key_text = "—"
        if s.auth_method is AuthMethod.KEY:
            k = self.ctx.keys.get(s.key_id) if s.key_id else self.ctx.keys.get_by_path(s.private_key_path)
            key_text = f"{k.name} ({k.key_type})" if k else s.private_key_path
        f["Key"].setText(key_text)  # type: ignore[attr-defined]
        f["Group"].setText(s.group_name)  # type: ignore[attr-defined]
        f["Timeout"].setText(f"{s.connect_timeout}s connect · {s.keepalive_interval or 'no'}s keep-alive")  # type: ignore[attr-defined]
        f["Created"].setText(s.created_at.replace("T", " "))  # type: ignore[attr-defined]
        f["Last connected"].setText((s.last_connected_at or "never").replace("T", " "))  # type: ignore[attr-defined]
        self.d_desc.setText(s.description)

    # -- actions -------------------------------------------------------------------------------------------
    def _with_selected(self, fn) -> None:
        s = self.selected()
        if s:
            fn(s)

    def _context_menu(self, pos) -> None:
        s = self.selected()
        if not s:
            return
        m = QMenu(self)
        m.addAction("Open terminal", lambda: self.open_terminal(s))
        m.addAction("Open SFTP", lambda: self.open_sftp(s))
        m.addAction("Monitor", lambda: self.open_monitor(s))
        m.addSeparator()
        m.addAction("Test connection", lambda: self.test_server(s))
        m.addAction("Verify host key…", lambda: self.verify_host_key(s))
        m.addAction("Set up key login…", lambda: self.setup_key_login(s))
        m.addSeparator()
        m.addAction("Edit…", lambda: self.edit_server(s))
        m.addAction("Duplicate", lambda: self.duplicate_server(s))
        m.addAction("Remove from favorites" if s.favorite else "Add to favorites", lambda: self.toggle_favorite(s))
        m.addAction("Copy SSH command", lambda: self._copy_command(s))
        plugin_items = self.shell.plugin_context_actions("server", {"server": s})
        for text, cb in plugin_items:
            if text == "-":
                m.addSeparator()
            else:
                m.addAction(text, cb)
        m.addSeparator()
        m.addAction("Delete…", lambda: self.delete_server(s))
        m.exec(self.table.viewport().mapToGlobal(pos))

    def _copy_command(self, s: Server) -> None:
        from PySide6.QtGui import QGuiApplication
        try:
            QGuiApplication.clipboard().setText(self.ctx.builder.ssh_interactive(s).display())
            self.toast("SSH command copied to clipboard", "success")
        except Exception as e:  # noqa: BLE001
            self.toast(error_text(e), "error")

    def add_server(self) -> None:
        dlg = ServerDialog(self.ctx, None, self)
        if dlg.exec() == QDialog.Accepted:
            self._save(dlg, created=True)

    def edit_server(self, s: Server) -> None:
        dlg = ServerDialog(self.ctx, s, self)
        if dlg.exec() == QDialog.Accepted:
            self._save(dlg, created=False)

    def _save(self, dlg: ServerDialog, created: bool) -> None:
        try:
            server = self.ctx.servers.create(dlg.server) if created else self.ctx.servers.update(dlg.server)
            if dlg.password:
                self.ctx.credentials.set_password(server.id, dlg.password)
            elif dlg.clear_password:
                self.ctx.credentials.delete_password(server.id)
        except Exception as e:  # noqa: BLE001
            show_error(self, "Could not save server", e)
            return
        self.ctx.log_activity("servers", f"{'Added' if created else 'Updated'} server {server.name} ({server.target})",
                              server=server)
        self.ctx.bus.servers_changed.emit()
        self.select_server(server.id)
        self.toast(f"Server '{server.name}' saved", "success")

    def duplicate_server(self, s: Server) -> None:
        import dataclasses
        base = s.name + " (copy)"
        name, i = base, 2
        while self.ctx.servers.get_by_name(name):
            name, i = f"{base} {i}", i + 1
        copy = dataclasses.replace(s, id=None, name=name, last_connected_at=None)
        new = self.ctx.servers.create(copy)
        self.ctx.log_activity("servers", f"Duplicated server {s.name} as {name}", server=new)
        self.ctx.bus.servers_changed.emit()
        self.select_server(new.id)

    def toggle_favorite(self, s: Server) -> None:
        s.favorite = not s.favorite
        self.ctx.servers.update(s)
        self.ctx.bus.servers_changed.emit()

    def delete_server(self, s: Server) -> None:
        if not confirm(self, "Delete server", f"Delete the server profile <b>{s.name}</b>?",
                       "Delete", danger=True,
                       detail="Its saved password, monitoring history and settings are removed. "
                              "Connection history entries are kept. Remote data is not affected."):
            return
        self.shell.monitors.stop(s.id)
        self.ctx.credentials.delete_password(s.id)
        self.ctx.servers.delete(s.id)
        self.ctx.log_activity("servers", f"Deleted server {s.name} ({s.target})", "warning")
        self.ctx.bus.servers_changed.emit()
        self.toast(f"Server '{s.name}' deleted", "info")

    def open_terminal(self, s: Server) -> None:
        self.ctx.bus.open_terminal.emit(s.id)

    def open_sftp(self, s: Server) -> None:
        self.ctx.bus.open_sftp.emit(s.id)

    def open_monitor(self, s: Server) -> None:
        self.ctx.bus.open_monitor.emit(s.id)

    def test_server(self, s: Server) -> None:
        self.spinner.start()
        self.btn_test.setEnabled(False)

        def run_test() -> None:
            rid = self.ctx.history.start(s, "test")

            def done(res: TestResult) -> None:
                self.spinner.stop()
                self.btn_test.setEnabled(True)
                self.ctx.history.finish(rid, "success" if res.ok else "failed", res.message)
                self.ctx.bus.history_changed.emit()
                self.ctx.log_activity("connection", f"Connection test {s.name}: {res.message}",
                                      "info" if res.ok else "warning", s)
                self.toast(f"{s.name}: {res.message}", "success" if res.ok else "error")

            def failed(e: BaseException) -> None:
                self.spinner.stop()
                self.btn_test.setEnabled(True)
                self.ctx.history.finish(rid, "failed", error_text(e))
                self.ctx.bus.history_changed.emit()
                show_error(self, f"Test {s.name}", e)

            run_task(self.ctx.ssh.test_connection, s, on_done=done, on_error=failed, context=self)

        def abort(msg: str) -> None:
            self.spinner.stop()
            self.btn_test.setEnabled(True)

        ensure_host_trusted(self.ctx, s, self, run_test, abort)

    def setup_key_login(self, s: Server) -> None:
        """One click from password login to SSH key login (see KeyLoginService)."""
        from app.ui.dialogs.key_login_dialog import KeyLoginDialog

        def ready() -> None:
            dlg = KeyLoginDialog(self.ctx, s, self)
            dlg.exec()
            res = dlg.result_info
            if res is None:
                return
            self.ctx.log_activity("security", f"Key login set up for {s.name} with key {res.key.name} "
                                              f"({res.key.fingerprint})"
                                  + ("; saved password removed" if res.password_removed else ""), "info", res.server)
            if res.created_key:
                self.ctx.bus.keys_changed.emit()
            self.ctx.bus.servers_changed.emit()
            self.toast(f"{s.name} now signs in with the key {res.key.name}", "success")

        ensure_host_trusted(self.ctx, s, self, ready)

    def verify_host_key(self, s: Server) -> None:
        known = self.ctx.host_keys.is_known(s.host, s.port)
        if known:
            if not confirm(self, "Host key already trusted",
                           f"A host key for {s.host}:{s.port} is already in your known_hosts file.",
                           "Remove and re-verify", danger=True,
                           detail="Only do this if the server was legitimately reinstalled or its keys "
                                  "rotated. You will be shown the new fingerprint to verify."):
                return
            self.ctx.host_keys.remove(s.host, s.port)
            self.ctx.log_activity("security", f"Removed known host key for {s.host}:{s.port}", "warning", s)
        ensure_host_trusted(self.ctx, s, self, lambda: self.toast(f"Host key for {s.host} is trusted", "success"))


