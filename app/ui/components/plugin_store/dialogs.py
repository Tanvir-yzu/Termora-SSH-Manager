"""Plugin Store dialogs.

* ``InstallDialog``: download + verify in the background (progress, cancel) → permission review (new /
  removed permissions, folders, sandbox status, warnings, explicit approval) → atomic install → offer to enable.
  Also used for update, reinstall and repair.
* ``PermissionsDialog``: review, approve, deny, revoke and change the permissions of an installed plugin.
* ``PluginLogsDialog``: plugin log, runtime events and install history, with export.
"""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.plugins import manifest as mf
from app.ui.components.plugin_store.common import (
    LOW_RISK,
    IconTile,
    clear_layout,
    fmt_size,
    permission_detail_lines,
    permission_sentence,
    safe_link,
)
from app.ui.components.widgets import (
    IconLabel,
    button,
    confirm,
    error_text,
    hbox,
    label,
)
from app.workers.tasks import run_task

ACTION_TITLE = {"install": "Install", "update": "Update", "reinstall": "Reinstall", "repair": "Repair"}


class InstallDialog(QDialog):
    def __init__(self, store, entry, action: str = "install", parent: QWidget | None = None):
        super().__init__(parent)
        self.store, self.entry, self.action = store, entry, action
        self.prepared = None
        self.installed = None
        self.task = None
        self.checks: dict[str, QCheckBox] = {}
        self.setWindowTitle(f"{ACTION_TITLE.get(action, 'Install')} {entry.name}")
        self.setModal(True)
        self.setMinimumSize(620, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconTile(entry.name, 44))
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = label(f"{ACTION_TITLE.get(action, 'Install')} {entry.name}", "h2")
        col.addWidget(self.title)
        col.addWidget(label(f"{entry.version} · {entry.publisher_name} · {entry.repo_owner}/{entry.repo_name}",
                            "muted"))
        head.addLayout(col, 1)
        lay.addLayout(head)
        self.pages = QStackedWidget()
        lay.addWidget(self.pages, 1)
        self.pages.addWidget(self._progress_page())
        self.review = QWidget()
        self.pages.addWidget(self.review)
        self.pages.addWidget(self._message_page())
        self._start()

    # -- step 1: download + verify -----------------------------------------------------------------------
    def _progress_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 20, 0, 0)
        v.setSpacing(10)
        self.status = label("Preparing…", wrap=True)
        v.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedHeight(8)
        v.addWidget(self.bar)
        self.bytes = label("", "subtle")
        v.addWidget(self.bytes)
        v.addWidget(label("Termora downloads the ZIP from the pinned GitHub Release, checks its SHA-256 against the "
                          "registry and validates the package. Nothing is installed or run yet.", "subtle",
                          wrap=True))
        v.addStretch(1)
        self.cancel_btn = button("Cancel", on_click=self._cancel)
        v.addLayout(hbox(None, self.cancel_btn))
        return w

    def _start(self) -> None:
        store, entry, action = self.store, self.entry, self.action

        def work(progress, cancel_event):
            return store.prepare(entry, action, cancel_event, lambda t, d, n: progress((t, d, n)))
        self.task = run_task(work, on_done=self._prepared, on_error=self._failed, on_progress=self._progress,
                             context=self)

    def _progress(self, p) -> None:
        text, done, total = p
        self.status.setText(text)
        if total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(done * 1000 / max(1, total)))
            self.bytes.setText(f"{fmt_size(done)} of {fmt_size(total)}")
        elif not done:
            self.bar.setRange(0, 0)

    def _cancel(self) -> None:
        if self.task is not None and self.task.active:
            self.task.cancel()
        self.reject()

    def _failed(self, e: BaseException) -> None:
        kind = getattr(e, "kind", "error")
        title = {"integrity": "Package rejected", "blocked": "Not allowed", "incompatible": "Not compatible",
                 "offline": "GitHub not reachable", "rate_limited": "GitHub rate limit", "cancelled": "Cancelled",
                 "too_large": "Package too large", "not_found": "Release not found",
                 "invalid": "Invalid package"}.get(kind, "Could not prepare the plugin")
        self._show_message("alert", "danger", title, error_text(e), retry=kind in ("offline", "rate_limited"))

    # -- step 2: review ----------------------------------------------------------------------------------
    def _prepared(self, prepared) -> None:
        self.prepared = prepared
        e, m = prepared.entry, prepared.manifest
        lay = QVBoxLayout(self.review)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body.setObjectName("ScrollContent")
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 6, 0)
        v.setSpacing(10)
        facts = [(f"<b>Version</b> {escape(prepared.from_version + ' → ' if prepared.from_version else '')}"
                 f"{escape(m.version)}"),
                 f"<b>Release</b> {escape(e.release_tag)} · {escape(e.asset_name)} ({fmt_size(prepared.download.size)})",
                 (f"<b>SHA-256</b> ✓ verified <span style='font-family:monospace'>{prepared.verified.sha256[:24]}…"
                 f"</span>"),
                 f"<b>Source</b> {safe_link(e.repository)}"]
        info = label("<br>".join(facts), wrap=True)
        info.setTextFormat(Qt.RichText)
        info.setOpenExternalLinks(True)
        v.addWidget(info)
        for w in prepared.warnings:
            v.addWidget(label("⚠ " + w, "warning", wrap=True))
        v.addWidget(label("Permissions", "h3"))
        details = m.permission_details
        sandbox_on = self.store.sandbox_active()
        current = self.store.plugins.permissions.states(e.id) if prepared.from_version else {}
        if not m.permissions:
            v.addWidget(label("This plugin requests no permissions.", "subtle"))
        for perm in m.permissions:
            new = perm in prepared.added_permissions
            box = QFrame()
            box.setObjectName("CardFlat")
            bv = QVBoxLayout(box)
            bv.setContentsMargins(12, 8, 12, 8)
            bv.setSpacing(3)
            c = QCheckBox(permission_sentence(m.name, perm))
            if prepared.from_version and not new:
                c.setChecked(current.get(perm, False))
                c.setEnabled(False)
                c.setToolTip("Unchanged by this update. Change it later in the plugin's permissions.")
            else:
                c.setChecked(perm in LOW_RISK)
                self.checks[perm] = c
            row = QHBoxLayout()
            row.addWidget(c, 1)
            if new and prepared.from_version:
                row.addWidget(label("NEW", "badge-warning"))
            if perm in mf.SENSITIVE_PERMISSIONS:
                row.addWidget(label("Sensitive", "badge-danger"))
            bv.addLayout(row)
            for line in permission_detail_lines(perm, details, sandbox_on):
                d = label(line, "subtle", wrap=True)
                d.setIndent(26)
                bv.addWidget(d)
            v.addWidget(box)
        if prepared.removed_permissions:
            v.addWidget(label("No longer requested (will be removed): " + ", ".join(prepared.removed_permissions),
                              "subtle", wrap=True))
        v.addWidget(label("Isolation", "h3"))
        v.addWidget(label(prepared.sandbox.summary + ".", "subtle" if sandbox_on else "warning", wrap=True))
        self.ack = None
        if prepared.needs_unsandboxed_ack:
            self.ack = QCheckBox("I understand this community plugin runs without an OS sandbox: it runs as my user "
                                 "account and can read files I can read. I trust its publisher.")
            self.ack.toggled.connect(self._update_install_button)
            v.addWidget(self.ack)
        v.addWidget(label("Nothing is granted unless ticked. You can change or revoke permissions at any time. "
                          "A new plugin stays disabled until you enable it.", "subtle", wrap=True))
        v.addStretch(1)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)
        self.install_btn = button(ACTION_TITLE.get(prepared.action, "Install"), "download", "primary",
                                  on_click=self._commit)
        approve_all = button("Tick all", on_click=lambda: [c.setChecked(True) for c in self.checks.values()])
        approve_all.setVisible(bool(self.checks))
        lay.addLayout(hbox(approve_all, None, button("Cancel", on_click=self.reject), self.install_btn))
        self.title.setText(f"Review {m.name} {m.version}")
        self._update_install_button()
        self.pages.setCurrentWidget(self.review)

    def _update_install_button(self) -> None:
        self.install_btn.setEnabled(self.ack is None or self.ack.isChecked())

    def _commit(self) -> None:
        decisions = {p: c.isChecked() for p, c in self.checks.items()}
        risky = [p for p, g in decisions.items() if g and p in mf.SENSITIVE_PERMISSIONS]
        if risky and not confirm(self, "Grant sensitive permissions",
                                 f"Grant <b>{', '.join(risky)}</b> to {escape(self.entry.name)}?",
                                 "Grant and install"):
            return
        prepared, self.prepared = self.prepared, None          # commit() consumes (and cleans up) the download
        try:
            self.installed = self.store.commit(prepared, decisions,
                                               acknowledge_unsandboxed=bool(self.ack and self.ack.isChecked()))
        except Exception as e:  # noqa: BLE001 - shown to the user
            self._show_message("alert", "danger", "Installation failed", error_text(e) +
                               "\n\nThe previous state was kept.")
            return
        verb = {"update": "Updated", "repair": "Repaired", "reinstall": "Reinstalled"}.get(self.action, "Installed")
        p = self.installed
        self.store.ctx.bus.toast.emit(f"{verb} {p.name} {p.version}", "success")
        if p.enabled:
            self._show_message("check", "success", f"{verb} {p.name} {p.version}",
                               "The plugin is restarting with the new version.")
        else:
            self._show_message("check", "success", f"{verb} {p.name} {p.version}",
                               "The plugin is installed but not running. Enable it when you are ready.",
                               enable=True)

    # -- messages ----------------------------------------------------------------------------------------
    def _message_page(self) -> QWidget:
        self.msg = QWidget()
        self.msg_lay = QVBoxLayout(self.msg)
        self.msg_lay.setContentsMargins(0, 20, 0, 0)
        return self.msg

    def _show_message(self, icon: str, role: str, title: str, text: str, retry: bool = False,
                      enable: bool = False) -> None:
        clear_layout(self.msg_lay)
        head = QHBoxLayout()
        head.addWidget(IconLabel(icon, role, 26), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.addWidget(label(title, "h2"))
        col.addWidget(label(text, wrap=True, selectable=True))
        head.addLayout(col, 1)
        self.msg_lay.addLayout(head)
        self.msg_lay.addStretch(1)
        buttons = [None]
        if retry:
            buttons.append(button("Retry", "refresh", on_click=self._retry))
        if enable and self.installed is not None:
            buttons.append(button("Enable now", "power", "primary", on_click=self._enable))
        buttons.append(button("Close", on_click=self.accept))
        self.msg_lay.addLayout(hbox(*buttons))
        self.pages.setCurrentWidget(self.msg)

    def _retry(self) -> None:
        self.pages.setCurrentIndex(0)
        self._start()

    def _enable(self) -> None:
        pid = self.installed.id
        pm = self.store.plugins
        if pm.permissions.pending(pid):
            self.store.ctx.bus.toast.emit("Some permissions are not decided yet; the plugin starts without them.",
                                          "warning")
        pm.set_enabled(pid, True)
        self.accept()

    def reject(self) -> None:
        if self.task is not None and self.task.active:
            self.task.cancel()
        if self.prepared is not None:
            self.prepared.cleanup()
            self.prepared = None
        super().reject()

    def accept(self) -> None:
        if self.prepared is not None:
            self.prepared.cleanup()
            self.prepared = None
        super().accept()


class PermissionsDialog(QDialog):
    """Approve, deny, revoke or change the permissions of an installed plugin."""

    def __init__(self, plugins, plugin_id: str, sandbox_active: bool, parent: QWidget | None = None):
        super().__init__(parent)
        self.pm, self.pid = plugins, plugin_id
        p = plugins.get(plugin_id)
        self.setWindowTitle(f"Permissions of {p.name}")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(10)
        lay.addWidget(label(f"Permissions of {p.name}", "h2"))
        states = plugins.permissions.states(plugin_id)
        pending = set(plugins.permissions.pending(plugin_id))
        if pending:
            lay.addWidget(label(f"{len(pending)} permission(s) not decided yet (for example after an update).",
                                "warning", wrap=True))
        self.checks: dict[str, QCheckBox] = {}
        if not p.manifest.permissions:
            lay.addWidget(label("This plugin requests no permissions.", "subtle"))
        for perm in p.manifest.permissions:
            c = QCheckBox(permission_sentence(p.name, perm))
            c.setChecked(states.get(perm, False))
            self.checks[perm] = c
            row = QHBoxLayout()
            row.addWidget(c, 1)
            if perm in pending:
                row.addWidget(label("Not decided", "badge-warning"))
            lay.addLayout(row)
            for line in permission_detail_lines(perm, p.manifest.permission_details, sandbox_active):
                d = label(line, "subtle", wrap=True)
                d.setIndent(26)
                lay.addWidget(d)
        lay.addWidget(label("Changing permissions restarts a running plugin.", "subtle"))
        revoke = button("Revoke all", "x", "danger", on_click=self._revoke_all)
        revoke.setEnabled(bool(self.checks))
        lay.addLayout(hbox(revoke, None, button("Cancel", on_click=self.reject),
                           button("Save", "check", "primary", on_click=self._save)))

    def _revoke_all(self) -> None:
        for c in self.checks.values():
            c.setChecked(False)
        self._save()

    def _save(self) -> None:
        decisions = {k: c.isChecked() for k, c in self.checks.items()}
        states = self.pm.permissions.states(self.pid)
        risky = [k for k, g in decisions.items() if g and not states.get(k) and k in mf.SENSITIVE_PERMISSIONS]
        if risky and not confirm(self, "Grant sensitive permissions", f"Grant <b>{', '.join(risky)}</b>?", "Grant"):
            return
        if decisions:
            self.pm.set_permissions(self.pid, decisions)
        self.accept()


class PluginLogsDialog(QDialog):
    def __init__(self, store, plugin_id: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.store, self.pid = store, plugin_id
        pm = store.plugins
        p = pm.get(plugin_id)
        self.setWindowTitle(f"Logs of {p.name if p else plugin_id}")
        self.resize(820, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        tabs = QTabWidget()
        tabs.setDocumentMode(True)

        def text_tab(text: str) -> QPlainTextEdit:
            t = QPlainTextEdit(text)
            t.setReadOnly(True)
            t.setLineWrapMode(QPlainTextEdit.NoWrap)
            t.setProperty("mono", True)
            return t
        log_lines = [f"{e['created_at']}  {e['level'].upper():<7} {e['message']}"
                     for e in reversed(pm.logs.messages(plugin_id))]
        events = [f"{e['created_at']}  {e['event']:<8} {e['sandbox'] or '-':<18} {e['detail']}"
                  for e in reversed(pm.logs.runtime_events(plugin_id))]
        hist = [f"{h['created_at']}  {h['action']:<13} {h['from_version'] or '-':>8} → {h['to_version'] or '-':<8} "
                f"{'ok' if h['success'] else 'FAILED'}  {h['message']}" for h in store.repo.history(plugin_id)]
        tabs.addTab(text_tab("\n".join(log_lines) or "No log entries."), "Plugin log")
        tabs.addTab(text_tab("\n".join(events) or "No runtime events."), "Runtime events")
        tabs.addTab(text_tab("\n".join(hist) or "No install history."), "Install history")
        lay.addWidget(tabs, 1)
        lay.addLayout(hbox(button("Clear logs", "trash", "ghost", on_click=self._clear), None,
                           button("Export…", "download", on_click=self._export), button("Close", on_click=self.accept)))

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export plugin log", f"{self.pid}-log.txt", "Text (*.txt)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.store.plugins.logs.export_text(self.pid))
            self.store.ctx.bus.toast.emit("Log exported", "success")

    def _clear(self) -> None:
        if confirm(self, "Clear logs", "Delete the plugin log and its runtime events?", "Clear", danger=True):
            self.store.plugins.logs.clear(self.pid)
            self.accept()
