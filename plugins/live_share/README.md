# Live Share Terminal (Termora plugin)

Let a friend watch one of your Termora terminals from a web browser, on the same network or over the internet,
like Google Docs for a terminal. Everyone is **watch-only**. You can let one person type, take it back, remove people, or stop
the share at any time.

## What you need

- Termora with the **terminal plugin API** (permissions `read_terminal_screen`, `send_terminal_input` and,
  from 1.2.0, `open_public_tunnel`). Older Termora builds refuse to install this plugin ("Unknown
  permission(s)") until that change is in. The host-side change is `termora-terminal-plugin-api.patch`,
  shipped next to this zip.
- Your friend needs only a modern browser (Chrome, Firefox, Edge, Safari). On the same Wi-Fi or LAN, no
  outside service is used.
- For **Share over the internet** only: one of the tunnel programs that Termora's LAN Share uses, installed
  on your PC: Cloudflare quick tunnel (`winget install Cloudflare.cloudflared`, no account) or ngrok with your
  free authtoken (or LocalXpose).

## Install

1. Termora → **Settings → Plugins → Install from ZIP…** → pick `termora_live_share.zip`.
2. Review the permissions and grant them:
   - `register_sidebar` – the Live Share panel
   - `read_terminal_screen` – stream the terminal you choose
   - `send_terminal_input` – only used when you allow someone to type
   - `access_network` – the small web server for viewers
   - `show_notifications` – tells you when someone asks to watch (optional)
   - `open_public_tunnel` – only used when you press **Share over the internet** (optional)
3. Enable the plugin. **Live Share** appears under PLUGINS in the sidebar.

## Update

- **From 1.2.1 to 1.2.2:** the Port field stays narrow. Install from ZIP again. The panel layout itself
  comes from Termora: replace `app/ui/components/plugins/declarative.py`, `app/plugins/ui_protocol.py`,
  `app/plugins/host/sdk.py` and `app/ui/themes/theme.py`, then fully close and reopen Termora. If you run
  the installed Termora.exe, rebuild it (or run Termora from source) so it uses the new files. You can tell
  the new layout is active when the link fields have a **Copy** button beside them.
- **From 1.2.0 to 1.2.1:** a tidier panel (fields no longer squashed, Copy buttons for the links). Replace
  Termora's `app/ui/components/plugins/declarative.py`, `app/plugins/ui_protocol.py` and
  `app/plugins/host/sdk.py` (or apply the new patch), restart Termora, then Install from ZIP again.
- **From 1.1.0 to 1.2.0:** first update Termora with the new `termora-terminal-plugin-api.patch` (it adds
  `open_public_tunnel`), restart Termora, then Settings → Plugins → **Install from ZIP…** and pick this zip.
  Grant the new `open_public_tunnel` permission in Plugin settings if you want internet sharing.
- **From 1.0.0 to 1.1.0:** only the viewer page changed; Install from ZIP again.

## Use

1. Open the terminal you want to share, then open **Live Share** and press **Refresh list**.
2. Pick the terminal. "Share on" defaults to your LAN address (not all networks).
3. Press **Start sharing** and send the link to your friend (press **Copy** beside "Link to send").
4. Your friend types a name and presses **Ask to join**. They appear in the list as "asking to watch".
   Tick them and press **Let in**. (Choose "Let people with the link watch at once" to skip this step.)
5. To let someone type: tick them and press **Allow typing**. Termora asks you once to approve typing into
   that terminal. **Watch only** or **Stop all typing** ends it. **Remove** kicks a person.
6. **Stop sharing** ends everything and the link stops working. Closing the terminal, disabling the plugin
   or closing Termora also ends the share.

The viewer page fills the browser window and scales the text so the whole terminal fits (it keeps your exact
columns and rows). Viewers can use − / + for bigger or smaller text, **Fit** to go back, and full screen. On a
phone, viewers who may type get an extra key row (Esc, Tab, Ctrl+C, arrows, Enter).

### Share over the internet (1.2.0)

For a friend who is not on your network. It is off until you turn it on, for one share at a time.

1. Start sharing as above.
2. Under **Share over the internet**, pick the tunnel program and a time limit (1 hour by default), then press
   **Share over the internet**.
3. Termora asks you to confirm and names the provider. After you confirm, the **Internet link to send** box
   shows an `https://…` link. Send that one.
4. People who come in from the internet are listed as "internet" and **always wait** for you to press
   **Let in**, even if you chose to let people watch at once. They start watch-only like everyone else.
5. **Stop internet sharing**, **Stop sharing**, the time limit, turning the plugin off or closing Termora
   all end it, and the internet viewers are removed.

With ngrok's free plan your friend first sees ngrok's "You are about to visit" page: they press **Visit Site**
once. ngrok's free plan also runs only one tunnel at a time, so it cannot run beside LAN Share's ngrok tunnel.

While a terminal is shared, Termora shows "● Shared with Live Share Terminal" in that terminal's header.

## Safety

- A new random link (128-bit token) for every share; it dies when the share stops.
- Listens only on the address you choose (LAN address by default; never 0.0.0.0 unless you pick it).
- People wait until you let them in (default), and see nothing of the terminal before that.
- Typing needs two yeses: yours in the panel for that person, and Termora's approval for that terminal.
  Anything a person types runs **as you**, so only allow people you trust.
- Each viewer has a private key, so one viewer cannot type as another.
- At most 8 viewers. Input is size and rate limited. Viewer pages use a strict Content-Security-Policy.
- Plain HTTP: anyone on the same network who sees the link can ask to watch (and could read the stream if
  they can sniff your network). Use it on networks you trust.
- Internet sharing: off by default; Termora confirms each start and names the provider, whose servers carry
  the traffic (https between your friend and the provider). The internet link still needs the secret token and
  your **Let in**. It has its own listener on 127.0.0.1, so your LAN setting does not change. Termora stops
  the tunnel at the time limit, and when the share or the plugin stops.

## Files

- `plugin.py` – panel and flow
- `live_share_server.py` – the web server (Python standard library only)
- `web/` – the browser viewer (`viewer.html/js/css`) and xterm.js 5.5.0 (MIT, see `THIRD_PARTY_NOTICES.md`)
- `tests/` – pytest tests with a fake Termora: `python -m pytest tests` (from this folder)

## Version history

* **1.2.3**: explains each sensitive permission (`permission_details`). Published in the Termora Plugin Store.
* **1.2.2**: previous release (Free_Plugins ZIP).
