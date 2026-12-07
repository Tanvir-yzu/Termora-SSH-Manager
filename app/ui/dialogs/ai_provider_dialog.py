"""Add / edit an AI provider configuration.

The form adapts to the provider type (key required/optional, base-URL label and default, custom
headers). The API key field is masked (with a show/hide toggle) and a saved key is never shown —
only a masked hint. Test Connection and Discover Models run on worker threads with a spinner.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.ai.endpoint import parse_headers_text
from app.ai.errors import AIError
from app.ai.manager import KEEP
from app.ai.models import ProviderConfig
from app.ui.components import icons
from app.ui.components.widgets import Spinner, button, hbox, label
from app.ui.themes import theme
from app.workers.tasks import run_task


class AIProviderDialog(QDialog):
    def __init__(self, ctx, config: ProviderConfig | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.manager = ctx.ai_manager
        self.registry = self.manager.registry
        self.original = config
        self.saved: ProviderConfig | None = None
        self._task = None
        self.setWindowTitle("Edit AI provider" if config else "Add AI provider")
        self.setMinimumWidth(620)
        self.resize(660, 760)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 20, 22, 18)
        outer.setSpacing(10)
        outer.addWidget(label(self.windowTitle(), "h2"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body.setObjectName("ScrollContent")
        form = QFormLayout(body)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(9)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self.name = QLineEdit(config.name if config else "")
        self.name.setPlaceholderText("e.g. OpenAI — work account")
        self.name.setMaxLength(80)
        form.addRow("Name", self.name)

        self.ptype = QComboBox()
        for spec in self.registry.specs():
            self.ptype.addItem(spec.display_name, spec.type_id)
        if config:
            self.ptype.setCurrentIndex(max(0, self.ptype.findData(config.provider_type)))
            self.ptype.setEnabled(False)   # changing type would orphan the credential semantics
        form.addRow("Provider", self.ptype)
        self.help = label("", "subtle", wrap=True)
        form.addRow("", self.help)

        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setAttribute(Qt.WA_InputMethodEnabled, False)
        self.key_toggle = self.key.addAction(icons.icon("eye", theme.current().muted, 16), QLineEdit.TrailingPosition)
        self.key_toggle.setToolTip("Show / hide the key")
        self.key_toggle.triggered.connect(self._toggle_key)
        self.key_label = label("API key")
        form.addRow(self.key_label, self.key)
        self.key_hint = label("", "subtle", wrap=True)
        self.remove_key = QCheckBox("Remove the saved key")
        form.addRow("", self.key_hint)
        form.addRow("", self.remove_key)

        self.base_url = QLineEdit(config.base_url if config else "")
        self.base_label = label("API base URL")
        form.addRow(self.base_label, self.base_url)

        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.NoInsert)
        self.model.lineEdit().setText(config.model_id if config else "")
        self.model.activated.connect(lambda i: self.model.lineEdit().setText(self.model.itemData(i) or
                                                                              self.model.itemText(i)))
        self.model.editTextChanged.connect(lambda t: t.strip() and (self._mark_model(False), self._show_error("")))
        self.btn_discover = button("Discover models", "search", on_click=self._discover)
        self.model_spinner = Spinner(16)
        mrow = QWidget()
        mrow.setLayout(hbox(self.model, self.model_spinner, self.btn_discover, spacing=6))
        self.model.setSizePolicy(self.model.sizePolicy().horizontalPolicy(), self.model.sizePolicy().verticalPolicy())
        form.addRow("Model ID", mrow)
        if config:
            for m in self.ctx.ai_repo.cached_models(config.id):
                self.model.addItem(m.id)
            self.model.lineEdit().setText(config.model_id)

        self.timeout = QSpinBox()
        self.timeout.setRange(1, 600)
        self.timeout.setSuffix(" s")
        self.timeout.setValue(config.timeout if config else 60)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(1, 1_000_000)
        self.max_tokens.setValue(config.max_output_tokens if config else 2048)
        form.addRow("Timeout", self.timeout)
        form.addRow("Max output tokens", self.max_tokens)
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(-0.1, 2.0)
        self.temperature.setSingleStep(0.1)
        self.temperature.setSpecialValueText("Provider default")
        self.temperature.setValue(config.temperature if config and config.temperature is not None else -0.1)
        form.addRow("Temperature", self.temperature)

        self.headers = QPlainTextEdit()
        self.headers.setPlaceholderText("Optional, one per line:\nX-Org-Id: abc123")
        self.headers.setFixedHeight(76)
        self.headers_label = label("Custom headers")
        self.headers_hint = label("", "subtle", wrap=True)
        self.clear_headers = QCheckBox("Remove saved headers")
        form.addRow(self.headers_label, self.headers)
        form.addRow("", self.headers_hint)
        form.addRow("", self.clear_headers)

        self.price_in = QDoubleSpinBox()
        self.price_out = QDoubleSpinBox()
        for sp, val in ((self.price_in, config.input_price_per_mtok if config else None),
                        (self.price_out, config.output_price_per_mtok if config else None)):
            sp.setRange(-0.01, 10_000)
            sp.setDecimals(4)
            sp.setPrefix("$")
            sp.setSpecialValueText("unknown")
            sp.setValue(val if val is not None else -0.01)
        form.addRow("Price / 1M input tokens", self.price_in)
        form.addRow("Price / 1M output tokens", self.price_out)
        form.addRow("", label("Optional. Used only for cost estimates, which are labelled as estimates.", "subtle",
                              wrap=True))

        self.enabled = QCheckBox("Enabled")
        self.enabled.setChecked(config.is_enabled if config else True)
        self.is_default = QCheckBox("Use as the default provider")
        self.is_default.setChecked(config.is_default if config else self.ctx.ai_repo.count() == 0)
        self.private = QCheckBox("Allow private network address (LAN server)")
        self.private.setChecked(config.allow_private_network if config else False)
        self.private_warn = label("Only enable this for a server on your own network that you trust. Requests and "
                                  "the API key will be sent to that address.", "subtle", wrap=True)
        form.addRow("", self.enabled)
        form.addRow("", self.is_default)
        form.addRow("", self.private)
        form.addRow("", self.private_warn)

        # test result + errors
        self.result_card = QFrame()
        self.result_card.setObjectName("CardFlat")
        rl = QVBoxLayout(self.result_card)
        rl.setContentsMargins(12, 10, 12, 10)
        self.result_title = label("", "h2")
        self.result_text = label("", wrap=True, selectable=True)
        rl.addWidget(self.result_title)
        rl.addWidget(self.result_text)
        self.result_card.hide()
        outer.addWidget(self.result_card)
        self.error = label("", wrap=True)
        self.error.setStyleSheet(f"color: {theme.current().danger};")
        self.error.hide()
        outer.addWidget(self.error)

        self.test_spinner = Spinner(16)
        self.btn_test = button("Test connection", "zap", on_click=self._test)
        self.btn_save = button("Save", "save", "primary", on_click=self._save)
        self.btn_save.setDefault(True)
        outer.addLayout(hbox(self.btn_test, self.test_spinner, None, button("Cancel", on_click=self.reject),
                             self.btn_save))
        self.ptype.currentIndexChanged.connect(self._type_changed)
        self.private.toggled.connect(lambda on: self.private_warn.setVisible(on))
        self._type_changed()
        self.private_warn.setVisible(self.private.isChecked())

    # -- dynamic form ------------------------------------------------------------------------------------
    @property
    def spec(self):
        return self.registry.spec(self.ptype.currentData())

    def _type_changed(self) -> None:
        spec = self.spec
        self.help.setText(spec.help + (f"\n{' '.join(spec.notes)}" if spec.notes else ""))
        optional = spec.api_key_optional or not spec.requires_api_key
        self.key_label.setText("API key (optional)" if optional else "API key")
        saved_hint = ""
        if self.original and self.manager.has_key(self.original):
            saved_hint = f"Saved key: {self.manager.masked_key(self.original)} — leave empty to keep it."
        self.key.setPlaceholderText("Leave empty to keep the saved key" if saved_hint else
                                    (f"Starts with {spec.key_prefix_hint}…" if spec.key_prefix_hint else
                                     ("Only if your server requires one" if optional else "Paste your API key")))
        self.key_hint.setText(saved_hint or "Stored in Windows Credential Manager, never in the database or logs.")
        self.remove_key.setVisible(bool(saved_hint) and optional)
        self.base_label.setText(spec.base_url_label)
        self.base_url.setPlaceholderText(spec.default_base_url or "https://your-server.example.com/v1")
        self.model.lineEdit().setPlaceholderText(
            "Required — " + (spec.model_placeholder or "model ID")
            + (" (or click Discover models)" if spec.supports_model_discovery else ""))
        self.btn_discover.setVisible(spec.supports_model_discovery)
        for w in (self.headers, self.headers_label, self.headers_hint):
            w.setVisible(spec.supports_custom_headers)
        has_saved_headers = bool(self.original and self.original.has_custom_headers)
        self.headers_hint.setText("Saved headers are hidden (they may contain tokens). Enter new headers to replace "
                                  "them." if has_saved_headers else "Stored in Windows Credential Manager.")
        self.clear_headers.setVisible(spec.supports_custom_headers and has_saved_headers)

    def _toggle_key(self) -> None:
        show = self.key.echoMode() == QLineEdit.Password
        self.key.setEchoMode(QLineEdit.Normal if show else QLineEdit.Password)

    # -- form → objects --------------------------------------------------------------------------------
    def _config(self) -> ProviderConfig:
        base = self.original
        cfg = ProviderConfig(
            name=self.name.text().strip(), provider_type=self.ptype.currentData(),
            model_id=self.model.currentText().strip(), base_url=self.base_url.text().strip(),
            timeout=self.timeout.value(), is_enabled=self.enabled.isChecked(), is_default=self.is_default.isChecked(),
            is_fallback=base.is_fallback if base else False, allow_private_network=self.private.isChecked(),
            max_output_tokens=self.max_tokens.value(),
            temperature=None if self.temperature.value() < 0 else round(self.temperature.value(), 2),
            input_price_per_mtok=None if self.price_in.value() < 0 else self.price_in.value(),
            output_price_per_mtok=None if self.price_out.value() < 0 else self.price_out.value(),
            has_custom_headers=base.has_custom_headers if base else False)
        if base:
            cfg.id, cfg.uid = base.id, base.uid
        return cfg

    def _key_arg(self):
        typed = self.key.text().strip()
        if typed:
            return typed
        if self.original and self.remove_key.isChecked():
            return ""
        return KEEP if self.original else ""

    def _headers_arg(self):
        if not self.spec.supports_custom_headers:
            return KEEP if self.original else {}
        text = self.headers.toPlainText().strip()
        if text:
            return parse_headers_text(text)
        if self.original and self.clear_headers.isChecked():
            return {}
        return KEEP if self.original else {}

    def _show_error(self, msg: str) -> None:
        self.error.setText(msg)
        self.error.setVisible(bool(msg))

    def _mark_model(self, invalid: bool) -> None:
        from app.ui.components.widgets import repolish
        self.model.setProperty("invalid", "true" if invalid else "false")
        repolish(self.model)

    def _model_missing(self) -> bool:
        """Empty model ID: highlight it and, where possible, fetch the model list so the user can pick one."""
        if self.model.currentText().strip():
            return False
        self._mark_model(True)
        self.model.setFocus()
        can_discover = self.spec.supports_model_discovery and (
            self.key.text().strip() or self.spec.api_key_optional or not self.spec.requires_api_key
            or (self.original is not None and self.manager.has_key(self.original)))
        if can_discover:
            self._show_error("Choose a model ID. Loading the models available to your key…")
            self._discover(pick=True)
        else:
            self._show_error("Enter a model ID (the grey text is only an example)."
                             + (" Add the API key first to list the available models."
                                if self.spec.supports_model_discovery else ""))
        return True

    # -- actions ---------------------------------------------------------------------------------------
    def _test(self) -> None:
        self._show_error("")
        if self._model_missing():
            return
        try:
            cfg, key, headers = self._config(), self._key_arg(), self._headers_arg()
            self.manager.validate(cfg, None if key is KEEP else key, None if headers is KEEP else headers,
                                  require_key=False)
        except AIError as e:
            self._show_error(e.user_message)
            return
        self.btn_test.setEnabled(False)
        self.test_spinner.start()
        self.result_title.setText("Testing…")
        self.result_text.setText(f"Sending a minimal request to {self.spec.display_name}…")
        self.result_card.show()
        # an unsaved form is tested as-is; a saved config gets its stored status updated only on save
        tmp = ProviderConfig(**{**cfg.__dict__, "id": None})
        self._task = run_task(self.manager.test, tmp, key, headers, on_done=self._tested,
                              on_error=self._test_failed, context=self)

    def _tested(self, r) -> None:
        self.btn_test.setEnabled(True)
        self.test_spinner.stop()
        color = theme.current().success if r.ok else theme.current().danger
        self.result_title.setText(f"<span style='color:{color}'>{'✔' if r.ok else '✖'} {r.label}</span>")
        lines = [f"<b>Provider:</b> {self.spec.display_name} · <b>Model:</b> {r.model or '—'}",
                 f"<b>Latency:</b> {f'{r.latency_ms:.0f} ms' if r.latency_ms is not None else '—'} · "
                 f"<b>Tested:</b> {r.tested_at.replace('T', ' ')}"]
        if r.ok:
            lines.append(f"<b>Reply:</b> {_esc(r.summary)}")
        else:
            lines.append(_esc(r.message))
        self.result_text.setText("<br>".join(lines))

    def _test_failed(self, e) -> None:
        self.btn_test.setEnabled(True)
        self.test_spinner.stop()
        self.result_title.setText("✖ Test failed")
        self.result_text.setText(_esc(getattr(e, "user_message", "") or "Unexpected error (see log)."))

    def _discover(self, pick: bool = False) -> None:
        self._pick_after_discovery = pick
        if not pick:
            self._show_error("")
        try:
            cfg, key, headers = self._config(), self._key_arg(), self._headers_arg()
        except AIError as e:
            self._show_error(e.user_message)
            return
        self.btn_discover.setEnabled(False)
        self.model_spinner.start()
        cfg_for_cache = cfg if cfg.id else ProviderConfig(**{**cfg.__dict__, "id": None})
        run_task(self.manager.discover_models, cfg_for_cache, key, headers, on_done=self._discovered,
                 on_error=self._discover_failed, context=self)

    def _discovered(self, models) -> None:
        self.btn_discover.setEnabled(True)
        self.model_spinner.stop()
        current = self.model.currentText()
        self.model.clear()
        for m in models:
            self.model.addItem(m.id + (f"   — {m.display_name}" if m.display_name and m.display_name != m.id else ""),
                               m.id)
        self.model.lineEdit().setText(current)   # never overwrite a manually entered model id
        self.result_title.setText(f"Found {len(models)} models")
        self.result_text.setText("Pick one from the list, or keep typing a model ID manually.")
        self.result_card.show()
        if not current and models:
            # Let the user choose explicitly instead of silently picking one.
            self._show_error("Choose a model from the list, then click Test connection or Save again."
                             if getattr(self, "_pick_after_discovery", False) else "")
            self.model.setFocus()
            self.model.showPopup()

    def _discover_failed(self, e) -> None:
        self.btn_discover.setEnabled(True)
        self.model_spinner.stop()
        self._show_error(getattr(e, "user_message", "") or "Model discovery failed (see log).")

    def _save(self) -> None:
        self._show_error("")
        if self._model_missing():
            return
        try:
            cfg = self._config()
            self.saved = self.manager.save(cfg, self._key_arg(), self._headers_arg())
        except AIError as e:
            self._show_error(e.user_message)
            return
        self.ctx.bus.ai_providers_changed.emit()
        self.accept()

    def done(self, r: int) -> None:
        if self._task is not None:
            self._task.cancel()
        super().done(r)


def _esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
