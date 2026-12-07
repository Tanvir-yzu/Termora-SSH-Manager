"""Reusable asynchronous UI flows shared by several pages."""
from __future__ import annotations

from typing import Callable

from PySide6.QtWidgets import QDialog, QWidget

from app.core.context import AppContext
from app.models.models import Server
from app.ui.components.widgets import error_text, show_error
from app.ui.dialogs.misc_dialogs import HostKeyDialog
from app.workers.tasks import run_task


def ensure_host_trusted(ctx: AppContext, server: Server, parent: QWidget,
                        on_ready: Callable[[], None], on_abort: Callable[[str], None] | None = None) -> None:
    """Make sure ``server``'s host key is in known_hosts before connecting.

    If it is unknown, the keys are fetched with ssh-keyscan and the user must
    confirm the fingerprint. Host keys are never accepted silently.
    """
    def abort(msg: str) -> None:
        if on_abort:
            on_abort(msg)

    def known_done(known: bool) -> None:
        if known:
            on_ready()
            return
        if ctx.builder.strict_mode() == "accept-new":
            on_ready()  # the user explicitly configured trust-on-first-use
            return
        run_task(ctx.host_keys.scan, server.host, server.port, min(server.connect_timeout, 15),
                 on_done=scanned, on_error=failed, context=parent)

    def scanned(keys) -> None:
        dlg = HostKeyDialog(server.host, server.port, keys, parent)
        if dlg.exec() != QDialog.Accepted:
            abort("Host key not trusted")
            return
        try:
            path = ctx.host_keys.trust(keys)
        except OSError as e:
            show_error(parent, "Could not update known_hosts", str(e))
            abort(str(e))
            return
        ctx.log_activity("security", f"Trusted host key for {server.host}:{server.port} "
                                     f"({', '.join(k.key_type + ' ' + k.fingerprint for k in keys)}) in {path}",
                         "warning", server)
        on_ready()

    def failed(e: BaseException) -> None:
        ctx.bus.toast.emit(error_text(e), "error")
        abort(error_text(e))

    run_task(ctx.host_keys.is_known, server.host, server.port, on_done=known_done, on_error=failed, context=parent)
