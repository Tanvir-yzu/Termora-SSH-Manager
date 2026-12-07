"""AI Assistant page: the full-size assistant (Chat / Debugger / Command / Agent).

The same assistant is also docked inside the Terminal page (see terminal_page.py); both use the
unified AIService and the independent command-approval policy.
"""
from __future__ import annotations

from app.ui.components.ai_assistant import AIAssistant
from app.ui.components.widgets import PageHeader
from app.ui.pages.base import Page


class AIPage(Page):
    key = "ai"
    title = "AI Assistant"

    def __init__(self, shell):
        super().__init__(shell)
        self.root.addWidget(PageHeader("AI Assistant", "Chat, debug errors, get commands and plan fixes with your "
                                       "configured AI provider. Also available as a panel in the Terminal (✦ AI)."))
        self.assistant = AIAssistant(self.ctx, self._target, open_settings=self.open_settings,
                                     on_insert=lambda: self.ctx.bus.navigate.emit("terminal"))
        self.root.addWidget(self.assistant, 1)
        self.ctx.bus.ask_ai.connect(self.ask)

    def _target(self):
        term = self.shell.pages.get("terminal")
        return term.current_tab() if term is not None else None

    def open_settings(self) -> None:
        self.ctx.bus.navigate.emit("settings")
        settings = self.shell.pages.get("settings")
        if settings is not None and hasattr(settings, "tabs"):
            settings.tabs.setCurrentWidget(settings.ai_panel)

    def ask(self, mode: str, text: str) -> None:
        self.ctx.bus.navigate.emit(self.key)
        self.assistant.ask(mode, text)

    def on_show(self) -> None:
        self.assistant._fill_providers()
        self.assistant.refresh_context()
        self.assistant.input.setFocus()

    def on_theme_changed(self) -> None:
        self.assistant.on_theme_changed()

    def shutdown(self) -> None:
        self.assistant.shutdown()
