"""Live Share Terminal: let a friend watch one of your Termora terminals from a browser on the same network,
or over the internet, and type into it only when you allow it.

Needs Termora's terminal plugin API (``ctx.terminals``: permissions read_terminal_screen and
send_terminal_input). Internet sharing uses Termora's own tunnel programs (``ctx.tunnel``: permission
open_public_tunnel, ngrok / Cloudflare quick tunnel / LocalXpose, the same ones LAN Share uses); it is off
until the host turns it on for one share, Termora asks before it starts and stops it on a timer. The share
runs inside this plugin's own process; see live_share_server.py for the security model.
"""
from __future__ import annotations

import re
import threading

import termora_plugin as tp

from live_share_server import MAX_VIEWERS, WAITING, LiveShare, lan_addresses

PANEL = "main"
DEFAULT_PORT = "8790"
LOCAL_ONLY = "127.0.0.1 (this computer only)"
ALL_NETWORKS = "0.0.0.0 (all networks, less safe)"
ASK = "Ask me before letting someone watch"
AUTO = "Let people with the link watch at once"
NO_PROVIDER = "(no tunnel program installed)"
DURATIONS = {"Stop after 30 minutes": 30, "Stop after 1 hour": 60, "Stop after 4 hours": 240,
             "Keep on until I stop it": 0}
DEFAULT_DURATION = "Stop after 1 hour"
INSTALL_HINT = ("To share over the internet, install cloudflared (no account: winget install "
                "Cloudflare.cloudflared) or ngrok with your free authtoken, then press Refresh list.")


def terminal_label(t: dict) -> str:
    return f"{t['title']}  [{t['id']}]"


def terminal_id(label: str) -> str | None:
    m = re.search(r"\[(t\d+)\]\s*$", label or "")
    return m.group(1) if m else None


def link_field(element_id: str, label: str, placeholder: str) -> dict:
    """A link the user copies: read-only with a Copy button (older Termora ignores both and shows a plain field)."""
    node = tp.ui.input(element_id, label, value="", placeholder=placeholder)
    node.update(readonly=True, copy=True)
    return node


def bind_address(choice: str) -> str:
    return (choice or "").split(" ", 1)[0]


class LiveSharePlugin:
    def __init__(self, ctx):
        self.ctx = ctx
        self.panel = ctx.panel(PANEL)
        self.share: LiveShare | None = None
        self.tid: str | None = None
        self.terms: list[dict] = []
        self.input_granted = False
        self.lock = threading.RLock()
        self.addresses = lan_addresses()
        self.providers: list[dict] = []
        self.provider_note = ""                     # why internet sharing is unavailable, if it is
        self.internet_share: LiveShare | None = None   # the share the tunnel belongs to, while one runs
        self.internet_minutes = 60

    # -- panel ----------------------------------------------------------------------------------------------
    def address_options(self) -> list[str]:
        return [*self.addresses, LOCAL_ONLY, ALL_NETWORKS]

    def provider_options(self) -> list[str]:
        return [p["name"] for p in self.providers] or [NO_PROVIDER]

    def spec(self) -> dict:
        ui = tp.ui
        options = [terminal_label(t) for t in self.terms] or ["(no open terminal)"]
        providers = self.provider_options()
        return ui.column(
            ui.text("Let a friend watch one terminal from their browser, on your network or over the internet. "
                    "Everyone is watch-only until you allow typing for a person.", style="muted"),
            ui.row(ui.select("terminal", options, value=options[0], label="Terminal to share"),
                   ui.button("refresh", "Refresh list")),
            ui.row(ui.select("address", self.address_options(), value=self.address_options()[0],
                             label="Share on"),
                   {**ui.input("port", "Port", value=DEFAULT_PORT), "size": "short"}),   # narrow on hosts that know "size"
            ui.select("admission", [ASK, AUTO], value=ASK, label="New viewers"),
            ui.row(ui.button("start", "Start sharing", style="primary"),
                   ui.button("stop", "Stop sharing", style="danger", enabled=False)),
            ui.status("state", "Not sharing.", "info"),
            link_field("link", "Link to send (works only while you share)", "Press Start sharing to get a link"),
            ui.text("Plain HTTP on your network: anyone who sees the link can ask to watch. Anything a person "
                    "types runs as you.", style="subtle"),
            ui.divider(),
            ui.heading("Share over the internet"),
            ui.text("Off until you turn it on for this share. People from the internet always wait for you to "
                    "let them in, and start watch-only.", style="muted"),
            ui.row(ui.select("provider", providers, value=providers[0], label="Tunnel program"),
                   ui.select("duration", list(DURATIONS), value=DEFAULT_DURATION, label="Time limit")),
            ui.row(ui.button("internet", "Share over the internet", enabled=False),
                   ui.button("internet_stop", "Stop internet sharing", style="danger", enabled=False)),
            ui.status("internet_state", self.provider_note or "Start sharing first.", "info"),
            link_field("public_link", "Internet link to send", "Appears here once the tunnel is up"),
            ui.divider(),
            ui.heading("People"),
            ui.checklist("viewers", [], label="Tick one or more people, then choose what to do"),
            ui.row(ui.button("admit", "Let in", enabled=False),
                   ui.button("allow_typing", "Allow typing", enabled=False),
                   ui.button("watch_only", "Watch only", enabled=False),
                   ui.button("revoke_all", "Stop all typing", enabled=False),
                   ui.button("remove", "Remove", style="danger", enabled=False)),
        )

    def render(self) -> None:
        self.refresh_terminals(update=False)
        self.refresh_providers(update=False)
        self.panel.render(self.spec())

    def refresh_providers(self, update: bool = True) -> None:
        tunnel = getattr(self.ctx, "tunnel", None)
        self.providers, self.provider_note = [], ""
        if tunnel is None:
            self.provider_note = "Internet sharing needs a newer Termora (the internet sharing update)."
        else:
            try:
                self.providers = list(tunnel.providers())
            except tp.PermissionDenied:
                self.provider_note = "Grant 'open_public_tunnel' in Plugin settings to share over the internet."
            except tp.PluginError:
                self.provider_note = "Internet sharing needs a newer Termora (the internet sharing update)."
            else:
                if not self.providers:
                    self.provider_note = INSTALL_HINT
        if update:
            options = self.provider_options()
            self.panel.update("provider", options=options, value=options[0])
            self.show_internet()

    def internet_state(self, text: str, level: str = "info") -> None:
        self.panel.update("internet_state", text=text, level=level)

    def show_internet(self, text: str | None = None, level: str = "info") -> None:
        """Enable the internet buttons for the current state; show ``text`` (or a default) as the status."""
        share = self.share
        on = bool(share and share.running)
        active = self.internet_share is not None and self.internet_share is share
        self.panel.update("internet", enabled=on and bool(self.providers) and not active)
        self.panel.update("internet_stop", enabled=active)
        if not active:
            self.panel.update("public_link", value="")
        if text is None:
            if active:
                return
            text = self.provider_note or ("Not on the internet." if on else "Start sharing first.")
        self.internet_state(text, level)

    def status(self, text: str, level: str = "info") -> None:
        self.panel.update("state", text=text, level=level)

    def refresh_terminals(self, update: bool = True) -> None:
        try:
            self.terms = [t for t in self.ctx.terminals.list() if t.get("running", True)]
        except tp.PermissionDenied:
            self.terms = []
            if update:
                self.status("Grant 'read_terminal_screen' in Plugin settings to list terminals.", "error")
            return
        except tp.PluginError as e:
            self.terms = []
            if update:
                self.status(f"This Termora does not support terminal sharing yet ({e}).", "error")
            return
        if update:
            options = [terminal_label(t) for t in self.terms] or ["(no open terminal)"]
            self.panel.update("terminal", options=options, value=options[0])

    def show_viewers(self) -> None:
        share = self.share
        viewers = share.list() if share else []
        items = [{"value": v.id, "label": v.label, "detail": f"{v.describe()} · {v.ip}", "checked": False}
                 for v in viewers]
        self.panel.update("viewers", items=items)
        on = bool(share and share.running)
        any_waiting = any(v.state == WAITING for v in viewers)
        for button, enabled in (("admit", on and any_waiting), ("allow_typing", on and bool(viewers)),
                                ("watch_only", on and bool(viewers)), ("remove", on and bool(viewers)),
                                ("revoke_all", on and any(v.typing for v in viewers))):
            self.panel.update(button, enabled=enabled)
        if on:
            watching = sum(1 for v in viewers if v.state != WAITING)
            typing = sum(1 for v in viewers if v.typing)
            waiting = sum(1 for v in viewers if v.state == WAITING)
            parts = [f"Sharing · {watching} watching"]
            if typing:
                parts.append(f"{typing} can type")
            if waiting:
                parts.append(f"{waiting} asking to watch")
            self.status(", ".join(parts) + f" (max {MAX_VIEWERS}).", "warning" if typing else "success")

    # -- share lifecycle ------------------------------------------------------------------------------------
    def start(self, values: dict) -> None:
        with self.lock:
            if self.share and self.share.running:
                return
            tid = terminal_id(values.get("terminal", ""))
            if tid is None:
                self.status("Open a terminal first, then press Refresh list.", "error")
                return
            try:
                port = int(str(values.get("port") or DEFAULT_PORT).strip())
                if not 1024 <= port <= 65535:
                    raise ValueError
            except ValueError:
                self.status("The port must be a number from 1024 to 65535.", "error")
                return
            host = bind_address(values.get("address") or self.address_options()[0])
            try:
                info = self.ctx.terminals.watch(tid, self.on_output, self.on_terminal_closed)
            except tp.PermissionDenied:
                self.status("Grant 'read_terminal_screen' in Plugin settings first.", "error")
                return
            except tp.PluginError as e:
                self.status(f"Cannot watch that terminal: {e}", "error")
                return
            self.tid = tid
            self.input_granted = False
            share = LiveShare(snapshot=lambda: self.ctx.terminals.watch(tid, self.on_output, self.on_terminal_closed),
                              write=lambda data: self.ctx.terminals.write(tid, data),
                              on_change=self.show_viewers, on_request=self.on_request,
                              auto_admit=values.get("admission") == AUTO, title=info.get("title", "Terminal"))
            share.size = {"cols": info.get("cols", 80), "rows": info.get("rows", 24)}
            try:
                url = share.start(host, port)
            except OSError as e:
                self._unwatch()
                self.status(f"Could not start the share on {host}:{port}: {e}", "error")
                return
            self.share = share
        self.panel.update("link", value=url)
        for element, enabled in (("start", False), ("stop", True), ("port", False)):
            self.panel.update(element, enabled=enabled)
        self.ctx.log.info(f"Sharing {info.get('title')} at {host} (port {share.server.server_address[1]})")
        self.show_viewers()
        self.show_internet()

    def stop(self, reason: str = "The host stopped sharing.", status: str = "Not sharing.") -> None:
        with self.lock:
            share, self.share = self.share, None
            self._end_tunnel()
            if share is not None:
                share.stop(reason)
            self._unwatch()
        self.panel.update("link", value="")
        for element, enabled in (("start", True), ("stop", False), ("port", True)):
            self.panel.update(element, enabled=enabled)
        self.show_viewers()
        self.show_internet()
        self.status(status, "info")

    # -- internet sharing -----------------------------------------------------------------------------------
    def start_internet(self, values: dict) -> None:
        with self.lock:
            share = self.share
            if not share or not share.running or self.internet_share is not None:
                return
            names = {p["name"]: p["key"] for p in self.providers}
            key = names.get(values.get("provider", ""))
            if key is None:
                self.internet_state(self.provider_note or INSTALL_HINT, "error")
                return
            minutes = DURATIONS.get(values.get("duration", ""), 60)
            try:
                port = share.start_public()
            except OSError as e:
                self.internet_state(f"Could not open the internet listener: {e}", "error")
                return
            self.internet_share = share
            self.internet_minutes = minutes
        self.panel.update("internet", enabled=False)
        self.internet_state("Confirm in Termora's window to put this share on the internet.", "info")
        reason = (f"Live Share: let people outside your network watch '{share.title}'. They still need the link "
                  f"and your OK to come in, and they start watch-only.")

        def run() -> None:          # Termora shows its own confirmation; keep streaming meanwhile
            try:
                self.ctx.tunnel.start(port, key, minutes, reason,
                                      on_state=lambda s, url, msg: self.on_tunnel_state(share, s, url, msg))
                if share is not self.internet_share:            # stopped while Termora was asking
                    self.ctx.tunnel.stop()
            except tp.UserDenied:
                self._internet_off(share, "Internet sharing was not turned on.", "info")
            except tp.PermissionDenied:
                self._internet_off(share, "Grant 'open_public_tunnel' in Plugin settings first.", "error")
            except tp.PluginError as e:
                self._internet_off(share, f"Could not share over the internet: {e}", "error")

        threading.Thread(target=run, daemon=True, name="live-share-tunnel").start()

    def on_tunnel_state(self, share: LiveShare, state: str, url: str, message: str) -> None:
        if share is not self.internet_share or share is not self.share:
            if state in ("starting", "running"):    # the share ended while Termora was asking: stop it
                try:
                    self.ctx.tunnel.stop()
                except tp.PluginError:
                    pass
            return
        if state == "starting":
            self.internet_state(message or "Connecting…", "info")
        elif state == "running":
            if not url.startswith("https://"):
                self.stop_internet(None, "The tunnel did not give an https link, so it was stopped.", "error")
                return
            share.public_url = f"{url.rstrip('/')}/s/{share.token}/"
            self.panel.update("public_link", value=share.public_url)
            self.panel.update("internet_stop", enabled=True)
            until = "when you stop sharing" + (" or at the time limit" if self.internet_minutes else "")
            self.internet_state(f"On the internet. Anyone with this link can ask to watch; you let each person "
                                f"in. It stops {until}.", "warning")
            self.ctx.log.info("Internet sharing is on")
        elif state in ("failed", "stopped"):
            level = "error" if state == "failed" else "info"
            self._internet_off(share, message or "Internet sharing stopped.", level)

    def _internet_off(self, share: LiveShare, text: str, level: str) -> None:
        with self.lock:
            if share is not self.internet_share:
                return
            self.internet_share = None
        share.stop_public("The host stopped sharing over the internet.")
        self.show_internet(text, level)

    def stop_internet(self, _values=None, text: str = "Internet sharing stopped.", level: str = "info") -> None:
        with self.lock:
            share = self.internet_share
            self._end_tunnel()
        if share is not None:
            share.stop_public("The host stopped sharing over the internet.")
        self.show_internet(text, level)

    def _end_tunnel(self) -> None:
        if self.internet_share is None:
            return
        self.internet_share = None
        try:
            self.ctx.tunnel.stop()
        except Exception:  # noqa: BLE001, S110 - Termora also stops it when the share or the plugin ends
            pass

    def _unwatch(self) -> None:
        tid, self.tid = self.tid, None
        if tid is None:
            return
        if self.input_granted:
            self.input_granted = False
            try:
                self.ctx.terminals.revoke_input(tid)
            except tp.PluginError:
                pass
        try:
            self.ctx.terminals.unwatch(tid)
        except tp.PluginError:
            pass

    # -- terminal events ------------------------------------------------------------------------------------
    def on_output(self, data: str, info: dict) -> None:
        share = self.share
        if share is not None:
            share.push_output(data, info)

    def on_terminal_closed(self) -> None:
        self.tid = None
        self.input_granted = False
        self.stop("The host closed the terminal.", "Stopped: the shared terminal was closed.")

    def on_request(self, viewers) -> None:
        """One notification per batch of people asking to watch (the server combines quick joins)."""
        if not viewers:
            return
        if len(viewers) == 1:
            v = viewers[0]
            text = f"{v.label} ({v.ip}) is asking to watch your terminal."
        else:
            names = ", ".join(f"{v.label} ({v.ip})" for v in viewers[:3])
            more = f" and {len(viewers) - 3} more" if len(viewers) > 3 else ""
            text = f"{len(viewers)} people are asking to watch your terminal: {names}{more}."
        try:
            self.ctx.notify("Live Share", text)
        except tp.PluginError:
            pass

    # -- viewer actions -------------------------------------------------------------------------------------
    def _selected(self, values: dict) -> list[str]:
        picked = values.get("viewers") or []
        if not picked:
            self.status("Tick a person in the list first.", "warning")
        return picked

    def admit(self, values: dict) -> None:
        if self.share:
            for vid in self._selected(values):
                self.share.admit(vid)

    def remove(self, values: dict) -> None:
        if self.share:
            for vid in self._selected(values):
                self.share.remove(vid)
            self._revoke_if_unused()

    def watch_only(self, values: dict) -> None:
        if self.share:
            for vid in self._selected(values):
                self.share.set_typing(vid, False)
            self._revoke_if_unused()

    def revoke_all(self, _values: dict) -> None:
        if self.share:
            self.share.stop_all_typing()
            self._revoke_if_unused()

    def allow_typing(self, values: dict) -> None:
        share, tid = self.share, self.tid
        picked = self._selected(values)
        if not share or not tid or not picked:
            return
        waiting = [v.name for v in share.list() if v.id in picked and v.state == WAITING]
        if waiting:
            self.status("Let " + ", ".join(waiting) + " in first.", "warning")
            return
        # Someone from the internet getting typing always goes through Termora's dialog again, even when
        # typing was already approved for this terminal (e.g. for a LAN viewer).
        from_internet = any(v.public for v in share.list() if v.id in picked)
        if self.input_granted and not from_internet:
            for vid in picked:
                share.set_typing(vid, True)
            return
        reask = self.input_granted

        def ask() -> None:        # Termora shows its own approval dialog; keep streaming meanwhile
            names = ", ".join(v.label for v in share.list() if v.id in picked)
            try:
                if reask:          # Termora only asks when the plugin does not hold typing already
                    self.input_granted = False
                    self.ctx.terminals.revoke_input(tid)
                self.ctx.terminals.request_input(tid, f"Live Share: let {names} type from their browser.")
            except tp.UserDenied:
                if reask:
                    share.stop_all_typing()
                self.status("Typing was not allowed. Everyone stays watch-only.", "warning")
                return
            except tp.PermissionDenied:
                self.status("Grant 'send_terminal_input' in Plugin settings to allow typing.", "error")
                return
            except tp.PluginError as e:
                self.status(f"Could not allow typing: {e}", "error")
                return
            if self.share is not share or self.tid != tid:
                return                            # the share ended while Termora was asking
            self.input_granted = True
            for vid in picked:
                share.set_typing(vid, True)

        threading.Thread(target=ask, daemon=True, name="live-share-input").start()

    def _revoke_if_unused(self) -> None:
        if self.input_granted and self.share and not self.share.anyone_typing() and self.tid:
            self.input_granted = False
            try:
                self.ctx.terminals.revoke_input(self.tid)
            except tp.PluginError:
                pass


def activate(ctx):
    plugin = LiveSharePlugin(ctx)
    panel = plugin.panel
    handlers = {"refresh": lambda v: (plugin.refresh_terminals(), plugin.refresh_providers()),
                "start": plugin.start, "internet": plugin.start_internet, "internet_stop": plugin.stop_internet,
                "stop": lambda v: plugin.stop(), "admit": plugin.admit, "remove": plugin.remove,
                "allow_typing": plugin.allow_typing, "watch_only": plugin.watch_only,
                "revoke_all": plugin.revoke_all}
    for element, fn in handlers.items():
        panel.on(element)(fn)
    ctx.on_shutdown(lambda: plugin.stop("The host stopped sharing."))
    plugin.render()
    return plugin
