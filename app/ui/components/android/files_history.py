"""Transfer history dialog (uploads / downloads recorded by the transfer queue)."""
from __future__ import annotations

import os

from PySide6.QtWidgets import QDialog, QHBoxLayout, QHeaderView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from app.ui.components.widgets import button, confirm, fmt_bytes, label


def show_transfer_history(parent: QWidget, ctx) -> None:
    dlg = QDialog(parent)
    dlg.setWindowTitle("Device transfer history")
    dlg.resize(880, 480)
    v = QVBoxLayout(dlg)
    v.setContentsMargins(18, 16, 18, 14)
    v.addWidget(label("Transfer history", "h2"))
    t = QTreeWidget()
    t.setHeaderLabels(["When", "Device", "Direction", "File", "Size", "Result"])
    t.setRootIsDecorated(False)
    records = ctx.android_repo.transfers()
    for r in records:
        file = r.remote_path if r.direction == "download" else r.local_path
        it = QTreeWidgetItem([r.created_at.replace("T", " "), r.device_name or r.serial,
                              "Upload" if r.direction == "upload" else "Download", os.path.basename(file) or file,
                              fmt_bytes(r.size) if r.size else "", r.status + (f" — {r.message}" if r.message else "")])
        it.setToolTip(3, f"PC: {r.local_path}\nDevice: {r.remote_path}")
        t.addTopLevelItem(it)
    t.header().setSectionResizeMode(3, QHeaderView.Stretch)
    v.addWidget(t, 1)
    if not records:
        v.addWidget(label("No transfers yet.", "subtle"))
    row = QHBoxLayout()

    def clear() -> None:
        if confirm(dlg, "Clear history", "Remove all transfer history entries?", "Clear", danger=True):
            ctx.android_repo.clear_transfers()
            t.clear()

    row.addWidget(button("Clear history", "trash", "ghost", on_click=clear))
    row.addStretch(1)
    row.addWidget(button("Close", on_click=dlg.accept))
    v.addLayout(row)
    dlg.exec()
