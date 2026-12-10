"""Media Studio: screenshots and screen recordings of Android devices, with a per-device gallery."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QSize, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from app.android.media import MAX_SECONDS, capture_screenshot, default_media_dir
from app.ui.components import icons
from app.ui.components.widgets import (EmptyState, PageHeader, button, confirm, error_text, fmt_bytes, fmt_duration,
                                       label, set_icon)
from app.ui.pages.base import Page
from app.ui.themes import theme
from app.workers.tasks import run_task

THUMB = 180


def _load_thumb(path: str) -> QImage:
    img = QImage(path)
    if img.isNull():
        return img
    return img.scaled(THUMB * 2, THUMB * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class MediaPage(Page):
    key = "media"
    title = "Media Studio"

    def __init__(self, shell):
        super().__init__(shell)
        self.root.addWidget(PageHeader("Media Studio", "Screenshots and screen recordings of your Android devices."))
        bar = QFrame()
        bar.setObjectName("GlassCard")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 10, 14, 10)
        bl.setSpacing(10)
        bl.addWidget(label("Device", "muted"))
        self.device = QComboBox()
        self.device.setMinimumWidth(220)
        self.device.currentIndexChanged.connect(lambda _i: self._update_controls())
        bl.addWidget(self.device)
        self.btn_shot = button("Screenshot", "camera", "primary", "Capture the device screen now", self.screenshot)
        self.btn_rec = button("Record", "play", None, f"Record the screen (Android limit: {MAX_SECONDS // 60} min)",
                              self.toggle_record)
        bl.addWidget(self.btn_shot)
        bl.addWidget(self.btn_rec)
        self.rec_status = label("", "badge-danger")
        self.rec_status.hide()
        bl.addWidget(self.rec_status)
        bl.addStretch(1)
        bl.addWidget(label("Save to", "muted"))
        self.dest = QLineEdit(str(default_media_dir(self.ctx.settings)))
        self.dest.setMinimumWidth(260)
        self.dest.editingFinished.connect(self._dest_changed)
        bl.addWidget(self.dest)
        bl.addWidget(button("Browse…", on_click=self._browse))
        bl.addWidget(button("Open folder", "folder", "ghost", on_click=lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(self.dest.text()))))
        self.root.addWidget(bar)

        filt = QHBoxLayout()
        filt.addWidget(label("Gallery", "h2"))
        filt.addStretch(1)
        filt.addWidget(label("Show", "muted"))
        self.filter_device = QComboBox()
        self.filter_device.currentIndexChanged.connect(lambda _i: self.reload())
        filt.addWidget(self.filter_device)
        self.root.addLayout(filt)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.gallery = QListWidget()
        self.gallery.setViewMode(QListWidget.IconMode)
        self.gallery.setIconSize(QSize(THUMB, THUMB))
        self.gallery.setGridSize(QSize(THUMB + 30, THUMB + 54))
        self.gallery.setResizeMode(QListWidget.Adjust)
        self.gallery.setMovement(QListWidget.Static)
        self.gallery.setWordWrap(True)
        self.gallery.itemDoubleClicked.connect(lambda it: self._open(it.data(Qt.UserRole)))
        self.gallery.setContextMenuPolicy(Qt.CustomContextMenu)
        self.gallery.customContextMenuRequested.connect(
            lambda pos: self._menu(self.gallery.itemAt(pos), self.gallery.viewport().mapToGlobal(pos)))
        self.recordings = QTreeWidget()
        self.recordings.setHeaderLabels(["Recording", "Device", "Size", "Saved"])
        self.recordings.setRootIsDecorated(False)
        self.recordings.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.recordings.itemDoubleClicked.connect(lambda it, _c: self._open(it.data(0, Qt.UserRole)))
        self.recordings.setContextMenuPolicy(Qt.CustomContextMenu)
        self.recordings.customContextMenuRequested.connect(
            lambda pos: self._menu(self.recordings.itemAt(pos), self.recordings.viewport().mapToGlobal(pos)))
        self.tabs.addTab(self.gallery, "Screenshots")
        self.tabs.addTab(self.recordings, "Recordings")
        self.root.addWidget(self.tabs, 1)
        self.empty = label("No media yet. Capture a screenshot or record the screen of a connected device.", "subtle")
        self.root.addWidget(self.empty)
        self.timer = QTimer(self, interval=1000, timeout=self._tick)
        self._thumbs: dict[str, QIcon] = {}

    # -- devices --------------------------------------------------------------------------------------------
    def _devpage(self):
        return self.shell.pages.get("devices")

    def on_show(self) -> None:
        self._fill_devices()
        self.reload()
        self._update_controls()
        self.timer.start()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.timer.stop()

    def _fill_devices(self) -> None:
        page = self._devpage()
        cur = self.device.currentData()
        self.device.blockSignals(True)
        self.device.clear()
        for d in (page.devices if page else []):
            if d.ready:
                self.device.addItem(f"{d.name} ({d.connection_text})", d.serial)
        if self.device.count() == 0:
            self.device.addItem("No connected device", None)
        idx = self.device.findData(cur)
        self.device.setCurrentIndex(max(0, idx))
        self.device.blockSignals(False)
        fcur = self.filter_device.currentData()
        self.filter_device.blockSignals(True)
        self.filter_device.clear()
        self.filter_device.addItem("All devices", None)
        seen = {}
        for m in self.ctx.android_repo.media(limit=1000):
            seen.setdefault(m.serial, m.device_name or m.serial)
        for serial, name in seen.items():
            self.filter_device.addItem(name, serial)
        self.filter_device.setCurrentIndex(max(0, self.filter_device.findData(fcur)))
        self.filter_device.blockSignals(False)

    def _serial(self) -> str | None:
        return self.device.currentData()

    def _dev(self):
        page = self._devpage()
        return page.device(self._serial()) if page else None

    def _update_controls(self) -> None:
        dev = self._dev()
        page = self._devpage()
        ok = bool(dev and dev.ready)
        self.btn_shot.setEnabled(ok)
        recording = bool(ok and page.recorder.is_recording(dev.serial))
        self.btn_rec.setEnabled(ok)
        self.btn_rec.setText("Stop recording" if recording else "Record")
        set_icon(self.btn_rec, "stop" if recording else "play", "danger" if recording else "muted")
        self._tick()

    def recordings_changed(self) -> None:
        if self.isVisible():
            self._fill_devices()
            self.reload()
            self._update_controls()

    def _tick(self) -> None:
        page = self._devpage()
        active = page.recorder.active() if page else []
        if active:
            self.rec_status.setText("  ●  " + " · ".join(
                f"{r.device_name} {fmt_duration(r.elapsed)}" + (" (stopping…)" if r.stopping else "") for r in active))
            self.rec_status.show()
        else:
            self.rec_status.hide()

    # -- destination ----------------------------------------------------------------------------------------
    def _dest_changed(self) -> None:
        text = self.dest.text().strip()
        if text and not Path(text).is_dir():
            self.toast(f"{text} is not a folder.", "error")
            self.dest.setText(str(default_media_dir(self.ctx.settings)))
            return
        self.ctx.settings.set("adb_media_dir", text)

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Save screenshots and recordings to", self.dest.text())
        if path:
            self.dest.setText(path)
            self._dest_changed()

    # -- capture --------------------------------------------------------------------------------------------
    def screenshot(self) -> None:
        dev = self._dev()
        if not (dev and dev.ready):
            return
        dest = Path(self.dest.text())
        self.btn_shot.setEnabled(False)

        def done(path: Path) -> None:
            self.btn_shot.setEnabled(True)
            self.ctx.android_repo.log_media(dev.serial, dev.name, "screenshot", str(path), path.stat().st_size)
            self.toast(f"Screenshot saved: {path.name}", "success")
            self._fill_devices()
            self.reload()

        def failed(e: BaseException) -> None:
            self.btn_shot.setEnabled(True)
            self.toast(error_text(e), "error")

        run_task(capture_screenshot, self.ctx.android.devices, dev.serial, dev.name, dest, on_done=done,
                 on_error=failed, context=self)

    def toggle_record(self) -> None:
        dev = self._dev()
        page = self._devpage()
        if not (dev and dev.ready and page):
            return
        if page.recorder.is_recording(dev.serial):
            page.recorder.stop(dev.serial)
        else:
            try:
                page.recorder.start(dev.serial, dev.name, Path(self.dest.text()),
                                    int(self.ctx.settings.get("adb_record_bitrate_mbps") or 8),
                                    int(self.ctx.settings.get("adb_record_seconds") or MAX_SECONDS))
            except Exception as e:  # noqa: BLE001
                self.toast(error_text(e), "error")
                return
            self.ctx.log_activity("android", f"Started screen recording on {dev.name}")
        QTimer.singleShot(200, self._update_controls)

    # -- gallery --------------------------------------------------------------------------------------------
    def reload(self) -> None:
        serial = self.filter_device.currentData()
        shots = self.ctx.android_repo.media(serial=serial, kind="screenshot")
        recs = self.ctx.android_repo.media(serial=serial, kind="recording")
        self.gallery.clear()
        placeholder = icons.icon("camera", theme.current().subtle, 48)
        for m in shots:
            exists = os.path.isfile(m.path)
            it = QListWidgetItem(self._thumbs.get(m.path, placeholder),
                                 f"{m.device_name}\n{m.created_at[5:16].replace('T', ' ')}" +
                                 ("" if exists else "\n(file missing)"))
            it.setData(Qt.UserRole, m)
            it.setToolTip(m.path)
            self.gallery.addItem(it)
            if exists and m.path not in self._thumbs:
                self._load_async(m.path, it)
        self.recordings.clear()
        for m in recs:
            exists = os.path.isfile(m.path)
            it = QTreeWidgetItem([Path(m.path).name + ("" if exists else "  (file missing)"), m.device_name,
                                  fmt_bytes(m.size) if m.size else "", m.created_at.replace("T", " ")])
            it.setData(0, Qt.UserRole, m)
            it.setToolTip(0, m.path)
            self.recordings.addTopLevelItem(it)
        self.tabs.setTabText(0, f"Screenshots ({len(shots)})")
        self.tabs.setTabText(1, f"Recordings ({len(recs)})")
        self.empty.setVisible(not shots and not recs)

    def _load_async(self, path: str, item: QListWidgetItem) -> None:
        def done(img: QImage) -> None:
            if img.isNull():
                return
            icon = QIcon(QPixmap.fromImage(img))       # QPixmap only on the GUI thread
            self._thumbs[path] = icon
            try:
                item.setIcon(icon)
            except RuntimeError:                      # the list was rebuilt meanwhile
                pass
        run_task(_load_thumb, path, on_done=done, context=self)

    def _open(self, m) -> None:
        if m and os.path.isfile(m.path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(m.path))
        elif m:
            self.toast("The file no longer exists.", "warning")

    def _menu(self, item, pos) -> None:
        if item is None:
            return
        m = item.data(Qt.UserRole) if isinstance(item, QListWidgetItem) else item.data(0, Qt.UserRole)
        menu = QMenu(self)
        muted = theme.current().muted
        menu.addAction(icons.icon("eye", muted, 16), "Open", lambda: self._open(m))
        menu.addAction(icons.icon("folder", muted, 16), "Show in folder", lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(Path(m.path).parent))))
        menu.addSeparator()
        menu.addAction(icons.icon("x", muted, 16), "Remove from history", lambda: self._remove(m, delete=False))
        menu.addAction(icons.icon("trash", theme.current().danger, 16), "Delete file…",
                       lambda: self._remove(m, delete=True))
        menu.exec(pos)

    def _remove(self, m, delete: bool) -> None:
        if delete:
            if not confirm(self, "Delete file", f"Delete <b>{Path(m.path).name}</b> from this PC?", "Delete",
                           danger=True):
                return
            try:
                if os.path.isfile(m.path):
                    os.remove(m.path)
            except OSError as e:
                self.toast(f"Could not delete: {e}", "error")
                return
        self.ctx.android_repo.delete_media(m.id)
        self._thumbs.pop(m.path, None)
        self.reload()

    def shutdown(self) -> None:
        self.timer.stop()


__all__ = ["MediaPage", "EmptyState"]
