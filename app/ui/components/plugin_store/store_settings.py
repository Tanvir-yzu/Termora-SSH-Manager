"""Plugin Store settings: registry URL, refresh, cache, network, community policy, sandbox/security."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QLineEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.core.errors import AppError
from app.plugins import sandbox as sb
from app.services.plugin_store.registry_config import DEFAULT_CATALOG_URL
from app.services.plugin_store.store_service import POLICIES
from app.ui.components.plugin_store.common import fmt_size
from app.ui.components.widgets import button, confirm, hbox, label


class StoreSettingsView(QWidget):
    registry_changed = Signal()

    def __init__(self, store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        s = store.ctx.settings
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body.setObjectName("ScrollContent")
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 4, 8, 4)
        v.setSpacing(14)

        reg = QGroupBox("Registry")
        rf = QFormLayout(reg)
        self.url = QLineEdit(s.get("plugin_store_registry_url"))
        self.url_error = label("", "danger", wrap=True)
        rf.addRow("Catalog URL", self.url)
        rf.addRow("", self.url_error)
        rf.addRow("", hbox(button("Save URL", "check", "primary", on_click=self._save_url),
                           button("Use default", on_click=lambda: self.url.setText(DEFAULT_CATALOG_URL)), None))
        rf.addRow("", label("A public GitHub repository with catalog/v1/index.json. Termora only contacts GitHub "
                            "hosts over HTTPS and never sends credentials.", "subtle", wrap=True))
        v.addWidget(reg)

        net = QGroupBox("Refresh and network")
        nf = QFormLayout(net)
        self.auto = QCheckBox("Refresh the catalog automatically")
        self.auto.setChecked(bool(s.get("plugin_store_auto_refresh")))
        self.auto.toggled.connect(lambda x: s.set("plugin_store_auto_refresh", x))
        nf.addRow(self.auto)
        self.hours = QSpinBox()
        self.hours.setRange(1, 168)
        self.hours.setSuffix(" h")
        self.hours.setValue(int(s.get("plugin_store_refresh_hours")))
        self.hours.valueChanged.connect(lambda x: s.set("plugin_store_refresh_hours", x))
        for sp in (self.hours,):
            sp.setMaximumWidth(160)
        nf.addRow("Refresh every", self.hours)
        self.timeout = QSpinBox()
        self.timeout.setRange(5, 120)
        self.timeout.setSuffix(" s")
        self.timeout.setValue(int(s.get("plugin_store_timeout")))
        self.timeout.valueChanged.connect(self._save_timeout)
        self.timeout.setMaximumWidth(160)
        nf.addRow("Network timeout", self.timeout)
        self.maxdl = QSpinBox()
        self.maxdl.setRange(1, 20)
        self.maxdl.setSuffix(" MB")
        self.maxdl.setValue(int(s.get("plugin_store_max_download_mb")))
        self.maxdl.valueChanged.connect(self._save_maxdl)
        self.maxdl.setMaximumWidth(160)
        nf.addRow("Maximum download", self.maxdl)
        v.addWidget(net)

        sec = QGroupBox("Security")
        sv = QVBoxLayout(sec)
        cap = sb.detect()
        sv.addWidget(label(cap.summary, "success" if cap.isolated else "warning", wrap=True))
        for d in cap.details:
            sv.addWidget(label("• " + d, "subtle", wrap=True))
        self.sandbox = QCheckBox("Run plugins in the OS sandbox when it is available")
        self.sandbox.setChecked(bool(s.get("plugin_sandbox_enabled", True)))
        self.sandbox.setEnabled(cap.mechanism == "bubblewrap")
        self.sandbox.toggled.connect(lambda x: s.set("plugin_sandbox_enabled", x))
        sv.addWidget(self.sandbox)
        sv.addWidget(label("Community plugins when there is no OS sandbox", "h3"))
        self.policy = QComboBox()
        for key, text in POLICIES.items():
            self.policy.addItem(text, key)
        self.policy.setCurrentIndex(max(0, self.policy.findData(s.get("plugin_store_community_policy"))))
        self.policy.activated.connect(self._save_policy)
        sv.addWidget(self.policy)
        self.unreviewed = QCheckBox("Show unreviewed plugins in Discover")
        self.unreviewed.setChecked(bool(s.get("plugin_store_show_unreviewed", True)))
        self.unreviewed.toggled.connect(lambda x: s.set("plugin_store_show_unreviewed", x))
        sv.addWidget(self.unreviewed)
        sv.addWidget(label("Official plugins always run. Each plugin runs in its own process and never receives "
                           "passwords, private keys or API keys; every action goes through Termora's permission "
                           "checks.", "subtle", wrap=True))
        v.addWidget(sec)

        cache = QGroupBox("Cache")
        cv = QVBoxLayout(cache)
        self.cache_info = label("", "muted")
        cv.addWidget(self.cache_info)
        cv.addLayout(hbox(button("Clear cache", "trash", on_click=self._clear_cache), None))
        v.addWidget(cache)
        v.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll)

    def refresh(self) -> None:
        src = self.store.current_source()
        n = self.store.repo.cached_count(src.id)
        when = (src.last_success_at or "never").replace("T", " ")
        self.cache_info.setText(f"{n} plugin(s) cached · last successful refresh {when} · "
                                f"{fmt_size(self.store.cache.size_bytes())} of images and downloads")

    def _save_url(self) -> None:
        self.url_error.setText("")
        try:
            self.store.set_registry_url(self.url.text())
        except AppError as e:
            self.url_error.setText(e.user_message)
            return
        self.store.ctx.bus.toast.emit("Registry saved", "success")
        self.registry_changed.emit()

    def _save_timeout(self, value: int) -> None:
        self.store.ctx.settings.set("plugin_store_timeout", value)
        self.store.reconfigure()

    def _save_maxdl(self, value: int) -> None:
        self.store.ctx.settings.set("plugin_store_max_download_mb", value)
        self.store.reconfigure()

    def _save_policy(self) -> None:
        key = self.policy.currentData()
        if key != "block" and not self.store.sandbox_active() and not confirm(
                self, "Allow community plugins without a sandbox",
                "Community plugins will run as your user account without OS isolation. They can read files your "
                "account can read. Termora still never gives them passwords or keys, and you approve each plugin.",
                "Allow", danger=True):
            self.policy.setCurrentIndex(max(0, self.policy.findData(
                self.store.ctx.settings.get("plugin_store_community_policy"))))
            return
        self.store.ctx.settings.set("plugin_store_community_policy", key)
        self.registry_changed.emit()

    def _clear_cache(self) -> None:
        self.store.cache.clear()
        self.store.catalog = None
        self.refresh()
        self.store.ctx.bus.toast.emit("Plugin Store cache cleared", "success")
        self.registry_changed.emit()
