"""Settings → Plugins: installed plugins, discovery, install from ZIP, enable/disable, uninstall,
permissions, plugin settings, logs and version information."""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.errors import AppError
from app.plugins import API_VERSION
from app.plugins import manifest as mf
from app.ui.components.widgets import (
    EmptyState,
    IconLabel,
    button,
    confirm,
    error_text,
    label,
)

SENSITIVE = mf.SENSITIVE_PERMISSIONS
STATE_ROLE = {"running": "badge-success", "starting": "badge-accent", "stopping": "badge-accent",
              "stopped": "badge", "crashed": "badge-warning", "failed": "badge-danger"}
SECURITY_NOTE = ("Each plugin runs in its own process and can only reach Termora through the permissions you grant. "
                 "Plugins never receive passwords, private keys or API keys. This is <b>not</b> a full sandbox: a "
                 "plugin runs as your Windows/Linux user, so only install plugins you trust.")


class PluginsSettingsPanel(QWidget):
    def __init__(self, ctx, shell, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.shell = shell
        self.pm = shell.plugins
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 16, 28, 16)
        outer.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(IconLabel("grid", "cyan", 18))
        head.addWidget(label("Plugins", "h2"))
        head.addWidget(label(f"plugin API v{API_VERSION}", "badge"))
        head.addStretch(1)
        head.addWidget(button("Open plugins folder", "folder", "ghost",
                              on_click=lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(
                                  str(self.pm.lifecycle.root)))))
        head.addWidget(button("Install from ZIP…", "upload", "primary", on_click=self.install_zip))
        outer.addLayout(head)
        note = label(SECURITY_NOTE, "subtle", wrap=True)
        note.setTextFormat(Qt.RichText)
        outer.addWidget(note)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._installed_tab(), "Installed")
        self.tabs.addTab(self._discover_tab(), "Discover")
        outer.addWidget(self.tabs, 1)
        self.pm.plugins_changed.connect(self.reload)
        self.pm.state_changed.connect(lambda pid, st, msg: self._state_changed(pid))
        self.reload()

    # ===================================================================================== installed tab
    def _installed_tab(self) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 10, 0, 0)
        split = QSplitter(Qt.Horizontal)
        left = QFrame()
        left.setObjectName("GlassCard")
        left.setMinimumWidth(200)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(10, 10, 10, 10)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(lambda *_: self.show_details())
        lv.addWidget(self.list, 1)
        split.addWidget(left)
        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.NoFrame)
        self.detail = QWidget()
        self.detail.setObjectName("ScrollContent")
        self.dv = QVBoxLayout(self.detail)
        self.dv.setContentsMargins(6, 0, 4, 0)
        self.dv.setSpacing(12)
        self.detail_scroll.setWidget(self.detail)
        split.addWidget(self.detail_scroll)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 3)
        h.addWidget(split)
        self.empty = EmptyState("grid", "No plugins installed",
                                "Install the bundled Broadcast Command plugin from the Discover tab, or a plugin "
                                "ZIP file with “Install from ZIP…”.")
        h.addWidget(self.empty)
        return w

    def reload(self, select: str | None = None) -> None:
        cur = select or (self.list.currentItem().data(Qt.UserRole) if self.list.currentItem() else None)
        self.list.blockSignals(True)
        self.list.clear()
        for p in self.pm.plugins():
            state = self.pm.state(p.id)[0] if p.enabled else "disabled"
            it = QListWidgetItem(f"{p.name}\n{p.version} · {state}")
            it.setData(Qt.UserRole, p.id)
            self.list.addItem(it)
            if p.id == cur:
                self.list.setCurrentItem(it)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        has = self.list.count() > 0
        self.empty.setVisible(not has)
        self.list.parentWidget().setVisible(has)
        self.detail_scroll.setVisible(has)
        self.show_details()
        self._fill_discover()

    def _state_changed(self, plugin_id: str) -> None:
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(Qt.UserRole) == plugin_id:
                p = self.pm.get(plugin_id)
                if p:
                    it.setText(f"{p.name}\n{p.version} · {self.pm.state(p.id)[0] if p.enabled else 'disabled'}")
        if self.current_id() == plugin_id:
            self._update_state_row()

    def current_id(self) -> str | None:
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _clear_detail(self) -> None:
        while self.dv.count():
            item = self.dv.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                _clear_layout(item.layout())

    def show_details(self) -> None:
        self._clear_detail()
        pid = self.current_id()
        p = self.pm.get(pid) if pid else None
        if p is None:
            return
        m = p.manifest
        card = QFrame()
        card.setObjectName("GlassCard")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(18, 14, 18, 14)
        top = QHBoxLayout()
        col = QVBoxLayout()
        col.addWidget(label(f"{m.name}  <span style='font-weight:400'>{m.version}</span>", "h2"))
        col.addWidget(label(f"{m.id}" + (f" · by {m.author}" if m.author else ""), "muted"))
        top.addLayout(col, 1)
        self.state_badge = label("", "badge")
        top.addWidget(self.state_badge)
        cv.addLayout(top)
        if m.description:
            cv.addWidget(label(m.description, wrap=True))
        facts = [f"Plugin API {m.api_version}", f"Installed {p.installed_at.replace('T', ' ')}",
                 f"Updated {p.updated_at.replace('T', ' ')}", f"Source: {p.source}"]
        cv.addWidget(label(" · ".join(facts), "subtle", wrap=True))
        from app.plugins import sandbox as sb
        cv.addWidget(label("Isolation: " + sb.detect().summary, "subtle", wrap=True))
        if m.homepage:
            link = label(f"<a href='{m.homepage}'>{m.homepage}</a>", "subtle")
            link.setOpenExternalLinks(True)
            cv.addWidget(link)
        self.error_label = label("", "danger", wrap=True)
        cv.addWidget(self.error_label)
        actions = QHBoxLayout()
        self.btn_toggle = button("", "power", "primary", on_click=self._toggle)
        self.btn_restart = button("Restart", "refresh", None, on_click=lambda: self.pm.restart(pid))
        self.btn_uninstall = button("Uninstall", "trash", "danger", on_click=self._uninstall)
        for b in (self.btn_toggle, self.btn_restart, self.btn_uninstall):
            actions.addWidget(b)
        actions.addStretch(1)
        cv.addLayout(actions)
        self.dv.addWidget(card)
        self.dv.addWidget(self._permissions_box(p))
        page = m.contributes.get("settings_page")
        if page and page.get("fields") and self.pm.settings_page_allowed(pid):
            self.dv.addWidget(self._settings_box(p, page))
        self.dv.addWidget(self._contrib_box(p))
        self.dv.addWidget(self._logs_box(p))
        self.dv.addStretch(1)
        self._update_state_row()

    def _update_state_row(self) -> None:
        pid = self.current_id()
        p = self.pm.get(pid) if pid else None
        if p is None or not hasattr(self, "state_badge"):
            return
        try:
            state, _msg = self.pm.state(pid)
            shown = state if p.enabled else "disabled"
            self.state_badge.setText(shown.capitalize())
            self.state_badge.setProperty("role", STATE_ROLE.get(state, "badge") if p.enabled else "badge")
            self.state_badge.style().unpolish(self.state_badge)
            self.state_badge.style().polish(self.state_badge)
            err = (self.pm.registry.get(pid).last_error if self.pm.registry.get(pid) else "") or ""
            self.error_label.setText(err if state in ("failed", "crashed") or not p.enabled and err else "")
            self.btn_toggle.setText("Disable" if p.enabled else "Enable")
            self.btn_restart.setEnabled(p.enabled)
        except RuntimeError:          # widgets of a previous selection were deleted
            pass

    # -- permissions ----------------------------------------------------------------------------------------
    def _permissions_box(self, p) -> QGroupBox:
        box = QGroupBox("Permissions")
        v = QVBoxLayout(box)
        states = self.pm.permissions.states(p.id)
        self.perm_checks: dict[str, QCheckBox] = {}
        self.os_enforcement_note: QLabel | None = None
        if not states:
            v.addWidget(label("This plugin requests no permissions.", "subtle"))
            return box
        from app.plugins import sandbox as sb
        if not sb.detect().isolated:
            self.os_enforcement_note = label(
                "No OS sandbox on this computer: these permissions are only enforced for Termora's plugin API, "
                "not at the operating-system level.", "warning", wrap=True)
            v.addWidget(self.os_enforcement_note)
        pending = set(self.pm.permissions.pending(p.id))
        if pending:
            v.addWidget(label(f"Review the requested permissions ({len(pending)} not decided yet). Nothing is "
                              "granted until you save.", "warning", wrap=True))
        for perm in p.manifest.permissions:
            row = QWidget()
            rv = QVBoxLayout(row)
            rv.setContentsMargins(0, 0, 0, 0)
            rv.setSpacing(1)
            c = QCheckBox(perm)
            c.setChecked(states.get(perm, False))
            if perm in SENSITIVE:
                c.setToolTip("Sensitive permission")
            self.perm_checks[perm] = c
            rv.addWidget(c)
            text = mf.PERMISSIONS[perm]
            if m_reason := p.manifest.reason(perm):
                text += f"\nWhy: {m_reason}"
            if perm == "access_filesystem":
                from app.plugins import sandbox as sb
                text += "\nFolders: " + "; ".join(sb.describe_paths(p.manifest.filesystem_paths))
            desc = label(text, "subtle", wrap=True)
            desc.setIndent(24)
            rv.addWidget(desc)
            v.addWidget(row)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Save permissions", "check", "primary", on_click=lambda: self._save_permissions(p.id)))
        v.addLayout(row)
        return box

    def _save_permissions(self, plugin_id: str) -> None:
        decisions = {k: c.isChecked() for k, c in self.perm_checks.items()}
        risky = [k for k, g in decisions.items() if g and k in SENSITIVE]
        if risky and not confirm(self, "Grant sensitive permissions",
                                 "Grant <b>" + ", ".join(risky) + "</b>? The plugin can then "
                                 + "; ".join(mf.PERMISSIONS[r].lower() for r in risky) + ".", "Grant"):
            return
        try:
            self.pm.set_permissions(plugin_id, decisions)
        except AppError as e:
            self.ctx.bus.toast.emit(e.user_message, "error")
            return
        self.ctx.bus.toast.emit("Permissions saved", "success")

    # -- plugin settings page -------------------------------------------------------------------------------
    def _settings_box(self, p, page: dict) -> QGroupBox:
        box = QGroupBox(page.get("title") or "Settings")
        f = QFormLayout(box)
        f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        f.setRowWrapPolicy(QFormLayout.WrapLongRows)
        values = self.pm.settings(p.id)
        self.setting_widgets: dict[str, tuple[str, QWidget]] = {}
        for field in page["fields"]:
            key, kind = field["key"], field["type"]
            val = values.get(key, field["default"])
            if kind == "bool":
                w = QCheckBox(field["label"])
                w.setChecked(bool(val))
                f.addRow("", w)
            else:
                if kind == "number":
                    w = QDoubleSpinBox()
                    w.setRange(field.get("min", -1e9), field.get("max", 1e9))
                    w.setValue(float(val or 0))
                elif kind == "select":
                    w = QComboBox()
                    w.addItems(field["options"])
                    w.setCurrentText(str(val))
                else:
                    w = QLineEdit(str(val or ""))
                f.addRow(field["label"], w)
            if field.get("help"):
                f.addRow("", label(field["help"], "subtle", wrap=True))
            self.setting_widgets[key] = (kind, w)
        f.addRow("", button("Save settings", "save", None, on_click=lambda: self._save_settings(p.id)))
        return box

    def _save_settings(self, plugin_id: str) -> None:
        values = {}
        for key, (kind, w) in self.setting_widgets.items():
            values[key] = (w.isChecked() if kind == "bool" else w.value() if kind == "number"
                           else w.currentText() if kind == "select" else w.text())
        try:
            self.pm.save_settings(plugin_id, values)
        except AppError as e:
            self.ctx.bus.toast.emit(e.user_message, "error")
            return
        self.ctx.bus.toast.emit("Plugin settings saved", "success")

    # -- contributions / logs -------------------------------------------------------------------------------
    def _contrib_box(self, p) -> QGroupBox:
        box = QGroupBox("Adds to Termora")
        v = QVBoxLayout(box)
        c = self.pm.raw_contributions(p.id)
        lines = []
        for panel in c.get("sidebar_panels", []):
            lines.append(f"Sidebar panel: {panel['title']}")
        for item in c.get("menu_items", []):
            lines.append(f"Plugins menu: {item['title']}")
        for item in c.get("context_menus", []):
            lines.append(f"{item['context'].capitalize()} right-click menu: {item['title']}")
        if p.manifest.hooks:
            lines.append("Listens to: " + ", ".join(p.manifest.hooks))
        v.addWidget(label("\n".join(lines) or "Nothing visible (background plugin).", "muted", wrap=True))
        return box

    def _logs_box(self, p) -> QGroupBox:
        box = QGroupBox("Plugin log")
        v = QVBoxLayout(box)
        tree = QTreeWidget()
        tree.setHeaderLabels(["Time", "Level", "Message"])
        tree.setRootIsDecorated(False)
        tree.header().setSectionResizeMode(2, QHeaderView.Stretch)
        tree.setMinimumHeight(180)

        def fill() -> None:
            tree.clear()
            for e in self.pm.logger.entries(p.id, 300):
                it = QTreeWidgetItem([e["created_at"].replace("T", " "), e["level"], e["message"].splitlines()[0]
                                      if e["message"] else ""])
                it.setToolTip(2, e["message"][:4000])
                tree.addTopLevelItem(it)

        fill()
        v.addWidget(tree)
        row = QHBoxLayout()
        row.addWidget(button("Refresh", "refresh", "ghost", on_click=fill))
        row.addWidget(button("Clear log", "eraser", "ghost", on_click=lambda: (self.pm.logger.clear(p.id), fill())))
        row.addStretch(1)
        v.addLayout(row)
        return box

    # -- actions --------------------------------------------------------------------------------------------
    def _toggle(self) -> None:
        pid = self.current_id()
        p = self.pm.get(pid) if pid else None
        if p is None:
            return
        if not p.enabled and self.pm.permissions.pending(pid):
            self.ctx.bus.toast.emit("Review and save the plugin's permissions first (nothing is granted yet).",
                                    "warning")
        self.pm.set_enabled(pid, not p.enabled)

    def _uninstall(self) -> None:
        pid = self.current_id()
        p = self.pm.get(pid) if pid else None
        if p and confirm(self, "Uninstall plugin", f"Uninstall <b>{p.name}</b>? Its files, settings and log are "
                         "deleted.", "Uninstall", danger=True):
            self.pm.uninstall(pid)
            self.ctx.bus.toast.emit(f"{p.name} uninstalled", "success")

    def install_zip(self, path: str | None = None) -> None:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Install a Termora plugin", "", "Termora plugin (*.zip)")
            if not path:
                return
        from app.plugins import sandbox as sb
        if not sb.detect().isolated and not confirm(
                self, "Install a plugin without a sandbox",
                "This computer has no OS sandbox for plugins. The plugin will run as <b>your user account</b> and "
                "can read your files, the Termora database and saved server passwords, <b>whatever permissions "
                "you grant</b>. Only install plugins from people you trust.",
                "Install anyway", danger=True, detail=sb.detect().summary):
            self.ctx.bus.toast.emit("Plugin not installed", "info")
            return
        try:
            p = self.pm.install_zip(path)
        except AppError as e:
            self.ctx.bus.toast.emit(f"Not installed: {e.user_message}", "error")
            return
        except OSError as e:
            self.ctx.bus.toast.emit(f"Not installed: {error_text(e)}", "error")
            return
        self.ctx.bus.toast.emit(f"Installed {p.name} {p.version}. Review its permissions, then enable it.", "success")
        self.tabs.setCurrentIndex(0)
        self.reload(p.id)

    # ===================================================================================== discover tab
    def _discover_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body.setObjectName("ScrollContent")
        bv = QVBoxLayout(body)
        bv.setContentsMargins(0, 10, 4, 0)
        bv.addWidget(label("Plugins shipped with Termora. Other plugins are installed from a ZIP file "
                           "(“Install from ZIP…”). More plugins: sidebar → Plugin Store.", "subtle", wrap=True))
        self.discover_box = QVBoxLayout()
        bv.addLayout(self.discover_box)
        bv.addStretch(1)
        scroll.setWidget(body)
        v.addWidget(scroll)
        return w

    def _fill_discover(self) -> None:
        _clear_layout(self.discover_box)
        items = self.pm.discover()
        if not items:
            self.discover_box.addWidget(label("No bundled plugins found.", "muted"))
        for d in items:
            m = d["manifest"]
            card = QFrame()
            card.setObjectName("GlassCard")
            h = QHBoxLayout(card)
            h.setContentsMargins(16, 12, 16, 12)
            col = QVBoxLayout()
            col.addWidget(label(f"{m.name}  {m.version}", "h2"))
            col.addWidget(label(m.description, "muted", wrap=True))
            col.addWidget(label("Permissions: " + (", ".join(m.permissions) or "none"), "subtle", wrap=True))
            h.addLayout(col, 1)
            if d["installed"] and not d["update"]:
                h.addWidget(label("Installed", "badge-success"))
            else:
                h.addWidget(button("Update" if d["update"] else "Install", "download", "primary",
                                   on_click=lambda path=d["path"]: self._install_bundled(path)))
            self.discover_box.addWidget(card)

    def _install_bundled(self, path) -> None:
        try:
            p = self.pm.install_bundled(path)
        except AppError as e:
            self.ctx.bus.toast.emit(f"Not installed: {e.user_message}", "error")
            return
        self.ctx.bus.toast.emit(f"Installed {p.name}. Review its permissions, then enable it.", "success")
        self.tabs.setCurrentIndex(0)
        self.reload(p.id)


def _clear_layout(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        if item.widget():
            item.widget().deleteLater()
        elif item.layout():
            _clear_layout(item.layout())
