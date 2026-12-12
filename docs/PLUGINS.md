# Termora plugins

Plugins add features to Termora — for example the bundled **Broadcast Command** plugin, which runs one command
on several servers. This guide covers using plugins, the security model, and writing your own.

---

## 1. Using plugins

**Settings → Plugins**

| Tab / button | |
|---|---|
| **Installed** | every installed plugin: state (running, stopped, crashed, failed, disabled), details, version, permissions, its settings page, the plugin log, Enable/Disable, Restart, Uninstall |
| **Discover** | plugins shipped with Termora (install / update). Online plugins: sidebar → **Plugin Store** (see [PLUGIN_STORE.md](PLUGIN_STORE.md)) |
| **Install from ZIP…** | install a plugin you downloaded (a `.zip` with `termora-plugin.json`) |
| **Open plugins folder** | `%LOCALAPPDATA%\Termora\plugins` (Linux: `~/.local/share/termora/plugins`) |

A newly installed plugin is **disabled and has no permissions**. Review the requested permissions, tick the ones
you accept, **Save permissions**, then **Enable**. Changing permissions restarts the plugin.

Where plugins appear:

* a **PLUGINS** section in the sidebar (plugin panels),
* the **Plugins** button (grid icon) in the sidebar footer (plugin menu items, *Manage plugins…*),
* the right-click menus of servers (Server Manager) and terminals,
* notifications, and the plugin's own settings page in Settings → Plugins.

### Broadcast Command

Sidebar → **Broadcast**: tick servers (or right-click a server → *Add to Broadcast*), type a single-line command,
**Run on selected servers**. Termora shows the command and all servers and asks you to approve; dangerous
commands are flagged and need an extra tick. Each server gets an output tab (✓ succeeded, ✗ failed,
■ cancelled) with exit code and output; **Cancel** stops a running broadcast. Settings: timeout per server,
notification when done.

---

## 2. Security model

| Layer | What it does |
|---|---|
| **Process isolation** | every plugin runs in its own process (`termora-plugin-host`). Plugin code is never loaded into Termora. A crashing or hanging plugin cannot freeze Termora; it is restarted with back-off (2 s, 5 s, 15 s) and marked *failed* after 3 crashes in 5 minutes. |
| **Authenticated IPC** | JSON-RPC 2.0 over a loopback socket (127.0.0.1, random port). Per launch Termora creates a 256-bit token, passes it in the child's environment (never the command line), accepts exactly one connection whose first message carries the token (constant-time comparison) and closes the listener. Messages are length-prefixed, max 4 MiB; every request has a timeout. |
| **Permissions** | checked in Termora for every call. Nothing is granted by default; a plugin can only be granted permissions its manifest requests. |
| **No secrets** | plugins never receive passwords, private keys, key paths, extra ssh options, API keys or credential-store contents. Server data is an allow-list: id, name, host, port, username, group, favourite, description, auth type, last connection. The plugin process gets a scrubbed environment (no `*_API_KEY`, `SSH_ASKPASS`, `OSM_*`; the launch token is removed). |
| **Commands** | only through Termora's existing SSH service (same credentials handling and host-key checks). Every `ssh.run_many` shows the exact command and all servers in a Termora dialog; risky commands (`security/command_approval.py`) are flagged, dangerous ones need an extra confirmation. Multi-line commands are refused. One pending approval per plugin; every approved command is written to the activity log. |
| **Declarative UI** | plugins send JSON descriptions (validated: element types, ids, depth ≤ 6, ≤ 400 elements, text limits); Termora renders them with its own widgets. Plugins never get Qt objects. |
| **Limits** | 300 messages/second per plugin (excess dropped and logged), 200 settings keys of ≤ 64 KB, log capped per plugin, ZIPs ≤ 20 MB / 500 files, no symlinks, no paths outside the plugin folder. |
| **OS restrictions** | *Windows*: a Job Object per plugin — killed with Termora, **cannot start other programs**, 512 MB memory cap, no clipboard access, no desktop switching, no system-parameter or display changes, no global atoms or other processes' window handles. *Linux*: 1 GB address-space limit, no core dumps, `PR_SET_NO_NEW_PRIVS`, killed when Termora dies. |
| **Defence in depth** | inside the plugin process an import blocker refuses `keyring`, `app.security`, `app.core`, `app.services` and other Termora internals, and without `access_network` the socket module refuses every connection except the one to Termora. |

### Honest limits

Process isolation is **not a complete sandbox**. A plugin runs as your OS user: it can read files your account
can read, and the in-process guards (import blocker, network guard) are cooperative — native code (`ctypes`)
can bypass them. On Linux a plugin can start other programs. Termora's real protection is that it never gives
secrets to plugins and checks every action they request through it. **Only install plugins you trust.**

### Permissions

| Permission | Allows |
|---|---|
| `read_servers` | list saved servers (allow-listed fields); server events (`on_server_connect`, `on_server_disconnect`, `on_server_select`) |
| `execute_command` | run commands on servers through Termora — **each run is approved by you** |
| `read_terminal_output` | terminal events: `on_terminal_open`, `on_command_run` (typed commands, with obvious secrets masked — best effort) |
| `read_terminal_screen` | watch an open terminal live: the current screen plus everything it prints (prompts, file contents, anything typed that echoes). A pane being watched shows **● Shared with <plugin>** in its header, and the start is written to the activity log |
| `send_terminal_input` | type into a watched terminal — **you approve each terminal first** (Termora dialog); the pane header then says *can type*. Taken back when the plugin calls `revoke_input`, stops watching, is stopped or the pane closes |
| `open_public_tunnel` | put something the plugin serves on `127.0.0.1` on the internet through your tunnel program (ngrok, Cloudflare quick tunnel or LocalXpose, the same ones LAN Share uses) — **you confirm every start** in a Termora dialog that names the provider. One tunnel per plugin; it stops at the time limit you approved, when the plugin stops and when Termora closes |
| `access_sftp` | list directories on servers through Termora's SFTP |
| `access_network` | let the plugin process open network connections |
| `show_notifications` | show notifications in Termora |
| `register_menu` | menu items, context-menu entries, commands |
| `register_sidebar` | sidebar panels |
| `access_filesystem` | the folders listed in `permission_details.access_filesystem.paths` (`$HOME/<sub>`, `$DOCUMENTS`, `$DOWNLOADS`, `$DESKTOP`, `$PICTURES`; `read` or `read_write`). Enforced by the Linux bubblewrap sandbox; shown but not enforced on Windows |
| `register_settings` | a settings page. Plugins that request it show their page only once it is granted; older plugins without it keep their page |

Optional `permission_details` in the manifest give a `reason` per permission (shown in the permission review;
required by the registry for sensitive permissions), `paths` for `access_filesystem` and `hosts` for
`access_network`. See [PLUGIN_DEVELOPER_GUIDE.md](PLUGIN_DEVELOPER_GUIDE.md) and
[PLUGIN_SECURITY.md](PLUGIN_SECURITY.md) (OS sandbox: bubblewrap on Linux; Windows has a Job Object only).

---

## 3. Writing a plugin

A plugin is a folder (or a ZIP of it) with a manifest and a Python entry file:

```
my-plugin/
  termora-plugin.json
  plugin.py
```

### Manifest (`termora-plugin.json`)

```json
{
  "id": "com.example.uptime",
  "name": "Uptime",
  "version": "1.0.0",
  "api_version": 1,
  "entry": "plugin.py",
  "author": "You",
  "description": "Shows the uptime of a server.",
  "homepage": "https://example.com",
  "permissions": ["read_servers", "execute_command", "register_menu", "register_sidebar", "show_notifications"],
  "hooks": ["on_server_select"],
  "contributes": {
    "commands": [{"id": "uptime", "title": "Show uptime"}],
    "menu_items": [{"id": "uptime_menu", "title": "Uptime of all servers", "command": "uptime"}],
    "context_menus": [{"id": "uptime_ctx", "title": "Show uptime", "command": "uptime", "context": "server"}],
    "sidebar_panels": [{"id": "main", "title": "Uptime", "icon": "clock"}],
    "settings_page": {"title": "Uptime", "fields": [
      {"key": "timeout", "type": "number", "label": "Timeout (s)", "default": 30, "min": 5, "max": 600},
      {"key": "notify", "type": "bool", "label": "Notify when done", "default": true}
    ]}
  }
}
```

Rules: `id` is reverse-DNS lowercase; `version` is semantic; `api_version` must be `1`; `entry` is a relative `.py`
path. Contributions need the matching permission (`register_menu` / `register_sidebar`); menu and context-menu
entries must reference a declared command; `context` is `server` or `terminal`; at most 3 sidebar panels; icons are
names from Termora's icon set (e.g. `grid`, `users`, `clock`, `server`, `terminal`). Settings field types: `text`,
`number`, `bool`, `select` (with `options`).

### Entry file

```python
import termora_plugin as tp

def activate(ctx: tp.PluginContext):
    panel = ctx.panel("main")
    panel.render(tp.ui.column(
        tp.ui.heading("Uptime"),
        tp.ui.checklist("servers", [{"value": str(s["id"]), "label": s["name"]} for s in ctx.servers.list()]),
        tp.ui.button("run", "Run", style="primary"),
        tp.ui.status("status"),
        tp.ui.outputs("out"),
    ))

    @panel.on("run")
    def run(values):                     # values = current input values of the panel
        ids = [int(v) for v in values["servers"]]
        try:
            job = ctx.ssh.run_many(ids, "uptime", timeout=ctx.settings.get("timeout", 30))
        except tp.UserDenied:
            panel.update("status", text="Not approved", level="warning")
            return
        @job.on_update
        def update(u):                   # one dict per server and state change
            panel.update("status", text=f"{u['server_id']}: {u['status']}", level="info")

    @ctx.on("on_server_select")
    def selected(payload):
        ctx.log.info("selected " + payload["server"]["name"])

    @ctx.command("uptime")
    def from_menu(context):              # {"source": "menu" | "server" | "terminal", "server": {...}?}
        ctx.notify("Uptime", "started")
```

### API reference (`termora_plugin`)

| Call | Permission | |
|---|---|---|
| `ctx.servers.list()` / `ctx.servers.get(id)` | read_servers | allow-listed server dicts |
| `ctx.ssh.run_many(ids, command, timeout=120)` → `SshJob` | execute_command | user approval; `job.on_update(fn)`, `job.cancel()`; updates: `server_id`, `status` (`queued`, `running`, `ok`, `failed`, `cancelled`), `exit_code`, `output`, `error` |
| `ctx.sftp.list_dir(server_id, path)` | access_sftp | `[{name, size, is_dir, modified}]` |
| `ctx.notify(title, message, level)` | show_notifications | level: info, success, warning, error |
| `ctx.panel(id).render(spec)` / `.update(element, **props)` / `@panel.on(element, event)` | register_sidebar | declarative UI |
| `ctx.add_menu_item`, `ctx.add_context_menu`, `ctx.register_command`, `ctx.add_sidebar_panel` | register_menu / register_sidebar | runtime contributions (validated like the manifest) |
| `@ctx.on(hook)` | see hooks | `on_server_connect`, `on_server_disconnect`, `on_terminal_open`, `on_command_run`, `on_server_select` — only delivered when declared in `hooks` and permitted |
| `ctx.terminals.list()` | read_terminal_screen | open terminals: `[{id, title, kind ("local" or "ssh"), cols, rows, running, server?}]` (`server` only with read_servers) |
| `ctx.terminals.watch(id, on_output, on_closed=None)` | read_terminal_screen | returns the info plus `snapshot` (the screen and recent scrollback as ANSI text) and `seq`; then `on_output(data, {cols, rows, seq})` for every later chunk (batched ~30 ms, chunks with `seq` above the snapshot's came after it) and `on_closed()` when the pane closes. Calling it again gives a fresh snapshot |
| `ctx.terminals.unwatch(id)` | read_terminal_screen | stop watching (also drops typing) |
| `ctx.terminals.request_input(id, reason)` / `.revoke_input(id)` | send_terminal_input | ask the user to allow typing (raises `tp.UserDenied` on no) / give it back |
| `ctx.terminals.write(id, text)` | send_terminal_input | type text (≤ 8000 characters, `\r` for Enter); ignored and logged unless the user allowed typing for that pane |
| `ctx.tunnel.providers()` | open_public_tunnel | installed tunnel programs: `[{key, name, note}]` (empty when none is installed) |
| `ctx.tunnel.socket_path()` | open_public_tunnel | where to serve when the plugin runs in the Linux sandbox without `access_network` (it has no network there, so Termora cannot reach a TCP port it opens): listen with an `AF_UNIX` stream socket on this path, then call `start()` without a port. Returns `""` everywhere else: listen on `127.0.0.1` and pass the port |
| `ctx.tunnel.start(port=None, provider, minutes=60, reason, on_state=None)` | open_public_tunnel | asks the user, then starts (raises `tp.UserDenied` on no). `port` 1024–65535 on 127.0.0.1 (must be a port the plugin's own process listens on), or `None` to share the socket at `socket_path()`; the wrong one for the plugin's sandbox is refused with a clear error. `minutes` 30, 60, 240 or 0 (until stopped). `on_state(state, url, message)` runs for `starting`, `running` (url = the public https link), `failed` and `stopped`. Blocks while the user decides, so call it from a thread |
| `ctx.tunnel.stop()` | open_public_tunnel | stop the plugin's tunnel (returns whether one was running) |
| `@ctx.command(id)` | — | handler for a declared command |
| `ctx.settings.get(key, default)` / `.set(key, value)`, `@ctx.on_settings_changed` | — | the plugin's own settings |
| `ctx.log.debug/info/warning/error(msg)` | — | shown in Settings → Plugins → Plugin log (`print` output is captured too) |
| `@ctx.on_shutdown` | — | called before the process is stopped (2 s budget) |
| `ctx.data_dir` | — | a folder the plugin may write to |

Errors: `tp.PermissionDenied`, `tp.UserDenied`, `tp.PluginError`.

**UI elements** (`tp.ui`): `column`, `row`, `heading`, `text`, `button(id, label, style, enabled)`,
`input(id, label, value, placeholder)`, `textarea(id, …, rows, monospace)`, `checklist(id, items)` (items:
`value`, `label`, `checked`, `detail`), `select(id, options, value)`, `status(id, text, level)`,
`outputs(id, tabs)` (tabs: `id`, `title`, `text`, `status`), `divider()`. Events: `click` (buttons), `submit`
(Enter in an input), `change` (checklist, select).

Layout: a long panel scrolls; inputs, selects and checklists take their height from the font, so text is never cut
off at 125%/150% display scaling or with a larger font. In a `row` that holds fields, the fields share the width and
a button beside them keeps its own size. `input(..., size="short")` keeps a field for a few characters (a port, a
count) narrow. `input(..., readonly=True, copy=True)` makes a field the user can select but not edit, with a
**Copy** button (Termora copies it). Older Termora ignores these options; to stay compatible with it, add them to
the node (`{**ui.input("port", "Port"), "size": "short"}`) instead of passing them as arguments.

**Available modules.** Plugins run on Python 3.12. In the packaged Termora the plugin host bundles these standard
library modules: json, re, time, datetime, threading, textwrap, collections, dataclasses, typing, itertools,
functools, math, random, statistics, string, pathlib, csv, base64, hashlib, hmac, uuid, decimal, fractions,
html, urllib, http.client, ssl, socket, shlex, difflib, pprint, zipfile, gzip, io, struct, enum, contextlib,
queue, logging, traceback, importlib, ipaddress, calendar, zoneinfo, secrets. Third-party packages can be shipped
inside the plugin folder (pure Python). On Windows a plugin cannot start other programs (Job Object).

### Packaging and testing

Zip the folder (the manifest at the root, or one top-level folder containing it) and install it with
*Install from ZIP…*. During development, install the folder again to update it (versions may not go down).
Watch Settings → Plugins → Plugin log for errors; `activate()` must finish within 20 seconds.

---

## 4. Architecture (for Termora developers)

```
app/plugins/
  manifest.py      PluginManifestValidator: manifest + contribution schema, ZIP inspection (no extraction)
  registry.py      PluginRegistry, PluginPermissionManager, PluginLogger (SQLite, migration v10)
  lifecycle.py     PluginLifecycleManager: staged install / upgrade / uninstall, bundled discovery
  process_host.py  PluginProcessHost: launch, scrubbed environment, Job Object / rlimits
  rpc.py           PluginCommunication: framing, JSON-RPC peer, token check (no Qt; shared with the host)
  runtime.py       PluginRuntime(Manager): handshake, initialize, stop, crash detection + back-off
  api.py           PluginAPI: Core API with permission checks, approval, SSH jobs, UI validation, limits
  hooks.py         PluginHookDispatcher: EventBus → permitted plugins (sanitized, redacted)
  ui_protocol.py   declarative UI validation
  manager.py       PluginManager facade used by MainWindow and Settings
  host/runtime.py  the plugin process: connect, authenticate, guards, load plugin, dispatch
  host/sdk.py      the termora_plugin module plugins import
plugin_host_main.py          entry point → termora-plugin-host(.exe)
app/ui/components/plugins/   approval dialog, declarative renderer, Settings → Plugins
app/ui/pages/plugin_panel_page.py
resources/plugins/broadcast_command/
```

Terminal sharing: `app/terminal/share_registry.py` (TerminalRegistry on `ctx.terminals`: ids for open panes, output
signal, ANSI snapshot of the pyte screen); `PluginAPI` keeps per-plugin watches, batches output into
`terminal.output` notifications, and takes `terminal.write` notifications only after the input approval.

Internet sharing for plugins: `tunnel.*` in `app/plugins/api.py` reuses `app/services/public_tunnel.py` (the LAN Share
tunnel runner). The confirmation is `TunnelApprovalDialog`; the host keeps the timer and stops the tunnel itself, so a
plugin cannot keep it running past the limit or after it stops. In the Linux sandbox without `access_network`
the tunnel program points at `app/plugins/tunnel_forwarder.py` (127.0.0.1 → the plugin's Unix socket) instead
of a plugin port; see [PLUGIN_SECURITY.md](PLUGIN_SECURITY.md).

Serving both ways (example):

```python
import socket, threading
path = ctx.tunnel.socket_path()
if path:                                   # Linux sandbox, no network: Unix socket
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    port = None
else:                                      # elsewhere: a port on 127.0.0.1
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
srv.listen()
threading.Thread(target=serve, args=(srv,), daemon=True).start()
ctx.tunnel.start(port, minutes=60, reason="Share my page")
```

Hook sources (EventBus): `server_connected` / `server_disconnected` (terminal SSH session start / end),
`terminal_opened`, `command_run` (terminal Enter), `server_selected` (Server Manager).

Database (migration v10, reversible): `plugins`, `plugin_permissions`, `plugin_settings`, `plugin_logs`.
Plugin Store (migration v11): see [PLUGIN_SYSTEM.md](PLUGIN_SYSTEM.md).

Tests: `tests/plugins/` (real plugin processes; SSH execution stubbed). The packaged build runs
`Termora --self-test-plugins` (bundled Broadcast plugin through the frozen host).
