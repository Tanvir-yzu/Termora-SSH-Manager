"""SSH Key Manager: generate, import, inspect, export and load keys into ssh-agent."""
from __future__ import annotations

import getpass
import socket
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
                               QHBoxLayout, QHeaderView, QMenu, QPlainTextEdit, QSplitter, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from app.models.models import AuthMethod, SSHKey
from app.services.key_service import AGENT_RUNNING, AGENT_UNAVAILABLE, AgentStatus
from app.ui.components.widgets import (Card, EmptyState, IconLabel, PageHeader, Spinner, button, confirm,
                                       error_text, hbox, label, show_error)
from app.ui.components import icons
from app.ui.dialogs.misc_dialogs import KeyGenerateDialog, ask_text
from app.ui.pages.base import Page
from app.workers.tasks import run_task

COLS = ("Name", "Type", "Fingerprint", "Agent", "Location")


class KeysPage(Page):
    key = "keys"
    title = "SSH Key Manager"

    def __init__(self, shell):
        super().__init__(shell)
        self.keys: list[SSHKey] = []
        self.agent = AgentStatus(AGENT_UNAVAILABLE, [])
        self._build()
        self.ctx.bus.keys_changed.connect(self.reload)
        self.reload()
        self._discovered_once = False

    def _build(self) -> None:
        gen = button("Generate key", "key", "primary", on_click=self.generate)
        imp = button("Import", "download", on_click=self.import_key)
        scan = button("Scan ~/.ssh", "search", on_click=lambda: self.discover(True))
        self.root.addWidget(PageHeader("SSH Keys", "Manage key pairs used for public-key authentication.", [scan, imp, gen]))

        # agent banner
        self.banner = QFrame()
        self.banner.setObjectName("Banner")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(14, 10, 10, 10)
        self.banner_icon = IconLabel("shield", "accent", 20)
        bl.addWidget(self.banner_icon)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.agent_title = label("ssh-agent", "h2")
        self.agent_text = label("Checking agent status…", "muted", wrap=True)
        col.addWidget(self.agent_title)
        col.addWidget(self.agent_text)
        bl.addLayout(col, 1)
        self.agent_spinner = Spinner()
        bl.addWidget(self.agent_spinner)
        self.btn_start_agent = button("Start agent service", "play", on_click=self.start_agent,
                                      tooltip="Enables and starts the Windows 'OpenSSH Authentication Agent' service (requires administrator approval)")
        bl.addWidget(self.btn_start_agent)
        bl.addWidget(button("", "refresh", tooltip="Refresh agent status", on_click=self.refresh_agent))
        self.root.addWidget(self.banner)

        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(True)
        for c, w in enumerate((160, 90, 300, 80)):
            hh.resizeSection(c, w)
        ll.addWidget(self.table)
        self.empty = EmptyState("key", "No keys registered",
                                "Generate a new Ed25519 key, import an existing private key, or scan your ~/.ssh folder.",
                                button("Generate key", "key", "primary", on_click=self.generate))
        ll.addWidget(self.empty)
        split.addWidget(left)

        self.details = Card(margins=18, spacing=10)
        self.details.setMinimumWidth(360)
        d = self.details.lay
        self.d_name = label("Select a key", "h2")
        d.addWidget(self.d_name)
        form = QFormLayout()
        form.setVerticalSpacing(8)
        self.d = {k: label("—", wrap=True, selectable=True) for k in ("Type", "Fingerprint", "Comment", "Private key", "Passphrase", "Used by")}
        for k, v in self.d.items():
            form.addRow(label(k, "muted"), v)
        self.d["Fingerprint"].setProperty("role", "mono")
        d.addLayout(form)
        d.addWidget(label("Public key", "muted"))
        self.pub = QPlainTextEdit()
        self.pub.setReadOnly(True)
        self.pub.setStyleSheet("font-family: 'Cascadia Mono', Consolas, monospace; font-size: 9pt;")
        self.pub.setFixedHeight(110)
        self.pub.setPlaceholderText("Only the PUBLIC key is ever displayed here.")
        d.addWidget(self.pub)
        self.btn_copy = button("Copy public key", "copy", on_click=self.copy_public)
        self.btn_export = button("Export…", "upload", on_click=self.export_public)
        d.addLayout(hbox(self.btn_copy, self.btn_export))
        self.btn_agent_add = button("Add to agent", "plus", on_click=self.agent_add)
        self.btn_agent_rm = button("Remove from agent", "x", on_click=self.agent_remove)
        d.addLayout(hbox(self.btn_agent_add, self.btn_agent_rm))
        self.btn_assign = button("Use for server…", "link", on_click=self.assign)
        self.btn_delete = button("Remove", "trash", "danger", on_click=self.delete_key)
        d.addLayout(hbox(self.btn_assign, self.btn_delete))
        d.addStretch(1)
        split.addWidget(self.details)
        split.setStretchFactor(0, 1)
        self.root.addWidget(split, 1)

    # ----------------------------------------------------------------------- data
    def on_show(self) -> None:
        self.refresh_agent()
        if not self._discovered_once:
            self._discovered_once = True
            self.discover(False)

    def reload(self) -> None:
        sel = self.selected()
        self.keys = self.ctx.keys.list()
        self.table.setRowCount(len(self.keys))
        for r, k in enumerate(self.keys):
            loaded = k.fingerprint in self.agent.fingerprints
            vals = [k.name, f"{k.key_type} {k.bits or ''}".strip(), k.fingerprint,
                    "Loaded" if loaded else "—", k.private_key_path]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, k.id)
                if c == 0:
                    it.setIcon(icons.icon("lock" if k.has_passphrase else "key"))
                if c == 3 and loaded:
                    it.setForeground(Qt.darkGreen)
                self.table.setItem(r, c, it)
        self.table.setVisible(bool(self.keys))
        self.empty.setVisible(not self.keys)
        if sel:
            for r, k in enumerate(self.keys):
                if k.id == sel.id:
                    self.table.selectRow(r)
        elif self.keys:
            self.table.selectRow(0)
        self._selection_changed()

    def selected(self) -> SSHKey | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        kid = self.table.item(rows[0].row(), 0).data(Qt.UserRole)
        return next((k for k in self.keys if k.id == kid), None)

    def _selection_changed(self) -> None:
        k = self.selected()
        for b in (self.btn_copy, self.btn_export, self.btn_agent_add, self.btn_agent_rm, self.btn_assign, self.btn_delete):
            b.setEnabled(k is not None)
        if not k:
            self.d_name.setText("Select a key")
            for v in self.d.values():
                v.setText("—")
            self.pub.clear()
            return
        self.d_name.setText(k.name)
        self.d["Type"].setText(f"{k.key_type} {k.bits or ''} bit".strip())
        self.d["Fingerprint"].setText(k.fingerprint)
        self.d["Comment"].setText(k.comment or "—")
        exists = Path(k.private_key_path).is_file()
        self.d["Private key"].setText(k.private_key_path + ("" if exists else "  (missing!)"))
        self.d["Passphrase"].setText("Protected" if k.has_passphrase else "None")
        users = [s.name for s in self.ctx.servers.list() if s.key_id == k.id or
                 (s.private_key_path and Path(s.private_key_path) == Path(k.private_key_path))]
        self.d["Used by"].setText(", ".join(users) or "No servers")
        try:
            self.pub.setPlainText(self.ctx.key_service.read_public_key(k))
        except Exception as e:  # noqa: BLE001
            self.pub.setPlainText(f"[{error_text(e)}]")
        loaded = k.fingerprint in self.agent.fingerprints
        self.btn_agent_add.setEnabled(not loaded and self.agent.state != AGENT_UNAVAILABLE)
        self.btn_agent_rm.setEnabled(loaded)

    def _menu(self, pos) -> None:
        k = self.selected()
        if not k:
            return
        m = QMenu(self)
        m.addAction("Copy public key", self.copy_public)
        m.addAction("Export public key…", self.export_public)
        m.addAction("Rename…", self.rename)
        m.addSeparator()
        m.addAction("Add to ssh-agent", self.agent_add)
        m.addAction("Remove from ssh-agent", self.agent_remove)
        m.addAction("Use for server…", self.assign)
        m.addSeparator()
        m.addAction("Remove…", self.delete_key)
        m.exec(self.table.viewport().mapToGlobal(pos))

    # ----------------------------------------------------------------------- agent
    def refresh_agent(self) -> None:
        self.agent_spinner.start()

        def done(st: AgentStatus) -> None:
            self.agent_spinner.stop()
            self.agent = st
            ok = st.state != AGENT_UNAVAILABLE
            self.banner.setObjectName("Banner" if ok else "BannerWarn")
            self.banner.style().unpolish(self.banner)
            self.banner.style().polish(self.banner)
            self.banner_icon.set_role("success" if ok else "warning")
            self.agent_title.setText("ssh-agent is running" if ok else "ssh-agent is not running")
            self.agent_text.setText(
                f"{len(st.fingerprints)} key(s) loaded. Servers using 'SSH agent' authentication can use them."
                if st.state == AGENT_RUNNING else
                "The agent is running with no keys loaded." if ok else
                "The Windows 'OpenSSH Authentication Agent' service is stopped or disabled. Start it to use agent authentication.")
            self.btn_start_agent.setVisible(not ok)
            self.reload()

        run_task(self.ctx.key_service.agent_status, on_done=done, on_error=lambda e: self.agent_spinner.stop(), context=self)

    def start_agent(self) -> None:
        if not confirm(self, "Start ssh-agent service",
                       "Windows will ask for administrator approval to set the 'OpenSSH Authentication Agent' "
                       "service to Manual start and start it.", "Continue"):
            return
        try:
            self.ctx.key_service.start_agent_elevated()
        except Exception as e:  # noqa: BLE001
            show_error(self, "Could not start ssh-agent", e)
            return
        self.ctx.log_activity("keys", "Requested start of the ssh-agent service")
        from PySide6.QtCore import QTimer
        QTimer.singleShot(3500, self.refresh_agent)

    def agent_add(self) -> None:
        k = self.selected()
        if not k:
            return
        passphrase = ""
        if k.has_passphrase:
            passphrase = ask_text(self, "Key passphrase", f"Enter the passphrase for {k.name}.", password=True)
            if passphrase is None:
                return

        def done(_r) -> None:
            self.ctx.log_activity("keys", f"Added key {k.name} ({k.fingerprint}) to ssh-agent")
            self.toast(f"{k.name} added to ssh-agent", "success")
            self.refresh_agent()

        run_task(self.ctx.key_service.agent_add, k, passphrase, on_done=done,
                 on_error=lambda e: show_error(self, "ssh-add failed", e), context=self)

    def agent_remove(self) -> None:
        k = self.selected()
        if not k:
            return
        try:
            self.ctx.key_service.agent_remove(k)
        except Exception as e:  # noqa: BLE001
            show_error(self, "ssh-add -d failed", e)
            return
        self.ctx.log_activity("keys", f"Removed key {k.name} from ssh-agent")
        self.toast(f"{k.name} removed from ssh-agent", "success")
        self.refresh_agent()

    # ----------------------------------------------------------------------- key actions
    def _register(self, path: Path, name: str | None = None) -> SSHKey | None:
        existing = self.ctx.keys.get_by_path(str(path))
        if existing:
            return existing
        model = self.ctx.key_service.build_model(path, name)
        return self.ctx.keys.create(model)

    def generate(self) -> None:
        dlg = KeyGenerateDialog(self, f"{getpass.getuser()}@{socket.gethostname()}")
        if dlg.exec() != QDialog.Accepted:
            return
        ktype, fname, comment, passphrase, add_agent = dlg.values
        self.shell.busy(True, "Generating key…")

        def work() -> SSHKey:
            path = self.ctx.key_service.generate(ktype, fname, comment, passphrase)
            return self._register(path)

        def done(k: SSHKey) -> None:
            self.shell.busy(False)
            self.ctx.log_activity("keys", f"Generated {k.key_type} key {k.name} ({k.fingerprint})")
            self.ctx.bus.keys_changed.emit()
            self.toast(f"Key {k.name} generated", "success")
            if add_agent:
                self._select(k.id)
                if passphrase:
                    run_task(self.ctx.key_service.agent_add, k, passphrase,
                             on_done=lambda _r: self.refresh_agent(),
                             on_error=lambda e: show_error(self, "ssh-add failed", e), context=self)
                else:
                    self.agent_add()

        def failed(e: BaseException) -> None:
            self.shell.busy(False)
            show_error(self, "Key generation failed", e)

        run_task(work, on_done=done, on_error=failed, context=self)

    def import_key(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import private key", str(Path.home()), "All files (*)")
        if not path:
            return
        copy = confirm(self, "Import key", "Copy the key into your ~/.ssh folder with owner-only permissions?",
                       "Copy into ~/.ssh", detail="Choose Cancel to register the key at its current location instead.")
        try:
            dest = self.ctx.key_service.import_key(path, copy_into_ssh_dir=copy)
            k = self.ctx.keys.get_by_path(str(dest))
            if not k:
                if not Path(str(dest) + ".pub").is_file():
                    passphrase = ""
                    model = self.ctx.key_service
                    if model.is_encrypted(dest):
                        passphrase = ask_text(self, "Key passphrase",
                                              "The public key file is missing. Enter the passphrase to derive it.", password=True) or ""
                    model.derive_public_key(SSHKey(name=dest.name, private_key_path=str(dest)), passphrase)
                k = self._register(dest)
        except Exception as e:  # noqa: BLE001
            show_error(self, "Import failed", e)
            return
        self.ctx.log_activity("keys", f"Imported key {k.name} ({k.fingerprint})")
        self.ctx.bus.keys_changed.emit()
        self._select(k.id)
        self.toast(f"Key {k.name} imported", "success")

    def discover(self, explicit: bool) -> None:
        def work() -> int:
            added = 0
            for p in self.ctx.key_service.discover():
                if not self.ctx.keys.get_by_path(str(p)):
                    try:
                        if not Path(str(p) + ".pub").is_file():
                            continue
                        self._register(p)
                        added += 1
                    except Exception:  # noqa: BLE001
                        continue
            return added

        def done(n: int) -> None:
            if n:
                self.ctx.log_activity("keys", f"Discovered {n} key(s) in {self.ctx.key_service.keys_dir}")
                self.ctx.bus.keys_changed.emit()
            if explicit:
                self.toast(f"Found {n} new key(s) in {self.ctx.key_service.keys_dir}", "success" if n else "info")

        run_task(work, on_done=done, on_error=lambda e: self.toast(error_text(e), "error"), context=self)

    def _select(self, key_id: int) -> None:
        for r, k in enumerate(self.keys):
            if k.id == key_id:
                self.table.selectRow(r)

    def copy_public(self) -> None:
        k = self.selected()
        if not k:
            return
        try:
            QGuiApplication.clipboard().setText(self.ctx.key_service.read_public_key(k))
            self.toast("Public key copied to clipboard", "success")
        except Exception as e:  # noqa: BLE001
            show_error(self, "Copy failed", e)

    def export_public(self) -> None:
        k = self.selected()
        if not k:
            return
        dest, _ = QFileDialog.getSaveFileName(self, "Export public key", str(Path.home() / f"{Path(k.private_key_path).name}.pub"),
                                              "Public key (*.pub);;All files (*)")
        if dest:
            try:
                self.ctx.key_service.export_public_key(k, dest)
                self.toast(f"Public key exported to {dest}", "success")
            except Exception as e:  # noqa: BLE001
                show_error(self, "Export failed", e)

    def rename(self) -> None:
        k = self.selected()
        if not k:
            return
        name = ask_text(self, "Rename key", "Display name (the key file is not renamed).", k.name)
        if name and name.strip():
            k.name = name.strip()
            self.ctx.keys.update(k)
            self.ctx.bus.keys_changed.emit()

    def assign(self) -> None:
        k = self.selected()
        if not k:
            return
        servers = self.ctx.servers.list()
        if not servers:
            self.toast("No servers to assign. Add a server first.", "warning")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Use key for server")
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.addWidget(label(f"Use {k.name} for:", "h2"))
        combo = QComboBox()
        for s in servers:
            combo.addItem(f"{s.name}  ·  {s.target}", s.id)
        lay.addWidget(combo)
        lay.addWidget(label("The server's authentication method is switched to 'SSH key'. Make sure the public "
                            "key is in ~/.ssh/authorized_keys on the server.", "muted", wrap=True))
        lay.addLayout(hbox(None, button("Cancel", on_click=dlg.reject), button("Assign", "link", "primary", on_click=dlg.accept)))
        if dlg.exec() != QDialog.Accepted:
            return
        s = self.ctx.servers.get(combo.currentData())
        s.auth_method, s.key_id, s.private_key_path = AuthMethod.KEY, k.id, k.private_key_path
        self.ctx.servers.update(s)
        self.ctx.credentials.delete_password(s.id)
        self.ctx.log_activity("keys", f"Assigned key {k.name} to server {s.name}", server=s)
        self.ctx.bus.servers_changed.emit()
        self._selection_changed()
        self.toast(f"{s.name} now uses {k.name}", "success")

    def delete_key(self) -> None:
        k = self.selected()
        if not k:
            return
        if not confirm(self, "Remove key", f"Remove <b>{k.name}</b> from Termora?", "Remove", danger=True,
                       detail="The key files stay on disk unless you also choose to delete them in the next step. "
                              "Servers using this key keep their key path."):
            return
        delete_files = confirm(self, "Delete key files?",
                               f"Also permanently delete the key files?\n{k.private_key_path}",
                               "Delete files", danger=True,
                               detail="This cannot be undone. Any server that only trusts this key will become inaccessible.")
        self.ctx.keys.delete(k.id)
        if delete_files:
            for p in (Path(k.private_key_path), Path(k.private_key_path + ".pub")):
                try:
                    p.unlink(missing_ok=True)
                except OSError as e:
                    show_error(self, "Could not delete file", str(e))
        self.ctx.log_activity("keys", f"Removed key {k.name}" + (" and deleted its files" if delete_files else ""), "warning")
        self.ctx.bus.keys_changed.emit()
