"""About page with version and environment diagnostics."""
from __future__ import annotations

import platform
import sys

import PySide6
from PySide6.QtCore import Qt, qVersion
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QVBoxLayout

import config
from app.ui.components.widgets import Card, PageHeader, button, label
from app.ui.pages.base import Page


class AboutPage(Page):
    key = "about"
    title = "About"

    def __init__(self, shell):
        super().__init__(shell)
        self.root.addWidget(PageHeader("About"))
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
        self.root.addWidget(hero)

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
        self.root.addWidget(env)

        lic = Card(margins=20, spacing=6)
        lic.lay.addWidget(label("Open-source components", "h2"))
        lic.lay.addWidget(label("PySide6 / Qt (LGPLv3) · pywinpty (MIT) · pyte (LGPLv3) · keyring (MIT) · "
                                "pyqtgraph (MIT) · NumPy (BSD) · Icons in the style of Lucide (ISC) · "
                                "OpenSSH (BSD) is used as an external, unmodified program.", "muted", wrap=True))
        self.root.addWidget(lic)
        self.root.addStretch(1)

    def _copy(self) -> None:
        text = "\n".join(f"{k}: {v}" for k, v in self.info.items()) + f"\nApp: {config.APP_FULL_NAME} {config.APP_VERSION}"
        QGuiApplication.clipboard().setText(text)
        self.toast("Diagnostics copied", "success")
