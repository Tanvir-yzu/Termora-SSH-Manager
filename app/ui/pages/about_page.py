"""About page with version and environment diagnostics."""
from __future__ import annotations

import platform
import sys

import PySide6
from PySide6.QtCore import Qt, QTimer, qVersion
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import config
from app.services import app_updates
from app.ui.components.widgets import Card, PageHeader, button, label
from app.ui.pages.base import Page
from app.workers.tasks import run_task


class AboutPage(Page):
    key = "about"
    title = "About"

    def __init__(self, shell):
        super().__init__(shell)
        self.root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("ScrollContent")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(30, 26, 30, 22)
        layout.setSpacing(16)
        scroll.setWidget(body)
        self.root.addWidget(scroll)
        layout.addWidget(PageHeader("About"))
        hero = Card(margins=24, spacing=10)
        row = QHBoxLayout()
        row.setSpacing(18)
        logo = QLabel()
        art = shell.brand_artwork(200)
        logo.setPixmap(art if art is not None else shell.app_logo(72))
        logo.setObjectName("BrandArtwork")
        row.addWidget(logo, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        t = label(config.APP_FULL_NAME)
        t.setObjectName("PageTitle")
        col.addWidget(t)
        col.addWidget(label(f"Version {config.APP_VERSION}", "badge-accent"), 0, Qt.AlignLeft)
        if art is None:                      # the artwork already shows the tagline
            col.addWidget(label(config.APP_TAGLINE, "h2"))
        col.addWidget(label(config.APP_DESCRIPTION, "muted", wrap=True))
        col.addWidget(label("Uses the native Windows OpenSSH client (ssh, sftp, ssh-keygen, ssh-add, ssh-keyscan) "
                            "as its SSH engine, Windows ConPTY for interactive terminals and Windows Credential "
                            "Manager for secrets.", "muted", wrap=True))
        col.addStretch(1)                    # keep the badge compact next to the tall artwork
        row.addLayout(col, 1)
        hero.lay.addLayout(row)
        layout.addWidget(hero)
        self.pending_update = None
        self.restart_requested = False
        self._task = None
        self._timer = QTimer(self, singleShot=True, timeout=self._auto_check)
        self._installed = app_updates.installed_here()
        if config.IS_WINDOWS:
            layout.addWidget(self._update_card())

        env = Card(margins=20, spacing=10)
        env.lay.addWidget(label("Environment", "h2"))
        form = QFormLayout()
        form.setVerticalSpacing(8)
        form.setHorizontalSpacing(18)
        self.info = {
            "Operating system": f"{platform.system()} {platform.release()} ({platform.version()}) {platform.machine()}",
            "Python": sys.version.split()[0],
            "Qt / PySide6": f"{qVersion()} / {PySide6.__version__}",
            "OpenSSH": f"{self.ctx.openssh.version or 'not found'} — {self.ctx.openssh.directory or ''}",
            "Data directory": str(config.data_dir()),
            "Mode": "Portable" if config.is_portable() else ("Packaged" if config.IS_FROZEN else "Source"),
        }
        for k, v in self.info.items():
            form.addRow(label(k, "muted"), label(v, selectable=True, wrap=True))
        env.lay.addLayout(form)
        env.lay.addWidget(button("Copy diagnostics", "copy", on_click=self._copy), 0, Qt.AlignLeft)
        layout.addWidget(env)

        lic = Card(margins=20, spacing=6)
        lic.lay.addWidget(label("Open-source components", "h2"))
        lic.lay.addWidget(label("PySide6 / Qt (LGPLv3) · pywinpty (MIT) · pyte (LGPLv3) · keyring (MIT) · "
                                "pyqtgraph (MIT) · NumPy (BSD) · Icons in the style of Lucide (ISC) · "
                                "OpenSSH (BSD) is used as an external, unmodified program.", "muted", wrap=True))
        layout.addWidget(lic)
        layout.addStretch(1)

    def _update_card(self):
        card = Card(margins=20, spacing=8)
        row = QHBoxLayout()
        row.addWidget(label("App updates", "h2"), 1)
        self.check_button = button("Check for updates", "refresh", on_click=self._check)
        self.restart_button = button("Update and restart", "refresh", "primary", on_click=self._restart)
        self.restart_button.hide()
        row.addWidget(self.check_button)
        row.addWidget(self.restart_button)
        card.lay.addLayout(row)
        self.automatic = QCheckBox("Automatically download updates and install when I quit")
        self.automatic.setChecked(self._installed and self.ctx.settings.get("app_auto_update"))
        self.automatic.toggled.connect(self._toggle_auto)
        card.lay.addWidget(self.automatic)
        self.update_status = label("Updates come from Termora’s GitHub releases.", "muted", wrap=True)
        self.update_status.setTextFormat(Qt.PlainText)
        card.lay.addWidget(self.update_status)
        if not self._installed:
            self.automatic.hide()
            self.check_button.hide()
            self.update_status.setText("Automatic updates are available in the Windows per-user installation.")
        return card

    def start_updates(self):
        if self._installed and self.automatic.isChecked():
            self._timer.start(10000)
        if self._installed and self.ctx.settings.get("app_update_from"):
            if self.ctx.settings.get("app_update_from") == config.APP_VERSION:
                self.update_status.setText("The last update did not finish. Check again or run the latest installer.")
                self.toast("Termora update did not finish. See About for details.", "warning")
            else:
                self.toast(f"Termora was updated to {config.APP_VERSION}.", "success")
            self.ctx.settings.set("app_update_from", "")

    def _toggle_auto(self, enabled):
        self.ctx.settings.set("app_auto_update", enabled)
        if enabled:
            self.start_updates()
            return
        self.shutdown()
        self.pending_update = None
        self.restart_button.hide()
        self.check_button.setEnabled(True)
        self.check_button.show()
        self.update_status.setText("Automatic updates are off. You can check manually.")

    def _auto_check(self):
        if self.automatic.isChecked():
            self._timer.start(6 * 60 * 60 * 1000)
            self._check()

    def _check(self):
        if not self._installed or self._task or self.pending_update:
            return
        self.check_button.setEnabled(False)
        self.update_status.setText("Checking for updates…")
        self._task = run_task(app_updates.check_and_download, on_done=self._checked,
                              on_error=self._failed, on_progress=self._progress, context=self)

    def _progress(self, status):
        version, percent = status
        self.update_status.setText(f"Downloading Termora {version} · {percent}%")

    def _failed(self, error):
        self._task = None
        self.check_button.setEnabled(True)
        self.update_status.setText(f"Update check failed. {error}")

    def _checked(self, release):
        self._task = None
        self.check_button.setEnabled(True)
        if not release:
            self.update_status.setText(f"Termora {config.APP_VERSION} is up to date.")
            return
        self.pending_update = release
        self.check_button.hide()
        self.restart_button.show()
        message = f"Termora {release.version} is ready."
        if self.automatic.isChecked():
            message += " It will install when you quit."
        self.update_status.setText(message)
        self.toast(message, "success")

    def _restart(self):
        self.restart_requested = True
        if not self.shell.close():  # user cancelled the existing active-session warning
            self.restart_requested = False

    def update_on_exit(self):
        if self.pending_update and (self.restart_requested or self.automatic.isChecked()):
            return self.pending_update
        return None

    def shutdown(self):
        self._timer.stop()
        if self._task:
            self._task.cancel()
            self._task = None

    def _copy(self) -> None:
        text = "\n".join(f"{k}: {v}" for k, v in self.info.items()) + f"\nApp: {config.APP_FULL_NAME} {config.APP_VERSION}"
        QGuiApplication.clipboard().setText(text)
        self.toast("Diagnostics copied", "success")
