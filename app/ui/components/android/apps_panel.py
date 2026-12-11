"""APK manager: install on one or several devices, list apps, details, uninstall (with confirmation)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
                               QListWidget, QListWidgetItem, QProgressBar, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from app.android.models import AndroidDevice, PackageInfo
from app.ui.components.widgets import SearchEdit, button, confirm, error_text, label
from app.workers.tasks import run_task


class InstallDialog(QDialog):
    """Pick an APK and the target devices, then install sequentially with a per-device result."""

    def __init__(self, page, devices: list[AndroidDevice], preselect: str | None = None, apk: str = "",
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.page = page
        self.ctx = page.ctx
        self.setWindowTitle("Install APK")
        self.setMinimumWidth(560)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        v.addWidget(label("Install an APK", "h2"))
        row = QHBoxLayout()
        self.apk = label(apk or "No file selected", "mono")
        self.apk.setWordWrap(True)
        row.addWidget(self.apk, 1)
        row.addWidget(button("Choose APK…", "file", on_click=self.choose))
        v.addLayout(row)
        v.addWidget(label("Install on", "muted"))
        self.targets = QListWidget()
        for d in devices:
            if not d.ready:
                continue
            it = QListWidgetItem(f"{d.name}   ({d.connection_text} · {d.serial})")
            it.setData(Qt.UserRole, d.serial)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if (preselect is None or d.serial == preselect) else Qt.Unchecked)
            self.targets.addItem(it)
        self.targets.setMaximumHeight(150)
        v.addWidget(self.targets)
        self.replace = QCheckBox("Replace an installed version (keep its data)")
        self.replace.setChecked(True)
        self.downgrade = QCheckBox("Allow version downgrade (debuggable apps only)")
        v.addWidget(self.replace)
        v.addWidget(self.downgrade)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(7)
        self.bar.setTextVisible(False)
        self.bar.hide()
        v.addWidget(self.bar)
        self.results = label("", "muted", wrap=True)
        self.results.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        v.addWidget(self.results)
        v.addWidget(label("If the phone asks to confirm the installation, accept it on the device.", "subtle", wrap=True))
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.btn_close = button("Close", on_click=self.reject)
        self.btn_install = button("Install", "download", "primary", on_click=self.install)
        bottom.addWidget(self.btn_close)
        bottom.addWidget(self.btn_install)
        v.addLayout(bottom)
        self._path = apk
        self._handle = None

    def choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose an APK", "", "Android packages (*.apk)")
        if path:
            self._path = path
            self.apk.setText(path)

    def serials(self) -> list[str]:
        return [self.targets.item(i).data(Qt.UserRole) for i in range(self.targets.count())
                if self.targets.item(i).checkState() == Qt.Checked]

    def install(self) -> None:
        serials = self.serials()
        if not self._path:
            self.results.setText("Choose an APK file first.")
            return
        if not serials:
            self.results.setText("Select at least one connected device.")
            return
        apps, apk = self.ctx.android.apps, self._path
        replace, downgrade = self.replace.isChecked(), self.downgrade.isChecked()
        self.btn_install.setEnabled(False)
        self.bar.setRange(0, len(serials))
        self.bar.setValue(0)
        self.bar.show()
        self.results.setText(f"Installing {Path(apk).name}…")
        names = {d.serial: d.name for d in self.page.monitor.devices.values()}

        def work(progress=None, cancel_event=None):
            out = []
            for n, s in enumerate(serials):
                if cancel_event is not None and cancel_event.is_set():
                    out.append((s, False, "Cancelled"))
                    continue
                try:
                    out.append((s, True, apps.install(s, apk, replace=replace, downgrade=downgrade,
                                                      cancel_event=cancel_event)))
                except Exception as e:  # noqa: BLE001 - reported per device
                    out.append((s, False, error_text(e)))
                if progress:
                    progress(n + 1)
            return out

        def done(results) -> None:
            self.btn_install.setEnabled(True)
            self.bar.setValue(len(serials))
            lines = [f"{'✓' if ok else '✗'} {names.get(s, s)}: {msg}" for s, ok, msg in results]
            self.results.setText("<br>".join(lines))
            good = sum(1 for _s, ok, _m in results if ok)
            for s, ok, msg in results:                 # installation log (Apps → Install history)
                try:
                    self.ctx.android_repo.log_install(s, names.get(s, s), "install", "success" if ok else "failed",
                                                      msg, apk_path=apk)
                except Exception:  # noqa: BLE001 - history is informational
                    pass
            self.ctx.log_activity("android", f"Installed {Path(apk).name} on {good}/{len(results)} device(s)",
                                  "info" if good == len(results) else "warning")
            self.ctx.notifications.notify("apk_installed", f"{Path(apk).name}: installed on {good} of {len(results)} "
                                          "device(s)", "success" if good == len(results) else "warning")
            self.page.apps_changed()

        self._handle = run_task(work, on_done=done, on_progress=self.bar.setValue,
                                on_error=lambda e: (self.results.setText(error_text(e)),
                                                    self.btn_install.setEnabled(True)), context=self)

    def reject(self) -> None:
        if self._handle is not None and self._handle.active:
            self._handle.cancel_event.set()
        super().reject()


class AppsPanel(QWidget):
    def __init__(self, page, parent: QWidget | None = None):
        super().__init__(parent)
        self.page = page
        self.ctx = page.ctx
        self.dev: AndroidDevice | None = None
        self.packages: list[PackageInfo] = []
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)
        bar = QHBoxLayout()
        self.search = SearchEdit("Filter apps…")
        self.search.textChanged.connect(self._fill)
        bar.addWidget(self.search, 1)
        self.system = QCheckBox("Show system apps")
        self.system.toggled.connect(lambda _on: self.load())
        bar.addWidget(self.system)
        bar.addWidget(button("Refresh", "refresh", on_click=self.load))
        self.btn_install = button("Install APK…", "download", "primary", on_click=self.install)
        bar.addWidget(self.btn_install)
        self.btn_uninstall = button("Uninstall", "trash", "danger", on_click=self.uninstall)
        bar.addWidget(button("Install history", "history", "ghost", "Installation log for all devices",
                             self.show_install_history))
        bar.addWidget(self.btn_uninstall)
        v.addLayout(bar)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Package", "Version", "Type"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.itemSelectionChanged.connect(self._selected)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        v.addWidget(self.tree, 1)
        self.details = label("Select an app to see its details.", "subtle", wrap=True)
        self.details.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        v.addWidget(self.details)
        self.status = label("", "subtle")
        v.addWidget(self.status)
        self.btn_uninstall.setEnabled(False)
        self._loaded_for = ""

    def set_device(self, dev: AndroidDevice | None) -> None:
        self.dev = dev
        ready = bool(dev and dev.ready)
        self.setEnabled(ready)
        if ready and dev.serial != self._loaded_for and self.isVisible():
            self.load()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self.dev and self.dev.ready and self.dev.serial != self._loaded_for:
            self.load()

    def load(self) -> None:
        if not (self.dev and self.dev.ready):
            return
        serial = self.dev.serial
        self.status.setText("Loading installed apps…")

        def done(pkgs) -> None:
            self._loaded_for = serial
            self.packages = pkgs
            self._fill()
            self.status.setText(f"{len(pkgs)} app(s)")

        run_task(self.ctx.android.apps.packages, serial, self.system.isChecked(), on_done=done,
                 on_error=lambda e: self.status.setText(error_text(e)), context=self)

    def _fill(self) -> None:
        q = self.search.text().strip().lower()
        self.tree.clear()
        for p in self.packages:
            if q and q not in p.name.lower():
                continue
            it = QTreeWidgetItem([p.name, p.version_name, "System" if p.system else "User"])
            it.setData(0, Qt.UserRole, p)
            self.tree.addTopLevelItem(it)

    def current(self) -> PackageInfo | None:
        items = self.tree.selectedItems()
        return items[0].data(0, Qt.UserRole) if items else None

    def _selected(self) -> None:
        p = self.current()
        self.btn_uninstall.setEnabled(bool(p) and not (p and p.system))
        if not p or not self.dev:
            return
        self.details.setText(f"Loading details for {p.name}…")

        def done(info: PackageInfo) -> None:
            parts = [f"<b>{info.name}</b>"]
            for k, val in (("Version", info.version_name), ("Version code", info.version_code),
                           ("Installed", info.first_install), ("Updated", info.last_update), *info.extra.items(),
                           ("APK", info.apk_path)):
                if val:
                    parts.append(f"{k}: {val}")
            self.details.setText(" · ".join(parts))
            for i in range(self.tree.topLevelItemCount()):
                it = self.tree.topLevelItem(i)
                if it.data(0, Qt.UserRole) is info:
                    it.setText(1, info.version_name)

        run_task(self.ctx.android.apps.details, self.dev.serial, p, on_done=done,
                 on_error=lambda e: self.details.setText(error_text(e)), context=self)

    def install(self) -> None:
        devs = [d for d in self.page.monitor.devices.values() if d.ready]
        InstallDialog(self.page, devs, self.dev.serial if self.dev else None, parent=self).exec()

    def show_install_history(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Installation history")
        dlg.resize(860, 460)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(18, 16, 18, 14)
        v.addWidget(label("Installation history", "h2"))
        t = QTreeWidget()
        t.setHeaderLabels(["When", "Device", "Action", "App", "Result"])
        t.setRootIsDecorated(False)
        records = self.ctx.android_repo.installs()
        for r in records:
            what = r.package or Path(r.apk_path).name
            it = QTreeWidgetItem([r.created_at.replace("T", " "), r.device_name or r.serial,
                                  "Install" if r.action == "install" else "Uninstall", what,
                                  r.status + (f" — {r.message}" if r.message else "")])
            it.setToolTip(3, r.apk_path or r.package)
            it.setToolTip(4, r.message)
            t.addTopLevelItem(it)
        t.header().setSectionResizeMode(4, QHeaderView.Stretch)
        v.addWidget(t, 1)
        if not records:
            v.addWidget(label("No installations yet.", "subtle"))
        row = QHBoxLayout()

        def clear() -> None:
            if confirm(dlg, "Clear history", "Remove the installation history?", "Clear", danger=True):
                self.ctx.android_repo.clear_installs()
                t.clear()

        row.addWidget(button("Clear history", "trash", "ghost", on_click=clear))
        row.addStretch(1)
        row.addWidget(button("Close", on_click=dlg.accept))
        v.addLayout(row)
        dlg.exec()

    def uninstall(self) -> None:
        p = self.current()
        if not p or not self.dev:
            return
        if not confirm(self, "Uninstall app", f"Uninstall <b>{p.name}</b> from {self.dev.name}? Its data on the "
                       "device is deleted.", "Uninstall", danger=True):
            return
        serial, name = self.dev.serial, self.dev.name

        def done(msg: str) -> None:
            self.page.toast(f"{msg} from {name}", "success")
            self.ctx.log_activity("android", f"Uninstalled {p.name} from {name}", "warning")
            self.ctx.android_repo.log_install(serial, name, "uninstall", "success", msg, package=p.name)
            self.load()

        def failed(e: BaseException) -> None:
            self.page.toast(error_text(e), "error")
            self.ctx.android_repo.log_install(serial, name, "uninstall", "failed", error_text(e), package=p.name)

        run_task(self.ctx.android.apps.uninstall, serial, p.name, on_done=done, on_error=failed, context=self)
