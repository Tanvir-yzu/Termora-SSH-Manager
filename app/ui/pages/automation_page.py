"""Automation Center: reusable device tasks, explicit runs with live results, and run history."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QHeaderView, QListWidget, QListWidgetItem, QMenu,
                               QSplitter, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from app.android.automation import (CANCELLED, FAILED, OK, SKIPPED, STEP_TYPES, AutomationRunner, Step, Task,
                                    confirmation_items, summarize)
from app.ui.components.widgets import (EmptyState, PageHeader, Spinner, button, confirm, error_text, label)
from app.ui.pages.base import Page
from app.ui.themes import theme
from app.workers.tasks import TaskHandle, run_task


def templates(folder: str) -> list[Task]:
    return [
        Task("Device report", "Collect information and a screenshot from every connected device.",
             [Step("info", {"folder": folder}), Step("screenshot", {"folder": folder})],
             {"mode": "all_connected", "serials": []}),
        Task("Export logcat", "Save the last 5000 log lines of every connected device.",
             [Step("logcat", {"folder": folder, "lines": 5000})], {"mode": "all_connected", "serials": []}),
        Task("Install test build", "Install an APK on the selected devices (choose the APK in the step).",
             [Step("install_apk", {"apk": "", "replace": True})], {"mode": "selected", "serials": []}),
    ]


class AutomationPage(Page):
    key = "automation"
    title = "Automation"

    def __init__(self, shell):
        super().__init__(shell)
        self.btn_new = button("New task", "plus", "primary", on_click=self.new_task)
        self.btn_tpl = button("From template", "wand", None, on_click=self._template_menu)
        self.root.addWidget(PageHeader("Automation Center", "Reusable tasks for your Android devices. Tasks run only "
                                       "when you click Run; commands and destructive steps are confirmed first.",
                                       [self.btn_tpl, self.btn_new]))
        split = QSplitter(Qt.Horizontal)
        left = QFrame()
        left.setObjectName("GlassCard")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.addWidget(label("Tasks", "h2"))
        self.list = QListWidget()
        self.list.currentItemChanged.connect(lambda *_: self._show_task())
        ll.addWidget(self.list, 1)
        split.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(6, 0, 0, 0)
        rv.setSpacing(10)
        self.detail = QFrame()
        self.detail.setObjectName("GlassCard")
        dv = QVBoxLayout(self.detail)
        dv.setContentsMargins(18, 14, 18, 14)
        dv.setSpacing(6)
        top = QHBoxLayout()
        self.t_name = label("", "h2")
        top.addWidget(self.t_name, 1)
        self.btn_run = button("Run", "play", "primary", on_click=self.run_selected)
        self.btn_cancel = button("Cancel run", "stop", "danger", on_click=self.cancel_run)
        self.btn_cancel.hide()
        self.btn_edit = button("Edit", "edit", None, on_click=self.edit_task)
        self.btn_more = button("", "more", "ghost", on_click=self._task_menu)
        for b in (self.btn_run, self.btn_cancel, self.btn_edit, self.btn_more):
            top.addWidget(b)
        dv.addLayout(top)
        self.t_desc = label("", "muted", wrap=True)
        self.t_targets = label("", "subtle", wrap=True)
        self.t_steps = label("", wrap=True)
        self.t_steps.setTextFormat(Qt.RichText)
        for w in (self.t_desc, self.t_targets, self.t_steps):
            dv.addWidget(w)
        rv.addWidget(self.detail)
        self.empty = EmptyState("wand", "No automation tasks yet",
                                "Create a task — for example collect device info and a screenshot from every "
                                "connected phone — or start from a template.",
                                button("New task", "plus", "primary", on_click=self.new_task))
        rv.addWidget(self.empty)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        live = QWidget()
        lv = QVBoxLayout(live)
        lv.setContentsMargins(0, 8, 0, 0)
        st = QHBoxLayout()
        self.spinner = Spinner(14)
        self.run_status = label("No task running.", "muted")
        st.addWidget(self.spinner)
        st.addWidget(self.run_status, 1)
        lv.addLayout(st)
        self.live = QTreeWidget()
        self.live.setHeaderLabels(["Device", "Step", "Result", "Details", "Time"])
        self.live.setRootIsDecorated(False)
        self.live.header().setSectionResizeMode(3, QHeaderView.Stretch)
        self.live.itemDoubleClicked.connect(self._show_output)
        lv.addWidget(self.live, 1)
        self.tabs.addTab(live, "Current run")
        hist = QWidget()
        hv = QVBoxLayout(hist)
        hv.setContentsMargins(0, 8, 0, 0)
        self.history = QTreeWidget()
        self.history.setHeaderLabels(["Started", "Task", "Status", "Summary"])
        self.history.setRootIsDecorated(False)
        self.history.header().setSectionResizeMode(3, QHeaderView.Stretch)
        self.history.itemDoubleClicked.connect(self._show_run)
        hv.addWidget(self.history, 1)
        hr = QHBoxLayout()
        hr.addStretch(1)
        hr.addWidget(button("Clear history", "trash", "ghost", on_click=self._clear_history))
        hv.addLayout(hr)
        self.tabs.addTab(hist, "History")
        rv.addWidget(self.tabs, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 3)
        self.root.addWidget(split, 1)
        self._handle: TaskHandle | None = None
        self._run_id: int | None = None
        self._results: list = []

    # -- data -----------------------------------------------------------------------------------------------
    def _devpage(self):
        return self.shell.pages.get("devices")

    def _connected(self) -> dict[str, str]:
        page = self._devpage()
        return {d.serial: d.name for d in (page.devices if page else []) if d.ready}

    def on_show(self) -> None:
        self.reload()

    def reload(self, select_id: int | None = None) -> None:
        cur = select_id or (self.current().id if self.current() else None)
        tasks = self.ctx.automation_repo.list()
        last = {}
        for r in self.ctx.automation_repo.runs(limit=500):
            last.setdefault(r.task_id, r)
        self.list.blockSignals(True)
        self.list.clear()
        for t in tasks:
            r = last.get(t.id)
            sub = f"{len(t.steps)} step(s)" + (f" · last run {r.status}" if r else " · never run")
            it = QListWidgetItem(f"{t.name}\n{sub}")
            it.setData(Qt.UserRole, t)
            self.list.addItem(it)
            if t.id == cur:
                self.list.setCurrentItem(it)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        self._show_task()
        self._fill_history()

    def current(self) -> Task | None:
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _show_task(self) -> None:
        t = self.current()
        self.detail.setVisible(t is not None)
        self.empty.setVisible(t is None)
        if t is None:
            return
        self.t_name.setText(t.name)
        self.t_desc.setText(t.description or "No description.")
        names = self._connected()
        if t.targets.get("mode") == "all_connected":
            tgt = f"Targets: all connected devices (now {len(names)})"
        else:
            tgt = "Targets: " + (", ".join(names.get(s, f"{s} (not connected)") for s in t.targets.get("serials", []))
                                 or "devices added by a Connect step")
        self.t_targets.setText(tgt + (" · continues after failures" if t.continue_on_error else ""))
        steps = []
        for n, s in enumerate(t.steps, 1):
            warn = " <span style='color:%s'>⚠ confirmed before running</span>" % theme.current().warning \
                if STEP_TYPES.get(s.type, {}).get("destructive") else ""
            steps.append(f"{n}. {_html(s.summary())}{warn}")
        self.t_steps.setText("<br>".join(steps))
        self.btn_run.setEnabled(self._handle is None)

    # -- editing --------------------------------------------------------------------------------------------
    def _all_devices(self):
        page = self._devpage()
        return [d for d in (page.devices if page else []) if d.state != "unauthorized"]

    def new_task(self, base: Task | None = None) -> None:
        from app.ui.components.android.task_editor import TaskEditor
        dlg = TaskEditor(self.ctx, self._all_devices(), base, self)
        if dlg.exec() == QDialog.Accepted:
            self.reload(dlg.saved.id)

    def edit_task(self) -> None:
        t = self.current()
        if t:
            from app.ui.components.android.task_editor import TaskEditor
            dlg = TaskEditor(self.ctx, self._all_devices(), t, self)
            if dlg.exec() == QDialog.Accepted:
                self.reload(dlg.saved.id)

    def _template_menu(self) -> None:
        from app.android.media import default_media_dir
        m = QMenu(self)
        for t in templates(str(default_media_dir(self.ctx.settings))):
            m.addAction(t.name, lambda t=t: self.new_task(t))
        m.exec(self.btn_tpl.mapToGlobal(self.btn_tpl.rect().bottomLeft()))

    def _task_menu(self) -> None:
        t = self.current()
        if not t:
            return
        m = QMenu(self)
        m.addAction("Duplicate", lambda: self.new_task(Task(f"{t.name} (copy)", t.description, list(t.steps),
                                                            dict(t.targets), t.continue_on_error)))
        m.addAction("Delete…", self._delete)
        m.exec(self.btn_more.mapToGlobal(self.btn_more.rect().bottomLeft()))

    def _delete(self) -> None:
        t = self.current()
        if t and confirm(self, "Delete task", f"Delete the task <b>{_html(t.name)}</b>? Its run history is kept.",
                         "Delete", danger=True):
            self.ctx.automation_repo.delete(t.id)
            self.reload()

    # -- running --------------------------------------------------------------------------------------------
    def run_selected(self) -> None:
        t = self.current()
        if t is None or self._handle is not None:
            return
        names = self._connected()
        targets = list(names) if t.targets.get("mode") == "all_connected" else \
            [s for s in t.targets.get("serials", []) if s in names]
        missing = [] if t.targets.get("mode") == "all_connected" else \
            [s for s in t.targets.get("serials", []) if s not in names]
        lines = [f"Run <b>{_html(t.name)}</b> on {len(targets)} connected device(s)?"]
        if missing:
            lines.append(f"Not connected (skipped): {', '.join(_html(s) for s in missing)}")
        items = confirmation_items(t)
        if items:
            lines.append("<br><b>These steps change the devices or run commands:</b><br>" +
                         "<br>".join(f"• <code>{_html(x)}</code>" for x in items))
        if not confirm(self, "Run automation", "<br>".join(lines), "Run", danger=bool(items)):
            return
        self._results = []
        self.live.clear()
        self.tabs.setCurrentIndex(0)
        self._run_id = self.ctx.automation_repo.start_run(t)
        runner = AutomationRunner(self.ctx.android, self._connected)
        self.spinner.start()
        self.run_status.setText(f"Running {t.name}…")
        self.btn_run.hide()
        self.btn_cancel.show()
        self.ctx.log_activity("automation", f"Started automation task '{t.name}' ({len(t.steps)} step(s), "
                                            f"{len(targets)} device(s))", "warning" if items else "info")
        self._running_task = t
        self._handle = run_task(runner.run, t, on_done=self._done, on_error=self._failed,
                                on_progress=self._progress, context=self)

    def cancel_run(self) -> None:
        if self._handle is not None:
            self._handle.cancel_event.set()
            self.run_status.setText("Cancelling after the current step…")

    def _progress(self, r) -> None:
        self._results.append(r)
        p = theme.current()
        color = {OK: p.success, FAILED: p.danger, CANCELLED: p.warning, SKIPPED: p.subtle}.get(r.status, p.text)
        step_label = STEP_TYPES.get(r.type, {}).get("label", r.type)
        it = QTreeWidgetItem([r.device, f"{r.step + 1}. {step_label}", r.status, r.message, f"{r.elapsed:.1f} s"])
        it.setForeground(2, QBrush(QColor(color)))
        it.setData(0, Qt.UserRole, r)
        it.setToolTip(3, r.message)
        self.live.addTopLevelItem(it)
        self.live.scrollToItem(it)

    def _finish(self, results, error: str = "") -> None:
        t = self._running_task
        status, summary = summarize(results) if results else ("failed", error or "The task did not run.")
        if error and results:
            summary += f" — {error}"
        if self._run_id:
            try:
                self.ctx.automation_repo.finish_run(self._run_id, status, summary, results)
            except Exception:  # noqa: BLE001 - db closing during shutdown
                pass
        self._handle = None
        self._run_id = None
        self.spinner.stop()
        self.btn_cancel.hide()
        self.btn_run.show()
        self.run_status.setText(f"{t.name}: {summary}")
        level = {"success": "success", "partial": "warning", "cancelled": "warning"}.get(status, "error")
        self.ctx.notifications.notify("automation_done", f"{t.name}: {summary}", level)
        self.ctx.log_activity("automation", f"Automation task '{t.name}' finished: {status} ({summary})",
                              "info" if status == "success" else "warning")
        self.reload(t.id)

    def _done(self, results) -> None:
        self._finish(results)

    def _failed(self, e: BaseException) -> None:
        self._finish(self._results, error_text(e))

    def _show_output(self, item: QTreeWidgetItem) -> None:
        r = item.data(0, Qt.UserRole)
        if r is None:
            return
        out = r.output if isinstance(r.output, str) else ""
        if out and Path(out).is_file():
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(out))
            return
        _text_dialog(self, f"{r.device} — step {r.step + 1}", f"{r.message}\n\n{out}".strip())

    # -- history --------------------------------------------------------------------------------------------
    def _fill_history(self) -> None:
        self.history.clear()
        p = theme.current()
        for r in self.ctx.automation_repo.runs():
            it = QTreeWidgetItem([r.started_at.replace("T", " "), r.task_name, r.status, r.summary])
            it.setForeground(2, QBrush(QColor({"success": p.success, "partial": p.warning, "cancelled": p.warning,
                                               "running": p.accent}.get(r.status, p.danger))))
            it.setData(0, Qt.UserRole, r)
            self.history.addTopLevelItem(it)

    def _show_run(self, item: QTreeWidgetItem) -> None:
        r = item.data(0, Qt.UserRole)
        lines = [f"{r.task_name} — {r.status}", f"Started {r.started_at}  ·  finished {r.finished_at or '—'}",
                 r.summary, ""]
        for e in r.log:
            lines.append(f"[{e.get('status')}] {e.get('device')} · step {int(e.get('step', 0)) + 1} "
                         f"{e.get('type')}: {e.get('message')}")
        _text_dialog(self, "Automation run", "\n".join(lines))

    def _clear_history(self) -> None:
        if confirm(self, "Clear history", "Delete the automation run history?", "Clear", danger=True):
            self.ctx.automation_repo.clear_runs()
            self._fill_history()

    def shutdown(self) -> None:
        if self._handle is not None:
            self._handle.cancel_event.set()


def _html(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _text_dialog(parent: QWidget, title: str, text: str) -> None:
    from PySide6.QtWidgets import QPlainTextEdit
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.resize(760, 460)
    v = QVBoxLayout(dlg)
    t = QPlainTextEdit(text)
    t.setReadOnly(True)
    t.setObjectName("LogcatView")
    v.addWidget(t)
    row = QHBoxLayout()
    row.addStretch(1)
    row.addWidget(button("Close", on_click=dlg.accept))
    v.addLayout(row)
    dlg.exec()
