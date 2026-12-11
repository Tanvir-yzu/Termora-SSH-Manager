"""A sidebar page contributed by a plugin: shows its declarative panel (rendered by Termora)."""
from __future__ import annotations

from app.ui.components.plugins.declarative import DeclarativeView
from app.ui.components.widgets import EmptyState, PageHeader, button, label
from app.ui.pages.base import Page


class PluginPanelPage(Page):
    def __init__(self, shell, plugin_id: str, panel_id: str, title: str):
        self.key = f"plugin:{plugin_id}:{panel_id}"
        self.title = title
        super().__init__(shell)
        self.plugin_id = plugin_id
        self.panel_id = panel_id
        pm = shell.plugins
        p = pm.get(plugin_id)
        self.header = PageHeader(title, f"Plugin: {p.name if p else plugin_id} · runs in its own process",
                                 [button("Plugin settings", "settings", "ghost", on_click=self._manage)])
        self.root.addWidget(self.header)
        self.view = DeclarativeView()
        self.view.event.connect(lambda element, ev, values: pm.ui_event(plugin_id, panel_id, element, ev, values))
        self.root.addWidget(self.view, 1)
        self.waiting = EmptyState("grid", "Waiting for the plugin", "The plugin has not drawn this panel yet.")
        self.root.addWidget(self.waiting, 1)
        self.root.addWidget(label("Plugins are third-party code. Termora shows what they send, checks every action "
                                  "against the permissions you granted, and asks before running commands.",
                                  "subtle", wrap=True))
        spec = pm.panel_specs.get((plugin_id, panel_id))
        if spec:
            self.render(spec)
        else:
            self.view.hide()

    def render(self, spec: dict) -> None:
        self.view.render(spec)
        self.view.show()
        self.waiting.hide()

    def update_element(self, element: str, props: dict) -> None:
        self.view.update_element(element, props)

    def _manage(self) -> None:
        self.shell.navigate("settings")
        settings = self.shell.pages["settings"]
        if hasattr(settings, "show_plugins"):
            settings.show_plugins(self.plugin_id)
