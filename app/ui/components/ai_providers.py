"""Settings → AI Providers: Providers, Models, Usage and Advanced tabs."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QGroupBox,
    QHeaderView,
    QLineEdit,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.ai.errors import STATUS_LABELS, AIError
from app.ui.components.widgets import (
    EmptyState,
    Spinner,
    button,
    confirm,
    hbox,
    label,
    show_error,
)
from app.ui.themes import theme
from app.workers.tasks import run_task


def _item(text: str, data=None, tip: str = "") -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
    if data is not None:
        it.setData(Qt.UserRole, data)
    if tip:
        it.setToolTip(tip)
    return it


def _when(ts: str | None) -> str:
    return ts.replace("T", " ")[:16] if ts else "never"


class ProvidersTab(QWidget):
    COLS = ["Name", "Provider", "Model", "Status", "Enabled", "Last connected", "Latency"]

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self._tests: dict[int, object] = {}
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 12, 0, 0)
        v.setSpacing(10)
        self.btn_add = button("Add provider", "plus", "primary", on_click=self.add)
        self.btn_edit = button("Edit", "edit", on_click=self.edit)
        self.btn_test = button("Test connection", "zap", on_click=self.test)
        self.btn_default = button("Set as default", "star", on_click=self.make_default)
        self.btn_toggle = button("Disable", "power", on_click=self.toggle_enabled)
        self.btn_delete = button("Delete", "trash", "danger", on_click=self.delete)
        self.spinner = Spinner(16)
        v.addLayout(hbox(self.btn_add, None, self.spinner, self.btn_test, self.btn_edit, self.btn_default,
                         self.btn_toggle, self.btn_delete, spacing=6))
        self.stack = QStackedWidget()
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setShowGrid(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.doubleClicked.connect(lambda _i: self.edit())
        self.empty = EmptyState(
            "zap", "No AI provider configured",
            "Add OpenAI, Anthropic Claude, Google Gemini, DeepSeek, OpenRouter, a local Ollama server or any "
            "OpenAI-compatible endpoint. Keys are kept in Windows Credential Manager. The rest of the app works "
            "without AI.", button("Add your first provider", "plus", "primary", on_click=self.add))
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.table)
        v.addWidget(self.stack, 1)
        # result card
        self.card = QFrame()
        self.card.setObjectName("CardFlat")
        cl = QVBoxLayout(self.card)
        cl.setContentsMargins(14, 10, 14, 10)
        self.card_title = label("", "h2")
        self.card_text = label("", wrap=True, selectable=True)
        cl.addWidget(self.card_title)
        cl.addWidget(self.card_text)
        v.addWidget(self.card)
        ctx.bus.ai_providers_changed.connect(self.reload)
        self.reload()

    # -- data -------------------------------------------------------------------------------------------
    def selected(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        cid = self.table.item(rows[0].row(), 0).data(Qt.UserRole)
        return self.ctx.ai_repo.get(cid)

    def reload(self) -> None:
        keep = self.selected()
        configs = self.ctx.ai_repo.list()
        self.stack.setCurrentWidget(self.table if configs else self.empty)
        reg = self.ctx.ai_manager.registry
        self.table.setRowCount(len(configs))
        p = theme.current()
        for r, c in enumerate(configs):
            marks = (" ★ default" if c.is_default else "") + (" ⤷ fallback" if c.is_fallback else "")
            self.table.setItem(r, 0, _item(c.name + marks, c.id))
            name = reg.spec(c.provider_type).display_name if reg.has(c.provider_type) else f"{c.provider_type} (unavailable)"
            self.table.setItem(r, 1, _item(name))
            self.table.setItem(r, 2, _item(c.model_id or "—"))
            status = STATUS_LABELS.get(c.last_connection_status, "Not tested") if c.last_connection_status else "Not tested"
            it = _item(("● " if c.last_connection_status else "○ ") + status, tip=c.last_connection_message)
            st = c.last_connection_status
            it.setForeground(theme_color(p.success if st == "connected" else p.danger if st else p.muted))
            self.table.setItem(r, 3, it)
            self.table.setItem(r, 4, _item("Yes" if c.is_enabled else "No"))
            self.table.setItem(r, 5, _item(_when(c.last_connected_at)))
            self.table.setItem(r, 6, _item(f"{c.last_latency_ms:.0f} ms" if c.last_latency_ms else "—"))
        if keep:
            for r in range(self.table.rowCount()):
                if self.table.item(r, 0).data(Qt.UserRole) == keep.id:
                    self.table.selectRow(r)
        elif configs:
            self.table.selectRow(0)
        self._selection_changed()

    def _selection_changed(self) -> None:
        c = self.selected()
        for b in (self.btn_edit, self.btn_test, self.btn_default, self.btn_toggle, self.btn_delete):
            b.setEnabled(c is not None)
        if c is None:
            self.card.setVisible(False)
            return
        self.btn_default.setEnabled(not c.is_default and c.is_enabled)
        self.btn_toggle.setText("Disable" if c.is_enabled else "Enable")
        self.btn_test.setEnabled(c.id not in self._tests)
        self._show_card(c)

    def _show_card(self, c, result=None) -> None:
        self.card.setVisible(True)
        p = theme.current()
        status = (result.status if result else c.last_connection_status) or ""
        label_ = STATUS_LABELS.get(status, "Not tested yet")
        color = p.success if status == "connected" else p.danger if status else p.muted
        self.card_title.setText(f"<span style='color:{color}'>●</span> {_esc(c.name)} — {label_}")
        lat = result.latency_ms if result else c.last_latency_ms
        lines = [f"<b>Model:</b> {_esc((result.model if result else '') or c.model_id or '—')} · "
                 f"<b>Latency:</b> {f'{lat:.0f} ms' if lat else '—'} · "
                 f"<b>Last tested:</b> {_when(result.tested_at if result else c.last_tested_at)} · "
                 f"<b>Key:</b> {_esc(self.ctx.ai_manager.masked_key(c) or 'none saved')}"]
        msg = (result.summary and f"Reply: {result.summary}" if result and result.ok else
               (result.message if result else c.last_connection_message))
        if msg:
            lines.append(_esc(msg))
        self.card_text.setText("<br>".join(lines))

    # -- actions -----------------------------------------------------------------------------------
    def add(self) -> None:
        from app.ui.dialogs.ai_provider_dialog import AIProviderDialog
        d = AIProviderDialog(self.ctx, parent=self.window())
        if d.exec() and d.saved:
            self.ctx.bus.toast.emit(f"AI provider “{d.saved.name}” saved", "success")

    def edit(self) -> None:
        c = self.selected()
        if not c:
            return
        from app.ui.dialogs.ai_provider_dialog import AIProviderDialog
        d = AIProviderDialog(self.ctx, c, parent=self.window())
        if d.exec() and d.saved:
            self.ctx.bus.toast.emit(f"AI provider “{d.saved.name}” updated", "success")

    def test(self) -> None:
        c = self.selected()
        if not c or c.id in self._tests:
            return
        self.spinner.start()
        self.btn_test.setEnabled(False)
        self.card_title.setText(f"Testing {_esc(c.name)}…")
        cid = c.id

        def done(result):
            self._tests.pop(cid, None)
            if not self._tests:
                self.spinner.stop()
            self.ctx.bus.ai_providers_changed.emit()
            cur = self.selected()
            if cur and cur.id == cid:
                self._show_card(cur, result)
            self.ctx.bus.toast.emit(f"{c.name}: {result.label}", "success" if result.ok else "error")

        def failed(e):
            self._tests.pop(cid, None)
            self.spinner.stop()
            self._selection_changed()
            show_error(self, "Test failed", e)

        self._tests[cid] = run_task(self.ctx.ai_manager.test, c, on_done=done, on_error=failed, context=self)

    def make_default(self) -> None:
        c = self.selected()
        if c:
            self.ctx.ai_repo.set_default(c.id)
            self.ctx.bus.ai_providers_changed.emit()
            self.ctx.bus.toast.emit(f"“{c.name}” is now the default AI provider", "success")

    def toggle_enabled(self) -> None:
        c = self.selected()
        if c:
            self.ctx.ai_repo.set_enabled(c.id, not c.is_enabled)
            self.ctx.bus.ai_providers_changed.emit()

    def delete(self) -> None:
        c = self.selected()
        if not c:
            return
        if not confirm(self, "Delete AI provider", f"Delete <b>{_esc(c.name)}</b>? Its API key is removed from "
                       "Windows Credential Manager. Usage statistics are kept.", "Delete", danger=True):
            return
        self.ctx.ai_manager.delete(c.id)
        self.ctx.bus.ai_providers_changed.emit()
        self.ctx.bus.toast.emit(f"Deleted “{c.name}”", "success")


def theme_color(hex_: str):
    from PySide6.QtGui import QColor
    return QColor(hex_)


class ModelsTab(QWidget):
    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 12, 0, 0)
        v.setSpacing(10)
        self.config = QComboBox()
        self.config.setMinimumWidth(280)
        self.config.currentIndexChanged.connect(self._load)
        self.btn_refresh = button("Discover / refresh models", "refresh", on_click=self.discover)
        self.spinner = Spinner(16)
        v.addLayout(hbox(label("Configuration"), self.config, None, self.spinner, self.btn_refresh))
        self.info = label("", "muted", wrap=True)
        v.addWidget(self.info)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter models…")
        self.search.textChanged.connect(self._filter)
        v.addWidget(self.search)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Model ID", "Name / details", "Context", "Published price / 1M (in · out)"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._row_selected)
        self.table.doubleClicked.connect(lambda _i: self.use_selected())
        v.addWidget(self.table, 1)
        self.manual = QLineEdit()
        self.manual.setPlaceholderText("Or type a model ID manually")
        self.btn_use = button("Use as this configuration's model", "check", "primary", on_click=self.use_selected)
        self.btn_validate = button("Validate with a real request", "zap", on_click=self.validate)
        v.addLayout(hbox(self.manual, self.btn_use, self.btn_validate))
        self.result = label("", wrap=True, selectable=True)
        v.addWidget(self.result)
        ctx.bus.ai_providers_changed.connect(self._fill_configs)
        self._fill_configs()

    def _fill_configs(self) -> None:
        cur = self.config.currentData()
        self.config.blockSignals(True)
        self.config.clear()
        for c in self.ctx.ai_repo.list():
            self.config.addItem(c.name, c.id)
        if cur is not None and self.config.findData(cur) >= 0:
            self.config.setCurrentIndex(self.config.findData(cur))
        self.config.blockSignals(False)
        self._load()

    def _cfg(self):
        cid = self.config.currentData()
        return self.ctx.ai_repo.get(cid) if cid else None

    def _load(self) -> None:
        c = self._cfg()
        enabled = c is not None
        for w in (self.btn_refresh, self.btn_use, self.btn_validate, self.manual):
            w.setEnabled(enabled)
        if not c:
            self.info.setText("Add a provider configuration first.")
            self.table.setRowCount(0)
            return
        reg = self.ctx.ai_manager.registry
        spec = reg.spec(c.provider_type) if reg.has(c.provider_type) else None
        fetched = self.ctx.ai_repo.models_fetched_at(c.id)
        discover = spec is not None and spec.supports_model_discovery
        self.btn_refresh.setEnabled(discover)
        self.info.setText(f"Current model: <b>{_esc(c.model_id or '—')}</b>. " +
                          (f"Model list fetched {_when(fetched)}." if fetched else
                           "No model list yet — click “Discover”." if discover else
                           "This provider does not support model discovery; enter the model ID manually."))
        self.manual.setText(c.model_id)
        models = self.ctx.ai_repo.cached_models(c.id)
        self.table.setRowCount(len(models))
        for r, m in enumerate(models):
            self.table.setItem(r, 0, _item(m.id, m.id))
            self.table.setItem(r, 1, _item(m.display_name))
            self.table.setItem(r, 2, _item(f"{m.context_length:,}" if m.context_length else "—"))
            price = (f"${m.input_price_per_mtok:.4g} · ${m.output_price_per_mtok:.4g}"
                     if m.input_price_per_mtok is not None and m.output_price_per_mtok is not None else "not published")
            self.table.setItem(r, 3, _item(price))
        self._filter(self.search.text())

    def _filter(self, text: str) -> None:
        t = text.lower().strip()
        for r in range(self.table.rowCount()):
            self.table.setRowHidden(r, bool(t) and t not in self.table.item(r, 0).text().lower())

    def discover(self) -> None:
        c = self._cfg()
        if not c:
            return
        self.spinner.start()
        self.btn_refresh.setEnabled(False)

        def done(models):
            self.spinner.stop()
            self._load()
            self.result.setText(f"Found {len(models)} models.")

        def failed(e):
            self.spinner.stop()
            self.btn_refresh.setEnabled(True)
            self.result.setText(_esc(getattr(e, "user_message", "") or "Model discovery failed (see log)."))

        run_task(self.ctx.ai_manager.discover_models, c, on_done=done, on_error=failed, context=self)

    def _row_selected(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if rows:
            self.manual.setText(self.table.item(rows[0].row(), 0).text())

    def use_selected(self) -> None:
        c = self._cfg()
        if not c:
            return
        model = self.manual.text().strip()
        if not model:
            self.result.setText("Choose a model from the list or type its ID.")
            return
        self.ctx.ai_repo.set_model(c.id, model)
        self.ctx.bus.ai_providers_changed.emit()
        self.result.setText(f"“{_esc(c.name)}” now uses <b>{_esc(model)}</b>. Validate it with a real request.")

    def validate(self) -> None:
        c = self._cfg()
        if not c:
            return
        model = self.manual.text().strip() or c.model_id
        c.model_id = model
        self.spinner.start()
        self.result.setText(f"Sending a minimal request to {_esc(model)}…")

        def done(r):
            self.spinner.stop()
            self.ctx.bus.ai_providers_changed.emit()
            color = theme.current().success if r.ok else theme.current().danger
            self.result.setText(f"<span style='color:{color}'>{'✔' if r.ok else '✖'} {r.label}</span> — "
                                f"{_esc(r.summary if r.ok else r.message)} "
                                f"({f'{r.latency_ms:.0f} ms' if r.latency_ms else '—'})")

        run_task(self.ctx.ai_manager.test, c, on_done=done,
                 on_error=lambda e: (self.spinner.stop(), self.result.setText(_esc(str(e)))), context=self)


class UsageTab(QWidget):
    COLS = ["Configuration", "Provider", "Model", "Requests", "Errors", "Input tokens", "Output tokens", "Total tokens",
            "Provider-reported cost", "Estimated cost", "Avg latency", "Fallbacks"]

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 12, 0, 0)
        v.setSpacing(10)
        self.period = QComboBox()
        for text, days in (("Last 7 days", 7), ("Last 30 days", 30), ("Last 90 days", 90), ("All time", 0)):
            self.period.addItem(text, days)
        self.period.setCurrentIndex(1)
        self.period.currentIndexChanged.connect(self.reload)
        v.addLayout(hbox(label("Period"), self.period, None,
                         button("Clear statistics", "trash", on_click=self.clear)))
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        v.addWidget(self.table, 1)
        v.addWidget(label("Token counts are exactly what each provider reported; “unavailable” means the provider did "
                          "not report usage. Provider-reported cost comes from the provider (e.g. OpenRouter). Estimated "
                          "cost is calculated from prices you entered or that the provider publishes, and may differ "
                          "from your bill. Only metadata is recorded — never prompts or replies.", "subtle", wrap=True))
        ctx.ai.usage_changed.connect(self.reload)
        self.reload()

    def reload(self) -> None:
        rows = self.ctx.ai_repo.usage_summary(self.period.currentData() or None)
        self.table.setRowCount(len(rows))
        reg = self.ctx.ai_manager.registry
        for r, row in enumerate(rows):
            partial = row["with_usage"] < row["requests"] - row["errors"]

            def tok(v, row=row, partial=partial):
                if row["with_usage"] == 0 or v is None:
                    return "unavailable"
                return f"{v:,}" + (" (partial)" if partial else "")

            ptype = row["provider_type"]
            vals = [row["config_name"], reg.spec(ptype).display_name if reg.has(ptype) else ptype, row["model_id"] or "—",
                    f"{row['requests']:,}", f"{row['errors']:,}", tok(row["input_tokens"]), tok(row["output_tokens"]),
                    tok(row["total_tokens"]),
                    f"${row['reported_cost']:.4f}" if row["reported_cost"] is not None else "not reported",
                    f"≈ ${row['estimated_cost']:.4f}" if row["estimated_cost"] is not None else "no price info",
                    f"{row['avg_latency_ms']:.0f} ms" if row["avg_latency_ms"] else "—", str(row["fallbacks"])]
            for col, val in enumerate(vals):
                self.table.setItem(r, col, _item(val))

    def clear(self) -> None:
        if confirm(self, "Clear statistics", "Delete all recorded AI usage statistics?", "Clear", danger=True):
            self.ctx.ai_repo.clear_usage()
            self.reload()


class AdvancedTab(QWidget):
    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        s = ctx.settings
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 12, 0, 0)
        v.setSpacing(12)

        box = QGroupBox("Requests")
        f = QVBoxLayout(box)
        self.retries = QSpinBox()
        self.retries.setRange(0, 5)
        self.retries.setValue(int(s.get("ai_max_retries")))
        self.retries.valueChanged.connect(lambda n: s.set("ai_max_retries", n))
        f.addLayout(hbox(label("Retries for temporary failures (timeouts, network errors, rate limits, outages)"),
                         None, self.retries))
        f.addWidget(label("Authentication, permission, invalid-model, invalid-request and quota errors are never retried.",
                          "subtle", wrap=True))
        v.addWidget(box)

        box = QGroupBox("Fallback provider")
        f = QVBoxLayout(box)
        self.fallback_on = QCheckBox("If the default provider fails temporarily, use a fallback provider")
        self.fallback_on.setChecked(bool(s.get("ai_fallback_enabled")))
        self.fallback = QComboBox()
        self.fallback_on.toggled.connect(self._fallback_changed)
        self.fallback.currentIndexChanged.connect(self._fallback_changed)
        f.addWidget(self.fallback_on)
        f.addLayout(hbox(label("Fallback configuration"), self.fallback, None))
        f.addWidget(label("You are always told when the fallback answers, and the statistics record which provider "
                          "actually handled each request. Off by default.", "subtle", wrap=True))
        v.addWidget(box)

        box = QGroupBox("AI-suggested commands")
        f = QVBoxLayout(box)
        self.exec_mode = QComboBox()
        self.exec_mode.addItem("Ask me to approve every command before it is sent to a terminal", "ask")
        self.exec_mode.addItem("Never send AI-suggested commands to a terminal (copy only)", "disabled")
        self.exec_mode.setCurrentIndex(max(0, self.exec_mode.findData(s.get("ai_command_execution"))))
        self.exec_mode.currentIndexChanged.connect(lambda _i: s.set("ai_command_execution", self.exec_mode.currentData()))
        f.addWidget(self.exec_mode)
        self.ctx_on = QCheckBox("Allow attaching terminal output to AI requests (sent to the selected provider)")
        self.ctx_on.setChecked(bool(s.get("ai_include_terminal_context")))
        self.ctx_on.toggled.connect(lambda on: s.set("ai_include_terminal_context", on))
        f.addWidget(self.ctx_on)
        self.hints_on = QCheckBox("Show an “Explain error” button in a terminal pane when a command fails "
                                  "(nothing is sent until you click it)")
        self.hints_on.setChecked(bool(s.get("ai_error_hints")))
        self.hints_on.toggled.connect(lambda on: s.set("ai_error_hints", on))
        f.addWidget(self.hints_on)
        f.addWidget(label("Commands never run automatically. Provider settings cannot change this policy.", "subtle",
                          wrap=True))
        v.addWidget(box)

        box = QGroupBox("Credential storage")
        f = QVBoxLayout(box)
        self.backend = label("", wrap=True, selectable=True)
        f.addWidget(self.backend)
        v.addWidget(box)
        v.addStretch(1)
        ctx.bus.ai_providers_changed.connect(self._fill_fallback)
        self._fill_fallback()
        self._show_backend()

    def _show_backend(self) -> None:
        try:
            self.ctx.ai_credentials.ensure_secure_backend()
            ok = True
        except AIError:
            ok = False
        name = self.ctx.ai_credentials.backend_name()
        self.backend.setText(("✔ " if ok else "✖ ") + f"API keys are stored in: {name}. "
                             + ("Nothing secret is written to the database or log files." if ok else
                                "No secure store is available, so API keys cannot be saved."))

    def _fill_fallback(self) -> None:
        self.fallback.blockSignals(True)
        self.fallback.clear()
        self.fallback.addItem("— none —", None)
        current = self.ctx.ai_repo.fallback()
        for c in self.ctx.ai_repo.list(enabled_only=True):
            if not c.is_default:
                self.fallback.addItem(c.name, c.id)
        if current and self.fallback.findData(current.id) >= 0:
            self.fallback.setCurrentIndex(self.fallback.findData(current.id))
        self.fallback.blockSignals(False)
        self.fallback.setEnabled(self.fallback_on.isChecked())

    def _fallback_changed(self) -> None:
        on = self.fallback_on.isChecked()
        self.ctx.settings.set("ai_fallback_enabled", on)
        self.fallback.setEnabled(on)
        try:
            self.ctx.ai_repo.set_fallback(self.fallback.currentData() if on else None)
        except AIError as e:
            show_error(self, "Fallback provider", e)
        self.ctx.bus.ai_providers_changed.emit()


class AIProvidersPanel(QWidget):
    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 16, 28, 20)
        self.tabs = QTabWidget()
        self.providers = ProvidersTab(ctx)
        self.models = ModelsTab(ctx)
        self.usage = UsageTab(ctx)
        self.advanced = AdvancedTab(ctx)
        self.tabs.addTab(self.providers, "Providers")
        self.tabs.addTab(self.models, "Models")
        self.tabs.addTab(self.usage, "Usage")
        self.tabs.addTab(self.advanced, "Advanced")
        v.addWidget(self.tabs)


def _esc(text) -> str:
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

