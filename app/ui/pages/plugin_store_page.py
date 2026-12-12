"""Plugin Store page: Discover, Installed, Updates, Developer Center and Settings for the GitHub plugin registry."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QWidget,
)

from app.core.errors import AppError
from app.ui.components.plugin_store.developer import DeveloperView
from app.ui.components.plugin_store.dialogs import (
    InstallDialog,
    PermissionsDialog,
    PluginLogsDialog,
)
from app.ui.components.plugin_store.discover import DetailsView, DiscoverView
from app.ui.components.plugin_store.manage import InstalledView, UpdatesView
from app.ui.components.plugin_store.store_settings import StoreSettingsView
from app.ui.components.widgets import (
    IconLabel,
    PageHeader,
    button,
    confirm,
    error_text,
    label,
    show_error,
)
from app.ui.pages.base import Page
from app.workers.tasks import run_task

TABS = [("discover", "Discover"), ("installed", "Installed"), ("updates", "Updates"), ("developer", "Developer"),
        ("settings", "Settings")]


class PluginStorePage(Page):
    key = "store"
    title = "Plugin Store"

    def __init__(self, shell):
        super().__init__(shell)
        self.store = shell.store
        self.pm = shell.plugins
        self._task = None
        self._loaded = False
        self._closed = False
        self.refresh_btn = button("Refresh", "refresh", on_click=lambda: self.refresh_catalog(force=True))
        self.status_chip = label("", "badge")
        self.status_chip.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        header = PageHeader("Plugin Store", "Plugins from the Termora Plugin Registry on GitHub",
                            [self.status_chip, self.refresh_btn])
        self.root.addWidget(header)
        self.banner = QFrame()
        self.banner.setObjectName("StoreBanner")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(14, 10, 14, 10)
        self.banner_icon = IconLabel("info", "accent", 18)
        bl.addWidget(self.banner_icon)
        self.banner_text = label("", wrap=True)
        bl.addWidget(self.banner_text, 1)
        self.banner.hide()
        self.root.addWidget(self.banner)

        seg = QFrame()
        seg.setObjectName("Segment")
        sg = QHBoxLayout(seg)
        sg.setContentsMargins(3, 3, 3, 3)
        sg.setSpacing(2)
        self.tab_group = QButtonGroup(self)
        self.tab_buttons: dict[str, QPushButton] = {}
        for key, text in TABS:
            b = QPushButton(text)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.show_tab(k))
            self.tab_group.addButton(b)
            self.tab_buttons[key] = b
            sg.addWidget(b)
        row = QHBoxLayout()
        row.addWidget(seg)
        row.addStretch(1)
        self.root.addLayout(row)

        self.stack = QStackedWidget()
        self.root.addWidget(self.stack, 1)
        self.discover_stack = QStackedWidget()
        self.discover = DiscoverView(self.store)
        self.details = DetailsView(self.store)
        self.discover_stack.addWidget(self.discover)
        self.discover_stack.addWidget(self.details)
        self.installed = InstalledView(self.store)
        self.updates = UpdatesView(self.store)
        self.developer = DeveloperView(self.store)
        self.settings_view = StoreSettingsView(self.store)
        self.views: dict[str, QWidget] = {"discover": self.discover_stack, "installed": self.installed,
                                          "updates": self.updates, "developer": self.developer,
                                          "settings": self.settings_view}
        for key, _ in TABS:
            self.stack.addWidget(self.views[key])

        self.discover.open_details.connect(self.open_details)
        self.discover.install.connect(self.install_item)
        self.discover.retry.connect(lambda: self.refresh_catalog(force=True))
        self.details.back.connect(lambda: self.discover_stack.setCurrentWidget(self.discover))
        self.details.install.connect(self.install_item)
        self.details.manage.connect(lambda _pid: self.show_tab("installed"))
        self.installed.update.connect(self.install_item)
        self.installed.reinstall.connect(self.reinstall)
        self.installed.rollback.connect(self.rollback)
        self.installed.uninstall.connect(self.uninstall)
        self.installed.permissions.connect(self.edit_permissions)
        self.installed.logs.connect(lambda pid: PluginLogsDialog(self.store, pid, self).exec())
        self.installed.details.connect(self._details_by_id)
        self.updates.update.connect(self.install_item)
        self.updates.rollback.connect(self.rollback)
        self.settings_view.registry_changed.connect(lambda: self.refresh_catalog(force=True))

        self._redraw = QTimer(self, singleShot=True, interval=250, timeout=self._refresh_local_views)
        self.pm.plugins_changed.connect(self._redraw.start)
        self.pm.state_changed.connect(lambda *_: self._redraw.start())
        self.show_tab("discover")

    # -- navigation ---------------------------------------------------------------------------------------
    def show_tab(self, key: str) -> None:
        self.tab_buttons[key].setChecked(True)
        self.stack.setCurrentWidget(self.views[key])
        if key == "installed":
            self.installed.refresh()
        elif key == "updates":
            self._update_count(self.updates.refresh())
        elif key == "settings":
            self.settings_view.refresh()
        elif key == "discover":
            self.discover_stack.setCurrentWidget(self.discover)

    def on_show(self) -> None:
        if not self._loaded:
            self._loaded = True
            cached = None
            try:
                cached = self.store.load_cached()
            except Exception:  # noqa: BLE001 - a damaged cache just means "refresh"
                cached = None
            if cached is not None:
                self._show_result(cached, from_cache=True)
            if cached is None or self.store.needs_refresh():
                self.refresh_catalog()
        else:
            self._refresh_local_views()

    def open_details(self, item) -> None:
        self.details.show_item(item)
        self.show_tab("discover")
        self.discover_stack.setCurrentWidget(self.details)

    def _details_by_id(self, pid: str) -> None:
        item = next((i for i in self.store.items() if i.entry.id == pid), None)
        if item:
            self.open_details(item)

    # -- catalog ------------------------------------------------------------------------------------------
    def refresh_catalog(self, force: bool = False) -> None:
        if self._task is not None and self._task.active:
            return
        if not self.discover.items:
            self.discover.show_loading()
        self.refresh_btn.setEnabled(False)
        self.status_chip.setText("Refreshing…")
        store = self.store
        self._task = run_task(lambda cancel_event: store.refresh(force, cancel_event), on_done=self._refreshed,
                              on_error=self._refresh_failed, context=self)

    def _refreshed(self, result) -> None:
        self.refresh_btn.setEnabled(True)
        self._show_result(result)
        blocked = [pid for pid in self.store.blocked_running() if self.pm.state(pid)[0] in ("running", "starting")]
        for pid in blocked:
            self.pm.stop_plugin(pid)
            p = self.pm.get(pid)
            self.toast(f"{p.name if p else pid} was stopped: the registry blocked it.", "error")

    def _refresh_failed(self, e: BaseException) -> None:
        self.refresh_btn.setEnabled(True)
        self.status_chip.setText("Offline")
        self.status_chip.setProperty("role", "badge-warning")
        self.status_chip.style().polish(self.status_chip)
        if not self.discover.items:
            if getattr(e, "kind", "") == "not_found":
                self.discover.show_error("Plugin registry not found",
                                         f"{self.store.registry.slug} has no catalog at "
                                         f"{self.store.registry.path} (the repository may not exist yet). Check "
                                         "the registry URL in the Settings tab. Installed plugins keep working.")
            else:
                self.discover.show_error("Plugin registry not reachable", error_text(e) +
                                         " Installed plugins keep working.")
        else:
            self._banner("warning", f"Could not refresh: {error_text(e)} Showing the cached catalog.")

    def _show_result(self, result, from_cache: bool = False) -> None:
        src = result.source
        when = (src.last_success_at or "").replace("T", " ")[:16]
        if result.offline and not from_cache:
            self._banner("warning", f"Offline: showing the catalog cached {when or 'earlier'}. {result.error}")
            chip, role = "Offline (cached)", "badge-warning"
        elif from_cache:
            self.banner.hide()
            chip, role = f"Cached {when}", "badge"
        else:
            self.banner.hide()
            chip, role = "Online", "badge-success"
        if result.warnings and not from_cache:
            n = len(result.warnings)
            self._banner("warning", f"{n} catalog entr{'y was' if n == 1 else 'ies were'} skipped as invalid: "
                         + "; ".join(result.warnings[:3]))
        self.status_chip.setText(chip)
        self.status_chip.setProperty("role", role)
        self.status_chip.style().polish(self.status_chip)
        items = self.store.items(result.catalog)
        if not self.banner.isVisible() and any(i.policy_block and not i.installed for i in items):
            self._banner("info", "Community plugins cannot be installed on this computer: there is no OS sandbox "
                                 "for plugins here. Official plugins are available. You can change this under "
                                 "Settings → Community plugins.")
        self.discover.set_items(items)
        self._refresh_local_views()

    def _banner(self, level: str, text: str) -> None:
        self.banner.setProperty("level", level)
        self.banner.style().polish(self.banner)
        self.banner_icon.set_icon("alert" if level != "info" else "info", level if level != "info" else "accent")
        self.banner_text.setText(text)
        self.banner.show()

    def _refresh_local_views(self) -> None:
        if self._closed:                  # late plugin signals during shutdown: the database may be closed
            return
        if self.store.catalog is not None:
            self.discover.set_items(self.store.items())
        self._update_count(self.updates.refresh())
        if self.stack.currentWidget() is self.installed:
            self.installed.refresh()

    def _update_count(self, n: int) -> None:
        self.tab_buttons["updates"].setText(f"Updates ({n})" if n else "Updates")

    # -- actions ------------------------------------------------------------------------------------------
    def install_item(self, item) -> None:
        action = "update" if item.update_available else ("reinstall" if item.installed else "install")
        InstallDialog(self.store, item.entry, action, self).exec()
        self._refresh_local_views()
        if self.discover_stack.currentWidget() is self.details:
            fresh = next((i for i in self.store.items() if i.entry.id == item.entry.id), None)
            if fresh:
                self.details.show_item(fresh)

    def reinstall(self, pid: str, action: str) -> None:
        if action == "repair" and self.store.integrity_ok(pid) and not confirm(
                self, "Files are intact", "The installed files match the verified package. Download and reinstall "
                "it anyway?", "Reinstall"):
            return
        try:
            entry = self.store.entry_for_installed(pid)
        except AppError as e:
            show_error(self, "Cannot reinstall", e)
            return
        InstallDialog(self.store, entry, action, self).exec()
        self._refresh_local_views()

    def rollback(self, pid: str) -> None:
        p = self.pm.get(pid)
        prev = self.store.can_rollback(pid)
        if not p or not prev or not confirm(self, "Roll back", f"Replace {p.name} {p.version} with the previous "
                                            f"version {prev}? Permissions the older version does not request are "
                                            "removed.", "Roll back"):
            return
        try:
            ip = self.store.rollback(pid)
        except Exception as e:  # noqa: BLE001
            show_error(self, "Rollback failed", e)
            return
        self.toast(f"{ip.name} rolled back to {ip.version}", "success")
        self._refresh_local_views()

    def uninstall(self, pid: str) -> None:
        p = self.pm.get(pid)
        if p and confirm(self, "Uninstall plugin", f"Uninstall <b>{p.name}</b>? Its files, settings, kept previous "
                         "version and log are deleted.", "Uninstall", danger=True):
            try:
                self.store.uninstall(pid)
            except Exception as e:  # noqa: BLE001
                show_error(self, "Uninstall failed", e)
                return
            self.toast(f"{p.name} uninstalled", "success")
            self._refresh_local_views()

    def edit_permissions(self, pid: str) -> None:
        PermissionsDialog(self.pm, pid, self.store.sandbox_active(), self).exec()
        self._refresh_local_views()

    def on_theme_changed(self) -> None:
        self._refresh_local_views()

    def shutdown(self) -> None:
        self._closed = True
        self._redraw.stop()
        if self._task is not None and self._task.active:
            self._task.cancel()
