"""Automation task editor: name, targets and an ordered list of steps (form generated from STEP_TYPES)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QPlainTextEdit, QRadioButton, QSpinBox,
                               QVBoxLayout, QWidget)

from app.android.automation import STEP_TYPES, Step, Task, validate_step, validate_task
from app.core.errors import AppError
from app.ui.components.widgets import button, label


class StepDialog(QDialog):
    def __init__(self, step: Step, parent: QWidget | None = None):
        super().__init__(parent)
        spec = STEP_TYPES[step.type]
        self.step = Step(step.type, dict(step.params))
        self.setWindowTitle(spec["label"])
        self.setMinimumWidth(520)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.addWidget(label(spec["label"], "h2"))
        if step.type == "shell":
            v.addWidget(label("The command runs in the Android shell of each target device, exactly as written. "
                              "Termora shows it and asks for confirmation every time the task runs.", "warning",
                              wrap=True))
        if spec.get("destructive") and step.type != "shell":
            v.addWidget(label("Destructive step: it is confirmed before every run.", "warning", wrap=True))
        f = QFormLayout()
        self.fields: dict[str, tuple[str, QWidget]] = {}
        for name, (kind, default, text) in spec["params"].items():
            value = self.step.params.get(name, default)
            if kind == "bool":
                w = QCheckBox(text)
                w.setChecked(bool(value))
                f.addRow("", w)
            elif kind == "int":
                w = QSpinBox()
                w.setRange(0, 100000)
                w.setValue(int(value or 0))
                f.addRow(text, w)
            else:
                w = QLineEdit(str(value or ""))
                if kind == "address":
                    w.setPlaceholderText("192.168.1.20:5555")
                elif kind == "package":
                    w.setPlaceholderText("com.example.app")
                elif kind == "remote":
                    w.setPlaceholderText("/sdcard/Download")
                if kind in ("file", "path", "folder"):
                    row = QHBoxLayout()
                    row.addWidget(w, 1)
                    if kind in ("file", "path"):
                        row.addWidget(button("File…", on_click=lambda e=w, k=kind: self._pick_file(e, k)))
                    if kind in ("path", "folder"):
                        row.addWidget(button("Folder…", on_click=lambda e=w: self._pick_folder(e)))
                    f.addRow(text, row)
                else:
                    f.addRow(text, w)
            self.fields[name] = (kind, w)
        v.addLayout(f)
        self.error = label("", "danger", wrap=True)
        v.addWidget(self.error)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Cancel", on_click=self.reject))
        row.addWidget(button("OK", "check", "primary", on_click=self._ok))
        v.addLayout(row)

    def _pick_file(self, edit: QLineEdit, kind: str) -> None:
        flt = "Android packages (*.apk)" if self.step.type == "install_apk" else ""
        path, _ = QFileDialog.getOpenFileName(self, "Choose a file", edit.text(), flt)
        if path:
            edit.setText(path)

    def _pick_folder(self, edit: QLineEdit) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose a folder", edit.text())
        if path:
            edit.setText(path)

    def _ok(self) -> None:
        params = {}
        for name, (kind, w) in self.fields.items():
            if kind == "bool":
                params[name] = w.isChecked()
            elif kind == "int":
                params[name] = w.value()
            else:
                params[name] = w.text().strip()
        self.step.params = params
        try:
            validate_step(self.step)
        except AppError as e:
            self.error.setText(e.user_message)
            return
        self.accept()


class TaskEditor(QDialog):
    def __init__(self, ctx, devices: list, task: Task | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.task = task or Task("", targets={"mode": "selected", "serials": []})
        self.steps: list[Step] = [Step(s.type, dict(s.params)) for s in self.task.steps]
        self.setWindowTitle("Edit automation task" if task and task.id else "New automation task")
        self.setMinimumSize(640, 620)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        f = QFormLayout()
        self.name = QLineEdit(self.task.name)
        self.name.setPlaceholderText("e.g. Morning test-device check")
        self.desc = QPlainTextEdit(self.task.description)
        self.desc.setFixedHeight(56)
        f.addRow("Name", self.name)
        f.addRow("Description", self.desc)
        v.addLayout(f)

        v.addWidget(label("Target devices", "h2"))
        self.mode_group = QButtonGroup(self)
        self.all_connected = QRadioButton("All devices connected when the task runs")
        self.selected = QRadioButton("These devices:")
        self.mode_group.addButton(self.all_connected)
        self.mode_group.addButton(self.selected)
        (self.all_connected if self.task.targets.get("mode") == "all_connected" else self.selected).setChecked(True)
        v.addWidget(self.all_connected)
        v.addWidget(self.selected)
        self.targets = QListWidget()
        self.targets.setMaximumHeight(120)
        chosen = set(self.task.targets.get("serials", []))
        known = {d.serial: d for d in devices}
        for s in chosen:                    # keep targets that are not connected right now
            known.setdefault(s, None)
        for serial, d in known.items():
            text = f"{d.name}  ({d.connection_text} · {serial})" if d else f"{serial}  (not connected now)"
            it = QListWidgetItem(text)
            it.setData(Qt.UserRole, serial)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if serial in chosen else Qt.Unchecked)
            self.targets.addItem(it)
        self.targets.setEnabled(self.selected.isChecked())
        self.selected.toggled.connect(self.targets.setEnabled)
        v.addWidget(self.targets)

        head = QHBoxLayout()
        head.addWidget(label("Steps", "h2"))
        head.addStretch(1)
        self.btn_add = button("Add step", "plus", "primary", on_click=self._add_menu)
        head.addWidget(self.btn_add)
        v.addLayout(head)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _it: self._edit())
        v.addWidget(self.list, 1)
        row = QHBoxLayout()
        for text, icon, fn in (("Edit", "edit", self._edit), ("Up", "arrow-up", lambda: self._move(-1)),
                               ("Down", "chevron-down", lambda: self._move(1)), ("Remove", "trash", self._remove)):
            row.addWidget(button(text, icon, "ghost", on_click=fn))
        row.addStretch(1)
        self.cont = QCheckBox("Continue with the next steps when a step fails")
        self.cont.setChecked(self.task.continue_on_error)
        row.addWidget(self.cont)
        v.addLayout(row)
        self.error = label("", "danger", wrap=True)
        v.addWidget(self.error)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(button("Cancel", on_click=self.reject))
        bottom.addWidget(button("Save task", "save", "primary", on_click=self._save))
        v.addLayout(bottom)
        self._refresh()

    def _refresh(self) -> None:
        self.list.clear()
        for n, s in enumerate(self.steps, 1):
            warn = "⚠ " if STEP_TYPES.get(s.type, {}).get("destructive") else ""
            self.list.addItem(f"{n}. {warn}{s.summary()}")

    def _add_menu(self) -> None:
        m = QMenu(self)
        for key, spec in STEP_TYPES.items():
            m.addAction(("⚠ " if spec.get("destructive") else "") + spec["label"], lambda k=key: self._add(k))
        m.exec(self.btn_add.mapToGlobal(self.btn_add.rect().bottomLeft()))

    def _add(self, key: str) -> None:
        spec = STEP_TYPES[key]
        step = Step(key, {n: d for n, (_k, d, _t) in spec["params"].items()})
        if spec["params"]:
            dlg = StepDialog(step, self)
            if not dlg.exec():
                return
            step = dlg.step
        self.steps.append(step)
        self._refresh()
        self.list.setCurrentRow(len(self.steps) - 1)

    def _edit(self) -> None:
        i = self.list.currentRow()
        if i < 0 or not STEP_TYPES[self.steps[i].type]["params"]:
            return
        dlg = StepDialog(self.steps[i], self)
        if dlg.exec():
            self.steps[i] = dlg.step
            self._refresh()
            self.list.setCurrentRow(i)

    def _move(self, d: int) -> None:
        i = self.list.currentRow()
        j = i + d
        if 0 <= i < len(self.steps) and 0 <= j < len(self.steps):
            self.steps[i], self.steps[j] = self.steps[j], self.steps[i]
            self._refresh()
            self.list.setCurrentRow(j)

    def _remove(self) -> None:
        i = self.list.currentRow()
        if 0 <= i < len(self.steps):
            del self.steps[i]
            self._refresh()

    def result_task(self) -> Task:
        serials = [self.targets.item(i).data(Qt.UserRole) for i in range(self.targets.count())
                   if self.targets.item(i).checkState() == Qt.Checked]
        return Task(self.name.text().strip(), self.desc.toPlainText().strip(), list(self.steps),
                    {"mode": "all_connected" if self.all_connected.isChecked() else "selected", "serials": serials},
                    self.cont.isChecked(), self.task.id)

    def _save(self) -> None:
        task = self.result_task()
        try:
            validate_task(task)
            self.saved = self.ctx.automation_repo.save(task)
        except AppError as e:
            self.error.setText(e.user_message)
            return
        self.accept()
