"""Settings → Internet Sharing: easy setup guide and quick install for ngrok and Cloudflare quick tunnels."""
from __future__ import annotations

import shutil

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QScrollArea, QVBoxLayout, QWidget

from app.services import public_tunnel as pt
from app.ui.components.dashboard_widgets import Chip
from app.ui.components.widgets import Card, IconLabel, button, error_text, hbox, label, tool_button
from app.workers.tasks import run_task

LAN_PORT_HINT = "127.0.0.1:8765"


def _command_box(text: str, on_copy) -> QWidget:
    """Monospace command with a copy button."""
    w = QWidget()
    w.setObjectName("CmdBox")
    w.setAttribute(Qt.WA_StyledBackground, True)
    h = QHBoxLayout(w)
    h.setContentsMargins(12, 6, 6, 6)
    h.setSpacing(6)
    t = label(text, "mono", selectable=True)
    t.setWordWrap(True)
    h.addWidget(t, 1)
    h.addWidget(tool_button("copy", "Copy command", lambda: on_copy(text)))
    return w


class _Step(QWidget):
    """Numbered step: number badge (✓ when done) · title/text · optional widgets."""

    def __init__(self, n: int, title: str, text: str = ""):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(14)
        self.badge = QLabel(str(n))
        self.badge.setObjectName("StepBadge")
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.setFixedSize(28, 28)
        self._n = n
        lay.addWidget(self.badge, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        t = QLabel(title)
        t.setObjectName("StepTitle")
        col.addWidget(t)
        if text:
            col.addWidget(label(text, "muted", wrap=True))
        self.body = col
        lay.addLayout(col, 1)

    def add(self, w) -> None:
        if isinstance(w, QWidget):
            self.body.addWidget(w)
        else:
            self.body.addLayout(w)

    def set_done(self, done: bool) -> None:
        self.badge.setText("✓" if done else str(self._n))
        self.badge.setProperty("done", done)
        self.badge.style().unpolish(self.badge)
        self.badge.style().polish(self.badge)


class TunnelSetupPanel(QWidget):
    def __init__(self, ctx, shell, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.shell = shell
        self._status: dict[str, dict] = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("ScrollContent")
        v = QVBoxLayout(body)
        v.setContentsMargins(28, 22, 28, 24)
        v.setSpacing(16)
        scroll.setWidget(body)
        outer.addWidget(scroll)

        # intro
        intro = Card(margins=18, spacing=10)
        head = hbox(Chip("globe", "accent", 44, 22), spacing=14)
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel("Share files over the internet")
        t.setObjectName("SectionTitle")
        col.addWidget(t)
        col.addWidget(label("LAN Share works on your Wi-Fi by itself. To send a link that works anywhere (mobile data, "
                            "another city), install one free tunnel tool below — Termora then shows a "
                            "“Share over the internet” button on the LAN Share page.", "muted", wrap=True))
        head.addLayout(col, 1)
        self.btn_check = button("Check again", "refresh", on_click=self.check)
        head.addWidget(self.btn_check, 0, Qt.AlignTop)
        intro.lay.addLayout(head)
        compare = QHBoxLayout()
        compare.setSpacing(12)
        for title, lines in (("Cloudflare quick tunnel — easiest", ["No account needed", "No notice page for visitors",
                                                                    "New link every time"]),
                             ("ngrok — fixed setup", ["Free account + token", "Visitors tap “Visit Site” once",
                                                      "One tunnel at a time (free plan)"]),
                             ("LocalXpose", ["Free account + login", "Manual download (loclx.exe)",
                                             "https link on loclx.io"])):
            c = Card(flat=True, margins=12, spacing=4)
            c.lay.addWidget(_bold(title))
            for ln in lines:
                c.lay.addWidget(label("•  " + ln, "muted"))
            compare.addWidget(c, 1)
        intro.lay.addLayout(compare)
        v.addWidget(intro)

        # cloudflared
        self.cf_card, self.cf_status = self._provider_card("Cloudflare quick tunnel", "cloudflared", "orange")
        s1 = _Step(1, "Install cloudflared", "One click: Termora opens a terminal and runs winget for you. "
                                             "Accept the Windows prompt if one appears.")
        self.cf_install = button("Install cloudflared", "download", "primary", on_click=lambda: self.install("cloudflared"))
        s1.add(hbox(self.cf_install, None))
        s1.add(_command_box(pt.install_command("cloudflared"), self._copy))
        s2 = _Step(2, "Done — no account needed", "Open LAN Share, choose “Cloudflare quick tunnel” and click "
                                                  "“Share over the internet”. Behind the scenes Termora runs:")
        s2.add(_command_box(f"cloudflared tunnel --url http://{LAN_PORT_HINT}", self._copy))
        s2.add(hbox(button("Open LAN Share", "globe", on_click=lambda: self.ctx.bus.navigate.emit("share")),
                    button("How it works", "info", on_click=lambda: QDesktopServices.openUrl(
                        QUrl(pt.CLOUDFLARED_DOCS_URL))), None))
        self.cf_steps = [s1, s2]
        for s in self.cf_steps:
            self.cf_card.lay.addWidget(s)
        v.addWidget(self.cf_card)

        # ngrok
        self.ng_card, self.ng_status = self._provider_card("ngrok", "ngrok", "accent")
        n1 = _Step(1, "Install ngrok", "One click: Termora runs winget in a terminal.")
        self.ng_install = button("Install ngrok", "download", "primary", on_click=lambda: self.install("ngrok"))
        n1.add(hbox(self.ng_install, None))
        n1.add(_command_box(pt.install_command("ngrok"), self._copy))
        n2 = _Step(2, "Create a free ngrok account", "Sign up with Google, GitHub or e-mail.")
        n2.add(hbox(button("Open ngrok sign-up", "globe", on_click=lambda: QDesktopServices.openUrl(
            QUrl(pt.NGROK_SIGNUP_URL))), None))
        n3 = _Step(3, "Copy your authtoken and paste it here",
                   "ngrok dashboard → “Your Authtoken” → Copy. Termora hands it to ngrok "
                   "(ngrok config add-authtoken); Termora itself does not store it.")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.Password)
        self.token.setPlaceholderText("Paste your ngrok authtoken")
        self.token.returnPressed.connect(self.save_token)
        self.btn_token = button("Save token", "save", "primary", on_click=self.save_token)
        n3.add(hbox(button("Open token page", "key", on_click=lambda: QDesktopServices.openUrl(
            QUrl(pt.NGROK_TOKEN_URL))), self.token, self.btn_token, spacing=8))
        n3.add(_command_box("ngrok config add-authtoken <your-token>", self._copy))
        n4 = _Step(4, "Share", "Open LAN Share, choose “ngrok” and click “Share over the internet”. Termora runs:")
        n4.add(_command_box(f"ngrok http {LAN_PORT_HINT}", self._copy))
        n4.add(hbox(button("Open LAN Share", "globe", on_click=lambda: self.ctx.bus.navigate.emit("share")), None))
        self.ng_steps = [n1, n2, n3, n4]
        for s in self.ng_steps:
            self.ng_card.lay.addWidget(s)
        v.addWidget(self.ng_card)

        # LocalXpose (no winget package: download loclx.exe, point Termora at it, log in once)
        self.lx_card, self.lx_status = self._provider_card("LocalXpose", "loclx", "violet")
        x1 = _Step(1, "Download LocalXpose and choose loclx.exe",
                   "LocalXpose has no installer here: download the Windows zip, unzip it, then show Termora "
                   "where loclx.exe is.")
        self.lx_path = label("", "subtle", wrap=True, selectable=True)
        x1.add(hbox(button("Open download page", "download", "primary",
                           on_click=lambda: QDesktopServices.openUrl(QUrl(pt.LOCLX_DOWNLOAD_URL))),
                    button("Choose loclx.exe…", "folder", on_click=self.choose_loclx), None))
        x1.add(self.lx_path)
        x2 = _Step(2, "Create a free LocalXpose account", "Then copy your access token from the dashboard.")
        x2.add(hbox(button("Open sign-up", "globe", on_click=lambda: QDesktopServices.openUrl(
            QUrl(pt.LOCLX_SIGNUP_URL))), button("Open access token page", "key", on_click=lambda: QDesktopServices.openUrl(
                QUrl(pt.LOCLX_TOKEN_URL))), None))
        x3 = _Step(3, "Log in once", "Termora opens a terminal running “loclx account login” — paste your access "
                                     "token there. LocalXpose keeps it; Termora never sees or stores it.")
        self.lx_login = button("Log in to LocalXpose", "lock", on_click=self.loclx_login)
        x3.add(hbox(self.lx_login, None))
        x3.add(_command_box("loclx account login", self._copy))
        x4 = _Step(4, "Share", "Open LAN Share, choose “LocalXpose” and click “Share over the internet”. Termora runs:")
        x4.add(_command_box(f"loclx tunnel --raw-mode http --to {LAN_PORT_HINT}", self._copy))
        x4.add(hbox(button("Open LAN Share", "globe", on_click=lambda: self.ctx.bus.navigate.emit("share")), None))
        self.lx_steps = [x1, x2, x3, x4]
        for s in self.lx_steps:
            self.lx_card.lay.addWidget(s)
        v.addWidget(self.lx_card)

        safety = Card(margins=16, spacing=6)
        safety.lay.addLayout(hbox(IconLabel("shield", "success", 18), _bold("Safe by default"), None, spacing=10))
        for ln in ("Internet sharing is off until you click it on the LAN Share page, and asks every time.",
                   "It stops by itself after the time you choose (1 hour by default) and when Termora closes.",
                   "Internet visitors can only view and download unless you allow them to send files.",
                   "Only the files and folders you add are reachable, behind a secret link; “New link” revokes it."):
            safety.lay.addWidget(label("•  " + ln, "muted", wrap=True))
        v.addWidget(safety)
        v.addStretch(1)
        self._pending_install: str | None = None
        QTimer.singleShot(0, self.check)

    # -- ui helpers ---------------------------------------------------------------------------------------
    def _provider_card(self, title: str, key: str, role: str) -> tuple[Card, QLabel]:
        card = Card(margins=18, spacing=8)
        head = hbox(Chip("link" if key == "ngrok" else "zap", role, 40, 20), spacing=12)
        t = QLabel(title)
        t.setObjectName("SectionTitle")
        head.addWidget(t)
        head.addStretch(1)
        status = QLabel("Checking…")
        status.setObjectName("SetupPill")
        head.addWidget(status)
        card.lay.addLayout(head)
        return card, status

    def _copy(self, text: str) -> None:
        QGuiApplication.clipboard().setText(text)
        self.ctx.bus.toast.emit("Copied to the clipboard", "success")

    @staticmethod
    def _pill(lbl: QLabel, text: str, state: str) -> None:
        lbl.setText(text)
        lbl.setProperty("state", state)
        lbl.style().unpolish(lbl)
        lbl.style().polish(lbl)

    # -- detection ----------------------------------------------------------------------------------------
    def check(self) -> None:
        self.btn_check.setEnabled(False)

        def work():
            out = {}
            for key in ("cloudflared", "ngrok", "loclx"):
                exe = pt.find_agent(key)
                token = True
                if key == "ngrok":
                    token = pt.ngrok_token_configured()
                elif key == "loclx":
                    token = bool(exe) and pt.loclx_logged_in(exe)
                out[key] = {"exe": exe, "version": pt.agent_version(exe, key) if exe else "", "token": token}
            return out

        run_task(work, on_done=self._apply, on_error=lambda e: self.btn_check.setEnabled(True), context=self)

    def _apply(self, status: dict) -> None:
        self._status = status
        self.btn_check.setEnabled(True)
        cf, ng = status["cloudflared"], status["ngrok"]
        if cf["exe"]:
            self._pill(self.cf_status, f"Ready · v{cf['version']}" if cf["version"] else "Ready", "ok")
        else:
            self._pill(self.cf_status, "Not installed", "todo")
        self.cf_steps[0].set_done(bool(cf["exe"]))
        self.cf_steps[1].set_done(bool(cf["exe"]))
        self.cf_install.setText("Reinstall / update" if cf["exe"] else "Install cloudflared")

        if ng["exe"] and ng["token"]:
            self._pill(self.ng_status, f"Ready · v{ng['version'].split('-')[0]}" if ng["version"] else "Ready", "ok")
        elif ng["exe"]:
            self._pill(self.ng_status, "Needs authtoken", "warn")
        else:
            self._pill(self.ng_status, "Not installed", "todo")
        self.ng_steps[0].set_done(bool(ng["exe"]))
        self.ng_steps[1].set_done(bool(ng["token"]))
        self.ng_steps[2].set_done(bool(ng["exe"] and ng["token"]))
        self.ng_steps[3].set_done(bool(ng["exe"] and ng["token"]))
        self.ng_install.setText("Reinstall / update" if ng["exe"] else "Install ngrok")
        self.token.setEnabled(bool(ng["exe"]))
        self.btn_token.setEnabled(bool(ng["exe"]))
        self.token.setPlaceholderText("Token saved — paste a new one to replace it" if ng["token"]
                                      else "Paste your ngrok authtoken")
        lx = status.get("loclx") or {"exe": None, "version": "", "token": False}
        if lx["exe"] and lx["token"]:
            self._pill(self.lx_status, f"Ready · v{lx['version']}" if lx["version"] else "Ready", "ok")
        elif lx["exe"]:
            self._pill(self.lx_status, "Needs login", "warn")
        else:
            self._pill(self.lx_status, "Not set up", "todo")
        self.lx_path.setText(f"Using {lx['exe']}" if lx["exe"] else "loclx.exe not found yet.")
        self.lx_steps[0].set_done(bool(lx["exe"]))
        for s in self.lx_steps[1:]:
            s.set_done(bool(lx["exe"] and lx["token"]))
        self.lx_login.setEnabled(bool(lx["exe"]))
        self.lx_login.setText("Log in again" if lx["token"] else "Log in to LocalXpose")
        for btn, installed in ((self.cf_install, bool(cf["exe"])), (self.ng_install, bool(ng["exe"]))):
            btn.setProperty("variant", None if installed else "primary")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        share = self.shell.pages.get("share") if self.shell else None
        if share is not None and hasattr(share, "reload_providers"):
            share.reload_providers()

    # -- actions ------------------------------------------------------------------------------------------
    def choose_loclx(self) -> None:
        from pathlib import Path
        from PySide6.QtWidgets import QFileDialog
        start = str(Path.home() / "Downloads")
        path, _ = QFileDialog.getOpenFileName(self, "Choose loclx.exe", start, "LocalXpose (loclx*.exe)")
        if not path:
            return
        if not pt.looks_like_loclx(path):
            self.ctx.bus.toast.emit("Please choose the loclx.exe file from the LocalXpose download.", "warning")
            return
        self.ctx.settings.set("share_loclx_path", path)
        pt.set_custom_agent_path("loclx", path)
        self.ctx.log_activity("settings", f"LocalXpose agent set to {path}")
        self.check()

    def loclx_login(self) -> None:
        exe = (self._status.get("loclx") or {}).get("exe")
        if not exe:
            return
        pane = self.shell.pages["terminal"].open_local("cmd")
        if pane is None:
            return
        cmd = f'"{exe}" account login'
        tries = {"n": 0}

        def send() -> None:
            tries["n"] += 1
            if getattr(pane, "running", False):
                pane.term.view.send_input(cmd + "\r")
                self.ctx.bus.toast.emit("Paste your LocalXpose access token in the terminal, then come back and "
                                        "click “Check again”.", "info")
            elif tries["n"] < 50:
                QTimer.singleShot(200, send)

        QTimer.singleShot(300, send)

    def install(self, key: str) -> None:
        if not shutil.which("winget"):
            self.ctx.bus.toast.emit("winget is not available. Install “App Installer” from the Microsoft Store, "
                                    "or download the tool from its website.", "warning")
            QDesktopServices.openUrl(QUrl("https://apps.microsoft.com/detail/9NBLGGH4NNS1"))
            return
        terminal = self.shell.pages["terminal"]
        pane = terminal.open_local("cmd")
        if pane is None:
            return
        cmd = pt.install_command(key)
        self.ctx.log_activity("settings", f"Installing {key} with winget")
        tries = {"n": 0}

        def send() -> None:
            tries["n"] += 1
            if getattr(pane, "running", False):
                pane.term.view.send_input(cmd + "\r")
                self.ctx.bus.toast.emit(f"Installing {key}… come back to Settings and click “Check again” when it "
                                        "finishes.", "info")
            elif tries["n"] < 50:
                QTimer.singleShot(200, send)

        QTimer.singleShot(300, send)

    def save_token(self) -> None:
        exe = (self._status.get("ngrok") or {}).get("exe")
        token = self.token.text().strip()
        if not exe or not token:
            return
        self.btn_token.setEnabled(False)

        def done(_r) -> None:
            self.token.clear()
            self.ctx.bus.toast.emit("ngrok token saved — you're ready to share over the internet", "success")
            self.ctx.log_activity("settings", "ngrok authtoken configured")
            self.check()

        def failed(e: BaseException) -> None:
            self.btn_token.setEnabled(True)
            self.ctx.bus.toast.emit(error_text(e), "error")

        run_task(pt.save_ngrok_token, exe, token, on_done=done, on_error=failed, context=self)


def _bold(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("StepTitle")
    return lbl
