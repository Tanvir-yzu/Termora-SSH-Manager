"""Device settings: name, group, tags, favourite and per-device overrides of the global settings."""
from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QGroupBox, QHBoxLayout, QLineEdit,
                               QSpinBox, QVBoxLayout, QWidget)

from app.android.models import WIFI, AndroidDevice
from app.core.errors import AppError
from app.ui.components.widgets import button, label

INHERIT = "inherit"


class _TriState(QComboBox):
    """Use global setting / On / Off."""

    def __init__(self, value: bool | None):
        super().__init__()
        self.addItem("Use global setting", INHERIT)
        self.addItem("On", True)
        self.addItem("Off", False)
        self.setCurrentIndex(0 if value is None else (1 if value else 2))

    def value(self):
        v = self.currentData()
        return None if v == INHERIT else bool(v)


class _OptInt(QWidget):
    """Checkbox "custom" + spin box; unchecked = use the global setting."""

    def __init__(self, value: int | None, lo: int, hi: int, suffix: str, special: str = ""):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        self.custom = QCheckBox("Custom")
        self.spin = QSpinBox()
        self.spin.setRange(lo, hi)
        self.spin.setSuffix(suffix)
        if special:
            self.spin.setSpecialValueText(special)
        self.custom.setChecked(value is not None)
        self.spin.setValue(int(value) if value is not None else lo)
        self.spin.setEnabled(value is not None)
        self.custom.toggled.connect(self.spin.setEnabled)
        h.addWidget(self.custom)
        h.addWidget(self.spin, 1)

    def value(self):
        return self.spin.value() if self.custom.isChecked() else None


class DeviceProfileDialog(QDialog):
    def __init__(self, ctx, dev: AndroidDevice, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.dev = dev
        repo = ctx.android_repo
        repo.ensure(dev)               # a device seen for the first time has no row yet
        saved = repo.get(dev.serial)
        prof = dict(saved.settings) if saved else {}
        self.setWindowTitle(f"Device settings — {dev.name}")
        self.setMinimumWidth(520)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(12)
        v.addWidget(label(dev.name, "h2"))
        v.addWidget(label(f"{dev.serial} · {dev.connection_text}", "subtle"))

        box = QGroupBox("Profile")
        f = QFormLayout(box)
        self.name = QLineEdit(saved.nickname if saved else "")
        self.name.setPlaceholderText(dev.info.display_name if dev.info and dev.info.display_name else dev.model)
        self.group = QComboBox()
        self.group.setEditable(True)
        self.group.addItem("")
        for g in repo.groups():
            self.group.addItem(g)
        self.group.setCurrentText(saved.group_name if saved else "")
        self.group.lineEdit().setPlaceholderText("e.g. Test phones, Office, Family")
        self.tags = QLineEdit(", ".join(saved.tags) if saved else "")
        self.tags.setPlaceholderText("comma separated, e.g. qa, android14, tablet")
        known = repo.all_tags()
        if known:
            self.tags.setToolTip("Existing tags: " + ", ".join(known))
        self.favorite = QCheckBox("Favorite (listed first, ★ filter)")
        self.favorite.setChecked(bool(saved and saved.favorite))
        f.addRow("Name", self.name)
        f.addRow("Group", self.group)
        f.addRow("Tags", self.tags)
        f.addRow("", self.favorite)
        if dev.connection == WIFI:
            self.reconnect = QCheckBox("Reconnect automatically")
            self.reconnect.setChecked(bool(saved.auto_reconnect) if saved else True)
            f.addRow("Wi-Fi", self.reconnect)
        else:
            self.reconnect = None
        v.addWidget(box)

        box = QGroupBox("Screen for this device (overrides Settings → Remote Devices)")
        f = QFormLayout(box)
        self.max_size = _OptInt(prof.get("scrcpy_max_size"), 0, 4096, " px", "Native")
        self.bitrate = _OptInt(prof.get("scrcpy_bitrate_mbps"), 1, 64, " Mbit/s")
        self.fps = _OptInt(prof.get("scrcpy_max_fps"), 0, 240, " fps", "Unlimited")
        self.audio = _TriState(prof.get("scrcpy_audio"))
        self.awake = _TriState(prof.get("scrcpy_stay_awake"))
        self.screen_off = _TriState(prof.get("scrcpy_turn_screen_off"))
        self.touches = _TriState(prof.get("scrcpy_show_touches"))
        self.on_top = _TriState(prof.get("scrcpy_always_on_top"))
        for text, w in (("Maximum size", self.max_size), ("Video bit rate", self.bitrate), ("Frame rate", self.fps),
                        ("Audio", self.audio), ("Stay awake", self.awake), ("Screen off while mirroring",
                                                                             self.screen_off),
                        ("Show touches", self.touches), ("Always on top", self.on_top)):
            f.addRow(text, w)
        v.addWidget(box)
        box = QGroupBox("Files")
        f = QFormLayout(box)
        self.start_dir = QLineEdit(prof.get("adb_remote_start_dir", ""))
        self.start_dir.setPlaceholderText(ctx.settings.get("adb_remote_start_dir") or "/sdcard")
        f.addRow("Open device folder", self.start_dir)
        v.addWidget(box)
        self.error = label("", "danger", wrap=True)
        v.addWidget(self.error)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Cancel", on_click=self.reject))
        row.addWidget(button("Save", "check", "primary", on_click=self.save))
        v.addLayout(row)

    def save(self) -> None:
        repo, serial = self.ctx.android_repo, self.dev.serial
        values = {"scrcpy_max_size": self.max_size.value(), "scrcpy_bitrate_mbps": self.bitrate.value(),
                  "scrcpy_max_fps": self.fps.value(), "scrcpy_audio": self.audio.value(),
                  "scrcpy_stay_awake": self.awake.value(), "scrcpy_turn_screen_off": self.screen_off.value(),
                  "scrcpy_show_touches": self.touches.value(), "scrcpy_always_on_top": self.on_top.value(),
                  "adb_remote_start_dir": self.start_dir.text().strip() or None}
        try:
            with self.ctx.db.transaction():
                repo.set_nickname(serial, self.name.text())
                repo.set_group(serial, self.group.currentText())
                repo.set_tags(serial, [t for t in self.tags.text().split(",")])
                repo.set_favorite(serial, self.favorite.isChecked())
                repo.set_device_settings(serial, values)
                if self.reconnect is not None:
                    repo.set_auto_reconnect(serial, self.reconnect.isChecked())
        except AppError as e:
            self.error.setText(e.user_message)
            return
        self.accept()
