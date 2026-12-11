"""Broadcast Command — run one command on several SSH servers (example Termora plugin).

Uses only the public plugin API: the server list (read_servers), Termora's SSH service via
``ctx.ssh.run_many`` (execute_command — Termora asks the user to approve every run), a sidebar panel
(register_sidebar), a server right-click entry (register_menu) and notifications (show_notifications).
"""
import termora_plugin as tp

ui = tp.ui
MARK = {"ok": "succeeded", "failed": "failed", "cancelled": "cancelled"}


class Broadcast:
    def __init__(self, ctx: tp.PluginContext):
        self.ctx = ctx
        self.panel = ctx.panel("broadcast")
        self.servers: list[dict] = []
        self.selected: set[str] = set()
        self.job = None
        self.results: dict[str, dict] = {}

    # -- view -------------------------------------------------------------------------------------------
    def items(self) -> list[dict]:
        return [{"value": str(s["id"]), "label": s["name"],
                 "detail": f"{s['username']}@{s['host']}:{s['port']} · {s['group']}",
                 "checked": str(s["id"]) in self.selected} for s in self.servers]

    def render(self) -> None:
        self.panel.render(ui.column(
            ui.text("Choose servers, enter one command and run it on all of them. Termora shows you the command "
                    "and the servers and asks for approval before anything runs.", style="muted"),
            ui.row(
                ui.column(
                    ui.checklist("servers", self.items(), label="Servers"),
                    ui.row(ui.button("select_all", "Select all", style="ghost"),
                           ui.button("clear", "Clear", style="ghost"),
                           ui.button("refresh", "Refresh list", style="ghost")),
                ),
                ui.column(
                    ui.textarea("command", label="Command", placeholder="e.g. uptime && df -h /", rows=3,
                                monospace=True),
                    ui.row(ui.button("run", "Run on selected servers", style="primary"),
                           ui.button("cancel", "Cancel", style="danger", enabled=False)),
                    ui.status("status"),
                ),
            ),
            ui.outputs("outputs", []),
        ))

    def load_servers(self) -> None:
        try:
            self.servers = self.ctx.servers.list()
        except tp.PermissionDenied:
            self.servers = []
            self.panel.update("status", text="Grant the read_servers permission to list servers.", level="warning")
        known = {str(s["id"]) for s in self.servers}
        self.selected &= known

    # -- actions ----------------------------------------------------------------------------------------
    def run(self, values: dict) -> None:
        if self.job is not None:
            return
        ids = [v for v in values.get("servers", []) if v.isdigit()]
        command = (values.get("command") or "").strip()
        self.selected = set(ids)
        if not ids:
            self.panel.update("status", text="Select at least one server.", level="warning")
            return
        if not command or "\n" in command:
            self.panel.update("status", text="Enter one single-line command.", level="warning")
            return
        names = {str(s["id"]): s["name"] for s in self.servers}
        self.results = {i: {"title": names.get(i, i), "status": "queued", "text": ""} for i in ids}
        self.panel.update("status", text="Waiting for your approval in Termora…", level="info")
        self.panel.update("run", enabled=False)
        timeout = float(self.ctx.settings.get("timeout", 120) or 120)
        try:
            job = self.ctx.ssh.run_many([int(i) for i in ids], command, timeout=timeout)
        except tp.UserDenied:
            self.panel.update("status", text="Not approved — nothing was run.", level="warning")
            self.panel.update("run", enabled=True)
            return
        except tp.PermissionDenied:
            self.panel.update("status", text="Grant the execute_command permission to run commands.",
                              level="error")
            self.panel.update("run", enabled=True)
            return
        except tp.PluginError as e:
            self.panel.update("status", text=f"Could not run: {e}", level="error")
            self.panel.update("run", enabled=True)
            return
        self.job = job
        self.ctx.log.info(f"Broadcast to {len(ids)} server(s): {command}")
        self.panel.update("cancel", enabled=True)
        self.panel.update("status", text=f"Running on {len(ids)} server(s)…", level="running")
        job.on_update(self.on_update)
        self.show_outputs()

    def on_update(self, u: dict) -> None:
        key = str(u.get("server_id"))
        r = self.results.get(key)
        if r is None:
            return
        r["status"] = u.get("status", r["status"])
        if r["status"] == "running":
            r["text"] = "Running…"
        elif r["status"] in MARK:
            out = (u.get("output") or "").rstrip()
            err = u.get("error") or ""
            code = u.get("exit_code")
            head = f"[{MARK[r['status']]}" + (f", exit code {code}" if code is not None else "") + "]"
            r["text"] = "\n".join(x for x in (head, err, out) if x)
        self.show_outputs()
        if all(x["status"] in MARK for x in self.results.values()):
            self.finished()

    def show_outputs(self) -> None:
        self.panel.update("outputs", tabs=[{"id": k, "title": v["title"], "text": v["text"], "status": v["status"]}
                                           for k, v in self.results.items()])

    def finished(self) -> None:
        counts = {s: sum(1 for x in self.results.values() if x["status"] == s) for s in MARK}
        summary = f"{counts['ok']} succeeded, {counts['failed']} failed" + (
            f", {counts['cancelled']} cancelled" if counts["cancelled"] else "")
        level = "success" if counts["failed"] == 0 and counts["cancelled"] == 0 else "warning"
        self.panel.update("status", text=f"Done: {summary}", level=level)
        self.panel.update("run", enabled=True)
        self.panel.update("cancel", enabled=False)
        self.job = None
        if self.ctx.settings.get("notify_done", True):
            try:
                self.ctx.notify("Broadcast finished", summary, "success" if level == "success" else "warning")
            except tp.PermissionDenied:
                pass

    def cancel(self) -> None:
        if self.job is not None:
            self.job.cancel()
            self.panel.update("status", text="Cancelling…", level="warning")
            self.panel.update("cancel", enabled=False)


def activate(ctx: tp.PluginContext) -> None:
    b = Broadcast(ctx)
    b.load_servers()
    try:
        b.render()
    except tp.PermissionDenied:
        ctx.log.warning("The sidebar panel needs the register_sidebar permission.")
    panel = b.panel

    @panel.on("run")
    def _run(values):
        b.run(values)

    @panel.on("cancel")
    def _cancel(values):
        b.cancel()

    @panel.on("select_all")
    def _all(values):
        b.selected = {str(s["id"]) for s in b.servers}
        panel.update("servers", items=b.items())

    @panel.on("clear")
    def _clear(values):
        b.selected = set()
        panel.update("servers", items=b.items())

    @panel.on("refresh")
    def _refresh(values):
        b.selected = set(values.get("servers", []))
        b.load_servers()
        panel.update("servers", items=b.items())

    @panel.on("servers", "change")
    def _changed(values):
        b.selected = set(values.get("servers", []))

    @ctx.command("add_server")
    def _add(context):
        server = context.get("server")
        if not server:
            return
        b.load_servers()
        b.selected.add(str(server["id"]))
        panel.update("servers", items=b.items())
        panel.update("status", text=f"Added {server['name']} — open Broadcast in the sidebar.", level="info")
        try:
            ctx.notify("Broadcast", f"{server['name']} added to the selection")
        except tp.PermissionDenied:
            pass

    @ctx.on_shutdown
    def _stop():
        if b.job is not None:
            b.job.cancel()
