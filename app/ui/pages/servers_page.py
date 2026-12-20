"""Server Manager: groups, searchable table, details panel and CRUD actions."""
from __future__ import annotations

from collections import Counter

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.models.models import AuthMethod, Server
from app.services.ssh_service import TestResult
from app.ui.components.dashboard_widgets import Chip, Hero, hero_button
from app.ui.components.server_list import (
    COLS,
    FAVORITE,
    STATE,
    STATES,
    TARGET,
    ServerFilter,
    ServerTable,
)
from app.ui.components.widgets import (
    Card,
    EmptyState,
    IconLabel,
    PageHeader,
    SearchEdit,
    Spinner,
    StatusDot,
    button,
    confirm,
    error_text,
    label,
    set_icon,
    show_error,
    tool_button,
)
from app.ui.dialogs.server_dialog import ServerDialog
from app.ui.flows import ensure_host_trusted
from app.ui.pages.base import Page
from app.workers.tasks import run_task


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

    def _build(self) -> None:
        self.root.setContentsMargins(24, 20, 24, 20)
        self.root.setSpacing(14)
        self.check_all = button("Check status", "refresh", on_click=self.shell.status.probe_all,
                                tooltip="Check SSH availability for every saved server")
        self.add = button("Add server", "plus", "primary", on_click=self.add_server)
        self.header = PageHeader("Servers", "SSH connections and access settings", [self.check_all, self.add])
        self.root.addWidget(self.header)

        self.filters = {}
        self.filter_group = QButtonGroup(self)
        self.summary = QWidget()
        row = QHBoxLayout(self.summary)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        for key, title, glyph, role in (
            ("all", "All servers", "server", "accent"), ("online", "Online", "activity", "success"),
            ("offline", "Offline", "wifi-off", "danger"), ("unknown", "Unchecked", "clock", "muted"),
            ("favorite", "Favorites", "star", "warning"),
        ):
            tile = ServerFilter(title, glyph, role)
            self.filters[key] = tile
            self.filter_group.addButton(tile)
            row.addWidget(tile, 1)
        self.filters["all"].setChecked(True)
        self.filter_group.buttonClicked.connect(self._apply_filter)
        self.root.addWidget(self.summary)

        self.split = QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(14)
        self.root.addWidget(self.split, 1)

        self.list_card = Card(margins=14, spacing=12)
        self.list_card.setMinimumWidth(395)
        self.split.addWidget(self.list_card)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.search = SearchEdit("Search servers…")
        self.search.setToolTip("Search by server name, host, user, group or description")
        self.search.textChanged.connect(self._apply_filter)
        self.groups = QComboBox()
        self.groups.setAccessibleName("Filter by group")
        self.groups.setFixedWidth(148)
        self.groups.currentIndexChanged.connect(self._apply_filter)
        self.sort = tool_button("sort", "Sort servers")
        self.sort.setObjectName("ServerSort")
        self.sort.setPopupMode(QToolButton.InstantPopup)
        self.sort_menu = QMenu(self.sort)
        self.sort_menu.aboutToShow.connect(self._sort_menu)
        self.sort.setMenu(self.sort_menu)
        toolbar.addWidget(self.search, 1)
        toolbar.addWidget(self.groups)
        toolbar.addWidget(self.sort)
        self.list_card.lay.addLayout(toolbar)

        self.table = ServerTable()
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.doubleClicked.connect(lambda _: self._with_selected(self.open_terminal))
        self.list_card.lay.addWidget(self.table, 1)
        self.no_results = EmptyState("search", "No matching servers", "Try another name, group or status.",
                                     button("Clear filters", "x", on_click=self._clear_filters))
        self.list_card.lay.addWidget(self.no_results, 1)
        footer = QHBoxLayout()
        self.row_count = label("", "muted")
        footer.addWidget(self.row_count)
        footer.addStretch()
        self.open_hint = label("Double-click to open a terminal", "subtle")
        footer.addWidget(self.open_hint)
        self.list_card.lay.addLayout(footer)

        self.details = QScrollArea()
        self.details.setWidgetResizable(True)
        self.details.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.details.setMinimumWidth(324)
        self.details.setMaximumWidth(440)
        self._build_details()
        self.split.addWidget(self.details)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        self.split.setSizes([900, 358])

        self.empty = QWidget()
        blank = QVBoxLayout(self.empty)
        blank.setContentsMargins(0, 0, 0, 0)
        intro = Hero()
        content = QHBoxLayout(intro)
        content.setContentsMargins(30, 26, 36, 26)
        text = QVBoxLayout()
        title = label("Connect your first server")
        title.setObjectName("HeroTitle")
        text.addWidget(title)
        sub = label("Save an SSH profile to open a terminal, transfer files and monitor your server.", wrap=True)
        sub.setObjectName("HeroText")
        text.addWidget(sub)
        text.addSpacing(10)
        text.addWidget(hero_button("Add server", "plus", True, self.add_server), 0, Qt.AlignLeft)
        content.addLayout(text, 1)
        content.addWidget(Chip("server", "#bce8ff", 94, 52))
        blank.addWidget(intro)
        blank.addStretch()
        self.root.addWidget(self.empty, 1)

    def _build_details(self) -> None:
        body = QWidget()
        body.setObjectName("ScrollContent")
        self.details.setWidget(body)
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        identity = Hero()
        head = QVBoxLayout(identity)
        head.setContentsMargins(18, 15, 18, 16)
        head.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(Chip("server", "#c7e6ff", 36, 20))
        self.d_dot = StatusDot("unknown", 9)
        row.addWidget(self.d_dot)
        self.d_status = label("")
        self.d_status.setObjectName("ServerHealth")
        row.addWidget(self.d_status, 1)
        self.star = tool_button("star", "Favorite", lambda: self._with_selected(self.toggle_favorite))
        self.d_edit = tool_button("edit", "Edit server", lambda: self._with_selected(self.edit_server), "accent_text")
        row.addWidget(self.star)
        row.addWidget(self.d_edit)
        head.addLayout(row)
        self.d_name = label("", wrap=True)
        self.d_name.setObjectName("ServerHeading")
        self.d_name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        head.addWidget(self.d_name)
        command = QFrame()
        command.setObjectName("ServerCommand")
        cmd = QHBoxLayout(command)
        cmd.setContentsMargins(10, 3, 4, 3)
        self.d_target = label("", "mono", wrap=True, selectable=True)
        self.d_target.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        cmd.addWidget(self.d_target, 1)
        self.copy = tool_button("copy", "Copy SSH command", lambda: self._with_selected(self._copy_command),
                                "accent_text")
        cmd.addWidget(self.copy)
        head.addWidget(command)
        col.addWidget(identity)

        card = Card(margins=16, spacing=12)
        col.addWidget(card, 1)
        self.spinner = Spinner()
        self.btn_connect = button("Open terminal", "terminal", "primary",
                                  on_click=lambda: self._with_selected(self.open_terminal))
        self.btn_test = button("Test", "zap", tooltip="Test the SSH connection",
                               on_click=lambda: self._with_selected(self.test_server))
        self.btn_sftp = button("SFTP", "folder", on_click=lambda: self._with_selected(self.open_sftp))
        monitor = button("Monitor", "activity", on_click=lambda: self._with_selected(self.open_monitor))
        actions = QGridLayout()
        actions.setSpacing(8)
        actions.addWidget(self.btn_connect, 0, 0, 1, 3)
        for i, b in enumerate((self.btn_sftp, monitor, self.btn_test)):
            b.setObjectName("ServerAction")
            actions.addWidget(b, 1, i)
        card.lay.addLayout(actions)
        meta = QHBoxLayout()
        meta.addWidget(IconLabel("info", "accent", 17))
        meta.addWidget(label("Connection details", "h2"), 1)
        meta.addWidget(self.spinner)
        card.lay.addLayout(meta)
        self.d_error = label("", "muted", wrap=True, selectable=True)
        card.lay.addWidget(self.d_error)
        fields = QGridLayout()
        fields.setVerticalSpacing(10)
        fields.setHorizontalSpacing(10)
        fields.setColumnStretch(1, 1)
        self.d_fields: dict[str, QLabel] = {"Status": self.d_status}
        self.field_names = {}
        for i, key in enumerate(("Group", "Auth", "Key", "Timeout", "Created", "Last connected")):
            caption = label(key, "muted")
            value = label("", wrap=True, selectable=True)
            value.setAlignment(Qt.AlignRight | Qt.AlignTop)
            value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            fields.addWidget(caption, i, 0, Qt.AlignTop)
            fields.addWidget(value, i, 1)
            self.field_names[key] = caption
            self.d_fields[key] = value
        card.lay.addLayout(fields)
        self.d_desc = label("", "muted", wrap=True, selectable=True)
        self.d_desc.setObjectName("ServerNotes")
        card.lay.addWidget(self.d_desc)
        for field in (self.d_name, self.d_target, self.d_desc, self.d_error, *self.d_fields.values()):
            field.setTextFormat(Qt.PlainText)
        card.lay.addStretch()
        self.d_keylogin = button("Set up key login", "key", on_click=lambda: self._with_selected(self.setup_key_login),
                                 tooltip="Create an SSH key and set it up on this server")
        card.lay.addWidget(self.d_keylogin)
        bottom = QHBoxLayout()
        self.d_trust = button("Host key", "shield", on_click=lambda: self._with_selected(self.verify_host_key),
                              tooltip="Verify or re-trust the server host key")
        self.d_del = button("Delete", "trash", "danger", tooltip="Delete server",
                            on_click=lambda: self._with_selected(self.delete_server))
        bottom.addWidget(self.d_trust, 1)
        bottom.addWidget(self.d_del)
        card.lay.addLayout(bottom)
        self.d_buttons = [self.btn_connect, self.btn_sftp, self.btn_test, monitor, self.d_keylogin,
                          self.d_edit, self.d_trust, self.d_del, self.star, self.copy]
        self._testing = False

    # -- data ---------------------------------------------------------------------------------------------
    def reload(self) -> None:
        self._servers = self.ctx.servers.list()
        self._by_id = {s.id: s for s in self._servers}
        current = self.groups.currentData()
        counts = Counter(s.group_name for s in self._servers)
        with QSignalBlocker(self.groups):
            self.groups.clear()
            self.groups.addItem("All groups")
            for group in sorted(counts, key=str.casefold):
                self.groups.addItem(f"{group or 'Ungrouped'}  ({counts[group]})", group)
            self.groups.setCurrentIndex(max(0, self.groups.findData(current)))
        self._update_counts()
        has = bool(self._servers)
        for widget in (self.check_all, self.add, self.summary, self.split):
            widget.setVisible(has)
        self.empty.setVisible(not has)
        self._apply_filter()

    def _update_counts(self):
        counts = Counter(self.shell.status.state(s.id) for s in self._servers)
        counts["all"] = len(self._servers)
        counts["favorite"] = sum(s.favorite for s in self._servers)
        for key, tile in self.filters.items():
            tile.set_count(counts[key])

    def _sort_menu(self):
        self.sort_menu.clear()
        head = self.table.horizontalHeader()
        for col, title in enumerate(COLS):
            active = col == head.sortIndicatorSection()
            ascending = active and head.sortIndicatorOrder() == Qt.AscendingOrder
            suffix = ("  ↑" if ascending else "  ↓") if active else ""
            order = Qt.DescendingOrder if ascending else Qt.AscendingOrder
            self.sort_menu.addAction(title + suffix,
                                     lambda checked=False, c=col, o=order: self.table.sortItems(c, o))

    def _clear_filters(self):
        self.filters["all"].setChecked(True)
        with QSignalBlocker(self.groups):
            self.groups.setCurrentIndex(0)
        if self.search.text():
            self.search.clear()
        else:
            self._apply_filter()

    def _matches(self, s):
        active = self.filter_group.checkedButton()
        if active is self.filters["favorite"]:
            if not s.favorite:
                return False
        elif active is not self.filters["all"] and active is not self.filters[self.shell.status.state(s.id)]:
            return False
        group = self.groups.currentData()
        if group is not None and s.group_name != group:
            return False
        query = self.search.text().strip().casefold()
        return not query or query in f"{s.name} {s.target} {s.description} {s.group_name} {s.port}".casefold()

    def _apply_filter(self) -> None:
        selected = self.selected()
        rows = [s for s in self._servers if self._matches(s)]
        with QSignalBlocker(self.table):
            self.table.setSortingEnabled(False)
            self.table.clearSelection()
            self.table.setRowCount(len(rows))
            for r, s in enumerate(rows):
                last = s.last_connected_at.replace("T", " ") if s.last_connected_at else ""
                values = ("", s.name, s.host, s.port, s.username, s.auth_method.label, s.group_name,
                          last[:16] or "Never")
                for col, value in enumerate(values):
                    item = QTableWidgetItem()
                    item.setData(Qt.UserRole, s.id)
                    item.setData(Qt.DisplayRole, value)
                    item.setToolTip(str(value))
                    if col == 0:
                        self._set_row_status(item, s.id)
                    elif col == 1:
                        item.setData(TARGET, s.target)
                        item.setData(FAVORITE, s.favorite)
                        item.setToolTip(f"{s.name}  ·  {s.target}")
                        item.setData(Qt.AccessibleTextRole, f"{s.name}, {s.target}")
                    self.table.setItem(r, col, item)
            self.table.setSortingEnabled(True)
            if selected:
                self.select_server(selected.id)
            if rows and not self.table.selectionModel().hasSelection():
                self.table.selectRow(0)
        total = len(self._servers)
        self.row_count.setText(f"{len(rows)} of {total} {'server' if total == 1 else 'servers'}")
        self.table.setVisible(bool(rows))
        self.open_hint.setVisible(bool(rows))
        self.no_results.setVisible(not rows)
        self._selection_changed()

    def _set_row_status(self, item, server_id):
        state = self.shell.status.state(server_id)
        item.setData(STATE, state)
        item.setText(STATES[state][0])
        probe = self.shell.status.status.get(server_id)
        detail = ""
        if probe:
            if probe.online and probe.latency_ms is not None:
                detail = f" · {probe.latency_ms:.0f} ms"
            elif probe.error:
                detail = f" · {probe.error}"
        item.setToolTip(item.text() + detail)

    def _status_changed(self, server_id: int, _res) -> None:
        server = self._by_id.get(server_id)
        if not server:
            return
        self._update_counts()
        row = self._find_row(server_id)
        if (row is not None) != self._matches(server):
            self._apply_filter()
            return
        if row is not None:
            self._set_row_status(self.table.item(row, 0), server_id)
            if self.selected() is server:
                self._show_status(server)

    def selected(self) -> Server | None:
        rows = self.table.selectionModel().selectedRows()
        if rows:
            return self._by_id.get(rows[0].data(Qt.UserRole))
        return None

    def _find_row(self, server_id: int):
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(Qt.UserRole) == server_id:
                return row
        return None

    def select_server(self, server_id: int) -> None:
        row = self._find_row(server_id)
        if row is not None:
            self.table.selectRow(row)

    def _reveal(self, server_id):
        if self._find_row(server_id) is None:
            self._clear_filters()
        self.select_server(server_id)

    def _selection_changed(self) -> None:
        s = self.selected()
        self.details.setVisible(bool(s))
        for b in self.d_buttons:
            b.setEnabled(s is not None)
        self.btn_test.setEnabled(s is not None and not self._testing)
        if s is not None:
            self._set_details(s)
            self.ctx.bus.server_selected.emit(s)

    def _show_status(self, s):
        state = self.shell.status.state(s.id)
        self.d_dot.set_state(state)
        probe = self.shell.status.status.get(s.id)
        status = STATES[state][0]
        if probe and probe.online and probe.latency_ms is not None:
            status += f" · {probe.latency_ms:.0f} ms"
        self.d_status.setText(status)
        self.d_error.setText(probe.error if probe and not probe.online else "")
        self.d_error.setVisible(bool(self.d_error.text()))

    def _set_details(self, s: Server) -> None:
        self._show_status(s)
        self.d_keylogin.setVisible(s.auth_method is not AuthMethod.KEY)
        self.d_name.setText(s.name)
        self.d_name.setToolTip(s.name)
        self.d_target.setText("ssh " + (f"-p {s.port} " if s.port != 22 else "") + f"{s.username}@{s.host}")
        self.d_target.setToolTip(self.d_target.text())
        set_icon(self.star, "star", "warning" if s.favorite else "accent_text", 18)
        self.star.setToolTip("Remove from favorites" if s.favorite else "Add to favorites")
        f = self.d_fields
        saved = s.auth_method is AuthMethod.PASSWORD and self.ctx.credentials.has_password(s.id)
        f["Auth"].setText(s.auth_method.label + (" (saved)" if saved else ""))
        use_key = s.auth_method is AuthMethod.KEY
        self.field_names["Key"].setVisible(use_key)
        f["Key"].setVisible(use_key)
        if use_key:
            k = self.ctx.keys.get(s.key_id) if s.key_id else self.ctx.keys.get_by_path(s.private_key_path)
            f["Key"].setText(f"{k.name} ({k.key_type})" if k else s.private_key_path)
        f["Group"].setText(s.group_name or "Ungrouped")
        keepalive = f"{s.keepalive_interval}s keep-alive" if s.keepalive_interval else "Keep-alive off"
        f["Timeout"].setText(f"{s.connect_timeout}s connect · {keepalive}")
        f["Created"].setText(s.created_at.replace("T", " ")[:16])
        f["Last connected"].setText((s.last_connected_at or "Never").replace("T", " ")[:16])
        self.d_desc.setText(s.description)
        self.d_desc.setVisible(bool(s.description))
        self.details.verticalScrollBar().setValue(0)

    def on_theme_changed(self):
        self.table.viewport().update()

    # -- actions -------------------------------------------------------------------------------------------
    def _with_selected(self, fn) -> None:
        s = self.selected()
        if s:
            fn(s)

    def _context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        self.table.selectRow(row)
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
        self._reveal(server.id)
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
        self._reveal(new.id)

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
        if self._testing:
            return
        self._testing = True
        self.spinner.start()
        self.btn_test.setEnabled(False)

        def finish():
            self._testing = False
            self.spinner.stop()
            self.btn_test.setEnabled(self.selected() is not None)

        def run_test() -> None:
            rid = self.ctx.history.start(s, "test")

            def done(res: TestResult) -> None:
                finish()
                self.ctx.history.finish(rid, "success" if res.ok else "failed", res.message)
                self.ctx.bus.history_changed.emit()
                self.ctx.log_activity("connection", f"Connection test {s.name}: {res.message}",
                                      "info" if res.ok else "warning", s)
                self.toast(f"{s.name}: {res.message}", "success" if res.ok else "error")

            def failed(e: BaseException) -> None:
                finish()
                self.ctx.history.finish(rid, "failed", error_text(e))
                self.ctx.bus.history_changed.emit()
                show_error(self, f"Test {s.name}", e)

            run_task(self.ctx.ssh.test_connection, s, on_done=done, on_error=failed, context=self)

        def abort(msg: str) -> None:
            finish()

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


