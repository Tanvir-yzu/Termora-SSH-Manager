"""Transfers: the device transfer queue across all devices (same queue as the Files tab)."""
from __future__ import annotations

from app.ui.components.widgets import PageHeader, button, label
from app.ui.pages.base import Page


class TransfersPage(Page):
    key = "transfers"
    title = "Transfers"

    def __init__(self, shell):
        super().__init__(shell)
        self.root.addWidget(PageHeader(
            "Transfers", "Uploads and downloads for all Android devices. Start transfers from a device's Files tab "
            "(drag and drop) or from Automation.",
            [button("Open a device's files", "folder", None, on_click=lambda: self.shell.navigate("devices"))]))
        self.root.addWidget(label("Pause queue lets running transfers finish and holds the rest. ADB cannot pause a "
                                  "single transfer mid-file; cancelled transfers remove their partial file.",
                                  "subtle", wrap=True))
        self.view = None

    def on_show(self) -> None:
        if self.view is None:
            from app.ui.components.android.file_manager import QueueView
            self.view = QueueView(self.ctx, self.shell.pages["devices"].transfer_queue, compact=False)
            self.root.addWidget(self.view, 1)
