# Plugin developer guide

This guide covers building a Termora plugin that can be published in the Plugin Store. The full API reference
(UI elements, terminals, tunnels, hooks) is in [PLUGINS.md](PLUGINS.md#3-writing-a-plugin). Publishing is
described in [PLUGIN_PUBLISHING_GUIDE.md](PLUGIN_PUBLISHING_GUIDE.md).

## How a plugin runs

* Your code runs in its **own process** (`termora-plugin-host`), never inside Termora.
* It talks to Termora only through the `termora_plugin` module (JSON-RPC underneath). Every call is checked
  against the permissions the user granted.
* It never receives passwords, private keys, key paths, API keys or tokens. SSH commands run through Termora's
  SSH service, and the user approves every run.
* UI is **declarative**: you send a description (`tp.ui.column(...)`) and Termora draws it with its own widgets.
* On Linux with bubblewrap your plugin runs **sandboxed**: it sees only its folder, its data folder (`ctx.data_dir`),
  `/tmp` and the folders the user granted, and has no network unless `access_network` was granted. Write
  plugins that work there: keep state in `ctx.data_dir`, don't read the home folder.

## Folder layout

```
my-plugin/
  termora-plugin.json      manifest (required, at the root)
  plugin.py                entry file with activate(ctx)
  README.md                optional
  vendor/…                 optional pure-Python dependencies
```

## Manifest

```json
{
  "id": "com.example.uptime",
  "name": "Uptime",
  "version": "1.0.0",
  "api_version": 1,
  "entry": "plugin.py",
  "author": "Your Name",
  "homepage": "https://github.com/you/termora-uptime",
  "description": "Shows the uptime of your servers.",
  "permissions": ["read_servers", "execute_command", "register_sidebar", "register_settings"],
  "permission_details": {
    "execute_command": {"reason": "Runs `uptime` on the servers you select."}
  },
  "hooks": [],
  "contributes": {
    "sidebar_panels": [{"id": "main", "title": "Uptime", "icon": "clock"}],
    "settings_page": {"title": "Uptime", "fields": [
      {"key": "timeout", "type": "number", "label": "Timeout (s)", "default": 30, "min": 5, "max": 600}
    ]}
  }
}
```

### Permissions

| Permission | Sensitive | Notes |
|---|---|---|
| `read_servers` | | allow-listed server fields, server hooks |
| `execute_command` | ✓ | `ctx.ssh.run_many`, approved by the user each time |
| `read_terminal_output` | ✓ | terminal hooks |
| `read_terminal_screen` | ✓ | watch shared terminals |
| `send_terminal_input` | ✓ | type into approved terminals |
| `open_public_tunnel` | ✓ | expose a local port (in the Linux sandbox: the Unix socket at `ctx.tunnel.socket_path()`, no network) through the user's tunnel program |
| `access_sftp` | ✓ | list remote folders |
| `access_network` | ✓ | open connections (list hosts in `permission_details.access_network.hosts`) |
| `access_filesystem` | ✓ | **requires** `permission_details.access_filesystem.paths` |
| `show_notifications`, `register_menu`, `register_sidebar`, `register_settings` | | UI contributions |

Every sensitive permission needs a `reason` in `permission_details` for the registry. Users see it in the
permission review.

`access_filesystem` paths start with `$HOME/<subfolder>`, `$DOCUMENTS`, `$DOWNLOADS`, `$DESKTOP` or
`$PICTURES`, with `"access": "read"` or `"read_write"`:

```json
"permission_details": {"access_filesystem": {"reason": "Saves reports",
  "paths": [{"path": "$DOCUMENTS/Uptime Reports", "access": "read_write"}]}}
```

In the Linux sandbox exactly these folders are mounted. On Windows the request is shown to the user, but the OS
does not enforce it.

`register_settings`: plugins that declare it show their settings page only after it is granted. Plugins that
don't declare it keep the plugin API 1 behaviour (the page is always shown). The registry requires it for new
plugins that have a settings page.

## Entry file

```python
import termora_plugin as tp

def activate(ctx: tp.PluginContext):
    panel = ctx.panel("main")
    panel.render(tp.ui.column(
        tp.ui.heading("Uptime"),
        tp.ui.checklist("servers", [{"value": str(s["id"]), "label": s["name"]} for s in ctx.servers.list()]),
        tp.ui.button("run", "Run", style="primary"),
        tp.ui.outputs("out"),
    ))

    @panel.on("run")
    def run(values):
        try:
            job = ctx.ssh.run_many([int(v) for v in values["servers"]], "uptime",
                                   timeout=ctx.settings.get("timeout", 30))
        except tp.UserDenied:
            return
        job.on_update(lambda u: panel.update("out", tabs=[{"id": str(u["server_id"]), "title": str(u["server_id"]),
                                                           "text": u.get("output", ""), "status": u["status"]}]))
```

`activate()` must return within 20 seconds. Exceptions are logged and never crash Termora.

## The example: Broadcast Command

`resources/plugins/broadcast_command/` is a complete plugin: it selects several servers, runs one approved command
on each, shows separate output tabs with success or failure, supports cancellation, and has a settings page and a
server context-menu entry. It contains no credentials. Copy it as a starting point.

## Testing

1. Settings → Plugins → **Install from ZIP…** (or install the folder again to update it).
2. Grant permissions, **Enable**, and watch **Plugin log**.
3. Plugin Store → Developer → **Manifest validator** runs the same checks the store and the registry run, plus
   an advisory scan.

## Building the release ZIP

Zip the plugin so the manifest is at the root of the ZIP (or inside one top-level folder). Leave out
`__pycache__` and `.pyc` files. For a reproducible ZIP (same SHA-256 every time) use:

```bash
python scripts/build_plugin_package.py path/to/my-plugin --name my-plugin --out dist/plugins
```

## Rules

* Never ask for or store passwords, private keys or tokens. Never read Termora's data folder or credential store.
* Source code only: no compiled binaries, no obfuscation, no `exec` of downloaded code.
* Request only what you need. Each new permission in an update has to be approved by users again.
