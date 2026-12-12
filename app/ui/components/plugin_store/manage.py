"""Installed plugins and Updates."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from app.services.plugin_store import catalog_schema as cs
from app.ui.components.plugin_store.common import IconTile, clear_layout
from app.ui.components.widgets import EmptyState, button, label

STATE_ROLE = {"running": "badge-success", "starting": "badge-accent", "stopping": "badge-accent",
              "stopped": "badge", "crashed": "badge-warning", "failed": "badge-danger", "disabled": "badge"}


def _scroll(body: QWidget) -> QScrollArea:
    s = QScrollArea()
    s.setWidgetResizable(True)
    s.setFrameShape(QFrame.NoFrame)
    body.setObjectName("ScrollContent")
    s.setWidget(body)
    return s


class InstalledView(QWidget):
    """Every installed plugin (store, bundled or ZIP) with lifecycle actions."""
    update = Signal(object)          # StoreItem
    reinstall = Signal(str, str)     # plugin id, "reinstall" | "repair"
    rollback = Signal(str)
    uninstall = Signal(str)
    permissions = Signal(str)
    logs = Signal(str)
    details = Signal(str)

    def __init__(self, store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        self.lay = QVBoxLayout(body)
        self.lay.setContentsMargins(0, 0, 6, 0)
        self.lay.setSpacing(10)
        v.addWidget(_scroll(body))

    def refresh(self) -> None:
        clear_layout(self.lay)
        pm = self.store.plugins
        plugins = pm.plugins()
        if not plugins:
            self.lay.addWidget(EmptyState("package", "No plugins installed",
                                          "Install plugins from Discover. Plugins installed from a ZIP file or "
                                          "shipped with Termora appear here too."))
            self.lay.addStretch(1)
            return
        items = {i.entry.id: i for i in self.store.items()}
        provenance = self.store.repo.store_installs()
        for p in plugins:
            self.lay.addWidget(self._row(p, items.get(p.id), provenance.get(p.id)))
        self.lay.addStretch(1)

    def _row(self, p, item, prov) -> QFrame:
        pm = self.store.plugins
        card = QFrame()
        card.setObjectName("GlassCard")
        h = QHBoxLayout(card)
        h.setContentsMargins(16, 12, 16, 12)
        h.setSpacing(14)
        h.addWidget(IconTile(p.name, 42), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(3)
        top = QHBoxLayout()
        top.addWidget(label(f"{p.name}  {p.version}", "h2"))
        state = pm.state(p.id)[0] if p.enabled else "disabled"
        top.addWidget(label(state.capitalize(), STATE_ROLE.get(state, "badge")))
        if prov:
            top.addWidget(label("Official" if prov.channel == "official" else "Community",
                                "badge-accent" if prov.channel == "official" else "badge"))
            if prov.verification != "reviewed":
                top.addWidget(label("Unreviewed", "badge-warning"))
        else:
            top.addWidget(label({"bundled": "Shipped with Termora", "zip": "Installed from ZIP"}.get(p.source, p.source),
                                "badge"))
        if item and item.update_available and not item.replace_block:
            top.addWidget(label(f"Update {item.entry.version}", "badge-accent"))
        top.addStretch(1)
        col.addLayout(top)
        col.addWidget(label(p.description or p.id, "muted", wrap=True))
        reason = pm.blocked_reason(p.id)
        err = reason or (p.last_error if state in ("failed", "crashed", "disabled") else "")
        if err:
            col.addWidget(label(err, "danger", wrap=True))
        crashes = pm.monitor.crash_count(p.id)
        if crashes:
            col.addWidget(label(f"{crashes} crash(es) in the last 24 hours", "warning"))
        acts = QHBoxLayout()
        acts.setSpacing(6)
        toggle = button("Disable" if p.enabled else "Enable", "power", None if p.enabled else "primary",
                        on_click=lambda: self._toggle(p.id))
        if not p.enabled and reason:
            toggle.setEnabled(False)
            toggle.setToolTip(reason)
        acts.addWidget(toggle)
        if item and item.update_available and not item.replace_block:
            acts.addWidget(button("Update", "download", "primary", on_click=lambda: self.update.emit(item)))
        prev = self.store.can_rollback(p.id)
        if prev:
            acts.addWidget(button(f"Rollback to {prev}", "history", on_click=lambda: self.rollback.emit(p.id)))
        if prov:
            acts.addWidget(button("Repair", "wand", on_click=lambda: self.reinstall.emit(p.id, "repair")))
            acts.addWidget(button("Reinstall", "refresh", on_click=lambda: self.reinstall.emit(p.id, "reinstall")))
        acts.addWidget(button("Permissions", "shield", on_click=lambda: self.permissions.emit(p.id)))
        acts.addWidget(button("Logs", "logs", "ghost", on_click=lambda: self.logs.emit(p.id)))
        if item:
            acts.addWidget(button("Details", "info", "ghost", on_click=lambda: self.details.emit(p.id)))
        acts.addStretch(1)
        acts.addWidget(button("Uninstall", "trash", "danger", on_click=lambda: self.uninstall.emit(p.id)))
        col.addLayout(acts)
        h.addLayout(col, 1)
        return card

    def _toggle(self, pid: str) -> None:
        pm = self.store.plugins
        p = pm.get(pid)
        if p is None:
            return
        if not p.enabled and pm.permissions.pending(pid):
            self.store.ctx.bus.toast.emit("Some permissions are not decided yet; the plugin starts without them. "
                                          "Use Permissions to review them.", "warning")
        pm.set_enabled(pid, not p.enabled)


class UpdatesView(QWidget):
    update = Signal(object)
    rollback = Signal(str)

    def __init__(self, store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        self.lay = QVBoxLayout(body)
        self.lay.setContentsMargins(0, 0, 6, 0)
        self.lay.setSpacing(10)
        v.addWidget(_scroll(body))

    def refresh(self) -> int:
        clear_layout(self.lay)
        updates = self.store.updates()
        if not updates:
            self.lay.addWidget(EmptyState("check", "Everything is up to date",
                                          "Updates appear here after a catalog refresh."))
        for it in updates:
            self.lay.addWidget(self._row(it))
        rollbacks = [(p, v) for p in self.store.plugins.plugins() if (v := self.store.can_rollback(p.id))]
        if rollbacks:
            self.lay.addWidget(label("Previous versions kept for rollback", "h3"))
            for p, ver in rollbacks:
                row = QFrame()
                row.setObjectName("CardFlat")
                h = QHBoxLayout(row)
                h.setContentsMargins(14, 8, 14, 8)
                h.addWidget(label(f"{p.name}: installed {p.version}, previous {ver}"), 1)
                h.addWidget(button(f"Rollback to {ver}", "history", on_click=lambda pid=p.id: self.rollback.emit(pid)))
                self.lay.addWidget(row)
        self.lay.addStretch(1)
        return len(updates)

    def _row(self, it) -> QFrame:
        e, p = it.entry, it.installed
        card = QFrame()
        card.setObjectName("GlassCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(16, 12, 16, 12)
        v.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(IconTile(e.name, 36))
        top.addWidget(label(e.name, "h2"))
        top.addWidget(label(f"{p.version}  →  {e.version}", "badge-accent"))
        kind = _bump(p.version, e.version)
        if kind:
            top.addWidget(label(kind, "badge"))
        top.addStretch(1)
        btn = button("Update", "download", "primary", on_click=lambda: self.update.emit(it))
        if not it.installable:
            btn.setEnabled(False)
            btn.setToolTip(it.policy_block or "; ".join(it.compat_problems) or "Not available")
        top.addWidget(btn)
        v.addLayout(top)
        added = sorted(set(e.permissions) - set(p.manifest.permissions))
        removed = sorted(set(p.manifest.permissions) - set(e.permissions))
        if added:
            v.addWidget(label("New permissions (you will be asked to approve them): " + ", ".join(added), "warning",
                              wrap=True))
        if removed:
            v.addWidget(label("No longer requested: " + ", ".join(removed), "subtle", wrap=True))
        if not added and not removed:
            v.addWidget(label("No permission changes.", "subtle"))
        if e.changelog:
            notes = label(e.changelog[:600] + ("…" if len(e.changelog) > 600 else ""), "muted", wrap=True)
            v.addWidget(notes)
        return card


def _bump(old: str, new: str) -> str:
    a, b = cs.parse_version(old), cs.parse_version(new)
    if not a or not b:
        return ""
    if b[0] != a[0]:
        return "Major update"
    if b[1] != a[1]:
        return "Feature update"
    return "Fix update"
