
# Termora Plugin Master Prompt

One copy-and-paste prompt that lets any AI coding assistant (Claude, ChatGPT, DeepSeek, Gemini and others) build a complete, installable plugin for **Termora SSH Manager**, without access to the Termora source code.

You describe the plugin in a few lines. The AI writes the manifest, the code, a user README and the tests, all of them built to the real **Termora Plugin API v1** and its security rules.

> **The full prompt is at the end of this file**, in the section [The prompt](#the-prompt). Copy everything inside that code block.

---

## What's in the prompt


| Part                        | What it does                                                                                                                                                              |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Part 1 — What I want**   | The only part you fill in: plugin name, what it does, where it appears, its settings.                                                                                     |
| **Part 2 — Your job**      | Tells the AI to make sensible choices instead of asking questions, flag what the API can't do, and use as few permissions as possible.                                    |
| **Part 3 — The API**       | The exact facts of Plugin API v1: process model, manifest format, permissions, `termora_plugin` module, declarative UI, install rules and limits.                         |
| **Part 4 — Rules**         | Security rules (no `subprocess`/`eval`, quoted single-line commands, HTTPS only, files only in `ctx.data_dir`) and code-quality rules. Includes a compact example plugin. |
| **Part 5 — Tests**         | Requires pytest tests built on `fake_termora.py`, a fake host that checks the manifest, permissions and UI the way Termora does.                                          |
| **Part 6 — Self-check**    | A checklist the AI runs through before it answers.                                                                                                                        |
| **Part 7 — Answer format** | The exact layout of the answer: assumptions, every file in full, how to test, how to install, why each permission is needed.                                              |
| **The fake**                | `fake_termora.py`, which the AI copies unchanged into `tests/`.                                                                                                           |

---

## How to use it

### 1. Fill in Part 1

Copy the prompt from [The prompt](#the-prompt) (or open `MASTER_PROMPT.txt`) and replace the `<...>` placeholders at the top. For example:

```text
Plugin name: Disk Space Check
What it should do: Show free disk space on the servers I pick, and warn when a disk is fuller than a limit.
Where it should appear: sidebar panel
Settings the user can change: warning threshold in percent
Anything else: keep it simple
```

You can write as much detail as you like. Where you're not sure, write `you decide`.

### 2. Send the whole prompt to an AI

Paste the **whole file** (Parts 1 to 7 and the fake) as one message. Don't cut parts out, because the AI has no other way to learn the API.

### 3. Save the files it returns

Create the folders exactly as the answer lists them:

```text
my_plugin/              ← this folder is what gets zipped and installed
  termora-plugin.json
  plugin.py
  README.md
tests/
  conftest.py
  fake_termora.py
  test_plugin.py
```

### 4. Run the tests

From the folder that contains `tests/`:

```bash
python -m pip install pytest
python -m pytest -q
```

If a test fails, paste the error back to the AI and ask it to fix the plugin. Don't edit `fake_termora.py`, because it mirrors Termora's real checks.

### 5. Zip the plugin folder

Windows PowerShell:

```powershell
Compress-Archive -Path my_plugin\* -DestinationPath my_plugin.zip
```

Linux:

```bash
cd my_plugin && zip -r ../my_plugin.zip .
```

Zip only the plugin folder, not `tests/`.

### 6. Install it in Termora

1. **Settings → Plugins → Install from ZIP…** and choose the ZIP.
2. Tick the permissions the plugin asks for, then **Save permissions**.
3. Click **Enable**.
4. Open the plugin where it says it appears, for example the **PLUGINS** section of the sidebar or a right-click menu.

If something goes wrong, check **Settings → Plugins → (your plugin) → Plugin log**.

---

## Good requests vs. impossible ones

The prompt makes the AI say so plainly when a request goes beyond the API, and build the closest thing instead.

**Works well**

- Sidebar tools that run a command on chosen servers after you approve it (disk space, uptime, service status, log tail).
- Right-click actions on a server or terminal.
- Listing remote folders through SFTP.
- Reacting to hooks such as a server connecting or a command being typed.
- Calling an HTTPS API (needs `access_network`).
- Small games and utilities in a sidebar panel.

**Not possible with API v1**

- Reading passwords, private keys or API keys.
- Running programs on your own computer.
- Uploading, downloading or reading file contents over SFTP (only listing works).
- Reading a terminal's screen output (hooks give you the typed command only).
- Running commands automatically without asking, because every `ssh.run_many` call shows an approval dialog.
- Custom Qt widgets or CSS. Panels use Termora's declarative UI only.

---

## Permissions at a glance


| Permission             | Unlocks                                                                           |
| ------------------------ | ----------------------------------------------------------------------------------- |
| `read_servers`         | Server list, server hooks, the server in a command's context                      |
| `execute_command`      | `ctx.ssh.run_many(...)`, always behind an approval dialog                         |
| `read_terminal_output` | `on_terminal_open` and `on_command_run` hooks (typed commands, not screen output) |
| `access_sftp`          | `ctx.sftp.list_dir(...)` (listing only)                                           |
| `access_network`       | Network connections from the plugin process                                       |
| `show_notifications`   | `ctx.notify(...)`                                                                 |
| `register_menu`        | Commands, Plugins-menu items, right-click entries                                 |
| `register_sidebar`     | Sidebar panels and their UI                                                       |

Nothing is granted by default. A plugin should keep working, with a friendly message, when some permissions are missing.

---

## Tips

- **Keep Part 1 concrete.** "Show free space of `/` and `/var` and warn above 85%" gives a better plugin than "check disks".
- **One feature per plugin.** Small plugins are easier to test and approve.
- **Updating a plugin:** keep the same `id` and raise `version` (for example `1.0.0` → `1.1.0`), then install the new ZIP.
- **Check the id:** lowercase letters, digits and underscores only, such as `com.tanvir.disk_space`. Hyphens and capitals are refused.
- **Test in Termora too.** The fake catches most mistakes, but always do a final install test in the real app.

---

## Files


| File                | Purpose                             |
| --------------------- | ------------------------------------- |
| `MASTER_PROMPT.txt` | The full prompt to paste into an AI |
| `README.md`         | This guide                          |

The prompt targets **Termora Plugin API v1**. If the plugin API changes, update Part 3, Part 4 and the fake to match.

---

## The prompt

Copy everything inside this block, fill in Part 1, and send it to your AI as one message.

````text
You are an expert Python developer. Build a complete, installable plugin for **Termora**, a PySide6 desktop SSH manager (Python 3.12, Windows and Linux). You do not have the Termora source code, so everything you need is in this prompt. Follow it exactly; where this prompt and your own habits differ, this prompt wins.

==================================================================
PART 1 — WHAT I WANT (the only part I fill in)
==================================================================
Plugin name: <e.g. Disk Space Check>
What it should do: <describe the feature in your own words, as much detail as you like>
Where it should appear: <sidebar panel / server right-click menu / terminal right-click menu / Plugins menu / works in the background — or "you decide">
Settings the user can change: <e.g. warning threshold, timeout — or "you decide">
Anything else: <optional>

==================================================================
PART 2 — YOUR JOB
==================================================================
1. Read Part 1. If something is unclear, choose the simplest sensible option and list your assumptions at the top of your answer. Do not ask me questions first.
2. Check the request against the API in Part 3. If something cannot be done with this API (examples: reading passwords or keys, running programs on my own computer, uploading or downloading files, reading the screen output of a terminal), say so plainly at the top, then build the closest thing the API allows.
3. Design with the fewest permissions that make the feature work.
4. Write every file in full (no "..." and no placeholders): the manifest, the entry file, any helper modules, a README.md for users, and the tests from Part 5.
5. Run through the self-check in Part 6, fix what fails, then answer in the format of Part 7.

==================================================================
PART 3 — THE TERMORA PLUGIN API (version 1): EXACT FACTS
==================================================================
How a plugin runs
- A plugin is a folder (installed from a ZIP) containing `termora-plugin.json` and a Python entry file (normally `plugin.py`). It may contain more pure-Python files; the plugin folder is on `sys.path`, so `import helpers` works for `helpers.py` next to `plugin.py`.
- Each plugin runs in its OWN process, started by Termora. It talks to Termora only through the `termora_plugin` module (import it as `import termora_plugin as tp`). There is no other way in: plugins never get Qt objects, widgets, passwords, private keys, key paths or API keys.
- The entry file must define `activate(ctx)`. It must return within 20 seconds. Never do slow work (network calls, long loops, waiting for approval) directly in `activate`.
- All your callbacks (UI events, hooks, commands, settings changes, job updates) run ONE AT A TIME on one dispatcher thread. A slow callback delays all the others. For periodic or slow background work, start a `threading.Thread(daemon=True)`, stop it with a `threading.Event` in `@ctx.on_shutdown`, and protect state shared with callbacks with a `threading.Lock`. Calling `ctx`/panel methods from your own thread is allowed.
- A command handler (menu item / right-click) should return quickly; Termora stops waiting after 30 seconds and logs an error (the handler itself keeps running).
- Exceptions raised in your callbacks are caught and written to the plugin log; they never crash Termora. An exception raised in `activate` makes the plugin fail to start.
- `print()` output also goes to the plugin log. Log messages are cut at 2000 characters.
- Python 3.12. Packaged Termora only ships these standard-library modules to plugins (plus builtins, `os`, `sys`): json, re, time, datetime, threading, textwrap, collections, dataclasses, typing, itertools, functools, math, random, statistics, string, pathlib, csv, base64, hashlib, hmac, uuid, decimal, fractions, html, urllib, http.client, ssl, socket, shlex, difflib, pprint, zipfile, gzip, io, struct, enum, contextlib, queue, logging, traceback, importlib, ipaddress, calendar, zoneinfo, secrets. Use nothing else from the standard library (no subprocess, sqlite3, asyncio, tkinter …). Third-party packages are only allowed if they are pure Python and you ship them inside the plugin folder; prefer none.
- Blocked imports (raise ImportError inside a plugin): keyring, win32cred, secretstorage, PySide6, config, and any `app.*` module. Never name your own modules `config`, `app` or `keyring`.
- Without the `access_network` permission every network connection fails with PermissionError.
- OS limits: Windows — the plugin process cannot start other programs, 512 MB memory, no clipboard. Linux — 1 GB address space. The plugin may write files only in `ctx.data_dir` (its own folder; the process's working directory is also that folder). Do not write anywhere else.

Manifest: `termora-plugin.json` (UTF-8 JSON object)
- `id` (required): reverse-DNS, lowercase letters, digits and underscore only, 2–7 dot-separated parts, max 100 chars. Regex `^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,6}$`. Hyphens and capitals are NOT allowed. Example: `com.tanvir.disk_space`.
- `name` (required, max 60), `version` (required, semantic version `MAJOR.MINOR.PATCH`, e.g. `1.0.0`), `api_version` (required, must be the number `1`), `entry` (required, relative path to a `.py` file inside the plugin).
- Optional: `description` (max 1000), `author` (max 100), `homepage` (must start with https:// or http://), `permissions` (list), `hooks` (list), `contributes` (object).
- Local ids (commands, menu items, panels, settings keys): regex `^[a-z][a-z0-9_]{0,40}$` (lowercase, digits, underscore, must start with a letter).
- `contributes` may only contain these keys:
  - `commands`: `[{"id", "title" (max 80)}]` — ids unique. Needs permission `register_menu`.
  - `menu_items`: `[{"id", "title", "command"}]` — appear in the Plugins menu (grid button at the bottom of the sidebar). `command` must be an id from `commands`. Needs `register_menu`.
  - `context_menus`: `[{"id", "title", "command", "context"}]` — `context` is `"server"` (right-click a server in Server Manager) or `"terminal"` (right-click a terminal). Needs `register_menu`.
  - `sidebar_panels`: `[{"id", "title" (max 40), "icon"}]` — at most 3. Shown in the PLUGINS section of the sidebar. Needs `register_sidebar`. Icon names: dashboard server terminal folder folder-plus key activity history settings info braces columns rows sparkles palette grid list plus edit trash refresh play stop plug power upload download search copy x check alert shield file arrow-up home lock cpu memory disk network zap star moon sun eye clipboard link chevron-right chevron-down arrow-left arrow-right cut paste rename share sort monitor save more globe users database chart clock wand eraser chevrons-down eye-off volume-up volume-down circle square recent rotate pin bell tag smartphone usb wifi wifi-off battery cast package logs camera pause maximize. Default `grid`.
  - `settings_page`: `{"title" (max 60), "fields": [...]}` — Termora draws this page itself in Settings → Plugins; no permission needed. Field: `{"key", "type", "label" (max 80), "help" (optional, max 300), "default"}`. Types: `text` (string default), `number` (default and optional `min`/`max`; Termora stores numbers as FLOAT, so `30` comes back as `30.0` — convert with `int()` when you need an integer), `bool`, `select` (needs `"options": [strings]`, max 50; default must be one of them, otherwise the first option is used). Keys unique.

Permissions (nothing is granted by default; the user ticks each one; a permission not listed in the manifest can never be granted)
- `read_servers`: `ctx.servers.list()/get()`, hooks on_server_connect / on_server_disconnect / on_server_select, and the `server` entry in a command's context.
- `execute_command`: `ctx.ssh.run_many(...)`. EVERY call opens a Termora approval dialog showing the exact command and servers; the user may refuse.
- `read_terminal_output`: hooks on_terminal_open and on_command_run (despite the name, you get the commands the user typed, not the terminal's screen output).
- `access_sftp`: `ctx.sftp.list_dir(...)` (listing only; no upload, download or reading file contents).
- `access_network`: the plugin process may open network connections.
- `show_notifications`: `ctx.notify(...)`.
- `register_menu`: commands, menu items, context-menu entries.
- `register_sidebar`: sidebar panels and `panel.render/update`.
The user may grant only some permissions. Your plugin must keep working with fewer permissions: catch `tp.PermissionDenied` and show a friendly message instead of crashing. `ctx.permissions` is the set of granted permission names. If `register_sidebar` is not granted, `panel.render` raises `PermissionDenied` — catch it in `activate`.

Server data (the ONLY fields a plugin ever sees): `{"id": int, "name": str, "host": str, "port": int, "username": str, "group": str, "favorite": bool, "description": str, "auth": str, "last_connected": str or None}`.

The `termora_plugin` module (all of it)
- `ctx.plugin_id` (str), `ctx.data_dir` (str path, writable), `ctx.permissions` (set of str).
- `ctx.log.debug/info/warning/error(msg)` → Settings → Plugins → Plugin log.
- `ctx.servers.list()` → list of server dicts; `ctx.servers.get(server_id)` → one dict (raises `tp.PluginError` if the id does not exist). Need `read_servers`.
- `job = ctx.ssh.run_many(server_ids, command, timeout=120)` → `SshJob`. Needs `execute_command`. Rules: `command` is one line (no `\n`, `\r` or NUL), not empty, max 4000 chars; 1–50 server ids; timeout is clamped to 5–3600 seconds. The call BLOCKS until the user answers the approval dialog. Raises `tp.UserDenied` if the user refuses, `tp.PermissionDenied` without the permission, `tp.PluginError` for invalid input or when another command of this plugin is already waiting for approval (only one pending approval per plugin). The command runs through Termora's own SSH (the user's saved credentials, host-key checks); the plugin never sees credentials. Risky commands are flagged in the dialog; dangerous ones need an extra tick. The command is written to Termora's activity log.
  - `job.on_update(fn)`: `fn(update)` is called once per server per state change: `{"server_id": int, "status": "queued"|"running"|"ok"|"failed"|"cancelled", "exit_code": int (only with "ok"), "output": str (stdout, plus stderr if not empty; last 200,000 chars), "error": str (with "failed"/"cancelled")}`. "ok" means the SSH command ran — check `exit_code` for success. Updates that arrived before you set the handler are replayed. A job is finished when every server reached ok, failed or cancelled.
  - `job.cancel()`.
  - Because every run needs approval, never run commands automatically on a timer or on every event; run them when the user clicks something.
- `ctx.sftp.list_dir(server_id, path)` → `[{"name", "size", "is_dir", "modified"}]` (max 5000). Needs `access_sftp`. Path must be non-empty, one line, max 2000 chars.
- `ctx.notify(title, message="", level="info")` — level: info, success, warning, error. Needs `show_notifications`. Title max 120, message max 500 chars.
- `ctx.settings.get(key, default=None)` — the settings_page fields always have a value (their default until the user changes them). `ctx.settings.set(key, value)` — key must match the local-id regex; value must be JSON-serialisable, max 64 KB; max 200 keys per plugin. Settings are stored by Termora in its database (NOT encrypted). Use `ctx.data_dir` files for larger data.
- `@ctx.on_settings_changed` → `fn(values)` with the full settings dict after the user saves the settings page.
- `@ctx.on(hook)` → `fn(payload)`. Delivered only if the hook is listed in the manifest's `hooks` AND its permission is granted. Payloads:
  - on_server_connect / on_server_disconnect / on_server_select: `{"server": <server dict>}` (connect/disconnect = a terminal SSH session started/ended; select = the user selected a server in Server Manager).
  - on_terminal_open: `{"session": {"kind": str, "title": str, "server": <server dict> or None}}`.
  - on_command_run: `{"command": str, "session": {...same as above}}` — the line the user typed and sent with Enter; obvious secrets are masked as `[REDACTED]` (best effort).
- `@ctx.command(command_id)` → `fn(context)`; context = `{"source": "menu"|"server"|"terminal", "server": <server dict>}` — `server` is present only for right-click entries on a server or a terminal with a server AND when `read_servers` is granted. Every command in the manifest needs a handler.
- `@ctx.on_shutdown` → `fn()` called before the process stops (about 2 seconds budget). Stop threads and cancel jobs here.
- Runtime registration (validated like the manifest; same permissions): `ctx.register_command(id, title, fn)`, `ctx.add_menu_item(id, title, command)`, `ctx.add_context_menu(id, title, command, context)`, `ctx.add_sidebar_panel(id, title, icon="grid")` → Panel. Prefer declaring everything in the manifest.
- Errors: `tp.PluginError` (base; has `.code`), `tp.PermissionDenied`, `tp.UserDenied` (both subclasses of PluginError).

Declarative UI (sidebar panels)
- `panel = ctx.panel("<panel id from sidebar_panels>")`.
- `panel.render(spec)` replaces the whole panel (raises if invalid). `panel.update(element_id, **props)` changes one element; it is fire-and-forget: an update for an element that is not in the last rendered spec is silently dropped (a warning goes to the plugin log), so always `render` first.
- `@panel.on(element_id, event="click")` → `fn(values)`. `values` = dict of the panel's CURRENT input values: input/textarea/select → str; checklist → list of the `value` strings of checked items. Buttons are not in values. Events: `click` (button), `submit` (Enter in an input), `change` (checklist tick/untick, select change). Textareas send no events.
- Build specs only with `tp.ui`:
  - `tp.ui.column(*children, id=None)`, `tp.ui.row(*children, id=None)`
  - `tp.ui.heading(text, id=None)`
  - `tp.ui.text(text, id=None, style=None)` — style: `muted`, `subtle`, `mono` (plain text, no HTML)
  - `tp.ui.button(id, label, style=None, enabled=True)` — style: `primary`, `danger`, `ghost`
  - `tp.ui.input(id, label="", value="", placeholder="")`
  - `tp.ui.textarea(id, label="", value="", placeholder="", rows=4, monospace=False)` — rows 1–30
  - `tp.ui.checklist(id, items, label="")` — items: `[{"value": str, "label": str, "checked": bool, "detail": str}]` (max 500)
  - `tp.ui.select(id, options, value="", label="")` — options: list of strings (max 200)
  - `tp.ui.status(id, text="", level="info")` — level: info, success, warning, error, running; hidden while text is empty
  - `tp.ui.outputs(id, tabs=None)` — read-only tabbed text panes; tabs: `[{"id": str, "title": str, "text": str, "status": "queued"|"running"|"ok"|"failed"|"cancelled"|""}]` (max 100)
  - `tp.ui.divider()`
- For long read-only text (logs, results) use `outputs` with one tab; a `textarea` is editable by the user.
- Props you can change with `update`: heading/text → `text`; button → `label`, `enabled`; input/textarea → `value`, `enabled`; checklist → `items`; select → `options`, `value`; status → `text`, `level`; outputs → `tabs` (always send the full list).
- Limits: button, input, textarea, checklist, select, status and outputs NEED an id. Element ids: regex `^[A-Za-z][A-Za-z0-9_.:-]{0,63}$`, unique in the panel. Max 400 elements, max nesting depth 6. Text up to 200,000 chars in text/textarea, 2000 in labels. Plugins may send at most 300 messages per second (the rest is dropped): never call `update` in a tight loop — batch changes.

Installing
- The user installs a ZIP in Termora: Settings → Plugins → Install from ZIP…. The ZIP holds the plugin folder's files (manifest at the root, or one top-level folder containing it). Max 20 MB, 500 files, no symlinks.
- A new plugin starts disabled with no permissions: the user ticks permissions, clicks Save permissions, then Enable. Changing permissions restarts the plugin.
- To update, install a ZIP with the same `id` and an equal or higher version (a lower version is refused).
- Errors and logs: Settings → Plugins → select the plugin → Plugin log.

==================================================================
PART 4 — RULES YOU MUST FOLLOW
==================================================================
Security
1. Never ask the user for passwords, private keys, passphrases or tokens, and never try to read them. If the feature truly needs an API token (for example a webhook with `access_network`), say in the README that Termora stores plugin settings unencrypted, keep the token out of logs, notifications and the UI, and never send it anywhere except the one service it is for.
2. No `subprocess`, `os.system`, `eval`, `exec`, `pickle`, `ctypes` or dynamic code loading. (The project rule is "never shell=True"; for plugins there is simply no process spawning at all.)
3. Remote commands: build them from fixed text plus validated values. Quote every user-supplied value with `shlex.quote()`, reject values containing newlines or NUL, keep the whole command on one line and under 4000 chars. Never send a command the user did not ask for. Prefer read-only commands; if a command changes something on the server, say so in the UI before the user clicks.
4. Validate everything that comes from the UI, settings, hooks or servers (types, ranges, lengths) before you use it. Treat command output as untrusted text: show it, never execute it.
5. Network: only with `access_network`, only HTTPS (`urllib.request` with the default SSL context; never disable certificate checks), a timeout on every request, and never send server data, commands or output to a third party unless the user explicitly asked for exactly that in Part 1.
6. Write files only inside `ctx.data_dir`; build paths with `pathlib` and never from unchecked user input. Write JSON atomically (write a temp file, then `os.replace`).
7. Request only the permissions you use; explain each one in the README.

Quality
8. Code style: type hints, small functions, a docstring at the top of `plugin.py` saying what the plugin does and which permissions it uses, PEP 8, max line length 120.
9. Keep a plugin class that holds the state and a short `activate(ctx)` that wires up handlers (like the example below).
10. Handle `tp.PermissionDenied`, `tp.UserDenied` and `tp.PluginError` around every API call that can raise them, and show the user a clear status message.
11. Disable buttons while work runs and re-enable them when it ends; show progress with `tp.ui.status` (level "running") and results with `outputs`, `text` or a checklist.
12. Clean up in `@ctx.on_shutdown`: stop threads, cancel running jobs.
13. Keep every message to the user short and plain.

A compact example of the right shape (runs `uptime` on chosen servers):

~~~python
"""Uptime — shows the uptime of chosen servers. Permissions: read_servers, execute_command, register_sidebar."""
import termora_plugin as tp

ui = tp.ui


class Uptime:
    def __init__(self, ctx: tp.PluginContext) -> None:
        self.ctx = ctx
        self.panel = ctx.panel("main")
        self.servers: list[dict] = []
        self.results: dict[str, dict] = {}

    def render(self) -> None:
        self.panel.render(ui.column(
            ui.heading("Uptime"),
            ui.checklist("servers", [{"value": str(s["id"]), "label": s["name"], "detail": s["host"]}
                                     for s in self.servers], label="Servers"),
            ui.button("run", "Check uptime", style="primary"),
            ui.status("status"),
            ui.outputs("out"),
        ))

    def load(self) -> None:
        try:
            self.servers = self.ctx.servers.list()
        except tp.PermissionDenied:
            self.servers = []

    def run(self, values: dict) -> None:
        ids = [int(v) for v in values.get("servers", []) if v.isdigit()]
        if not ids:
            self.panel.update("status", text="Select at least one server.", level="warning")
            return
        names = {s["id"]: s["name"] for s in self.servers}
        self.results = {str(i): {"id": str(i), "title": names.get(i, str(i)), "text": "", "status": "queued"}
                        for i in ids}
        self.panel.update("run", enabled=False)
        self.panel.update("status", text="Waiting for your approval…", level="info")
        try:
            job = self.ctx.ssh.run_many(ids, "uptime", timeout=30)
        except tp.UserDenied:
            self.finish("Not approved — nothing was run.", "warning")
            return
        except tp.PluginError as e:            # also covers PermissionDenied
            self.finish(f"Could not run: {e}", "error")
            return
        self.panel.update("status", text="Running…", level="running")
        job.on_update(self.on_update)

    def on_update(self, u: dict) -> None:
        r = self.results.get(str(u.get("server_id")))
        if r is None:
            return
        r["status"] = u["status"]
        r["text"] = u.get("output") or u.get("error") or r["text"]
        self.panel.update("out", tabs=list(self.results.values()))
        if all(x["status"] in ("ok", "failed", "cancelled") for x in self.results.values()):
            self.finish("Done.", "success")

    def finish(self, text: str, level: str) -> None:
        self.panel.update("status", text=text, level=level)
        self.panel.update("run", enabled=True)


def activate(ctx: tp.PluginContext) -> None:
    app = Uptime(ctx)
    app.load()
    try:
        app.render()
    except tp.PermissionDenied:
        ctx.log.warning("Grant register_sidebar to see the Uptime panel.")
        return

    @app.panel.on("run")
    def _run(values: dict) -> None:
        app.run(values)
~~~

==================================================================
PART 5 — TESTS
==================================================================
Write unit tests that run without Termora, using the fake below. Copy it EXACTLY as `tests/fake_termora.py` (do not change it). It replaces the `termora_plugin` module, checks the manifest and UI the same way Termora does, and lets tests click buttons, fire hooks and run commands.

Fake API: `t = FakeTermora(plugin_dir, granted=None, settings=None, servers=None, ssh=None, sftp=None, approve=True)` — `granted=None` grants every requested permission; `ssh(server_dict, command)` returns `(exit_code, output)` or raises to make that server fail; `sftp(server_dict, path)` returns a listing; `approve=False` makes the user refuse. Then `t.activate()`, `t.click(panel, element, event="click", **values)` (keyword values override the panel's current input values, e.g. `t.click("main", "run", servers=["1"])`), `t.fire(hook, payload)`, `t.run_command(command_id, {"source": "server", "server": {...}})`, `t.change_settings(**values)`, `t.shutdown()`, `t.find(panel, element)` → the element dict (with its current props). Recorded: `t.panels`, `t.updates`, `t.logs` (list of (level, msg)), `t.warnings` (dropped UI updates), `t.notifications`, `t.ssh_runs` (list of (ids, command, timeout)), `t.sftp_calls`, `t.setting_writes`, `t.settings`, `t.data_dir`.

In `tests/test_plugin.py` (pytest) cover at least: the plugin activates with all permissions; the main user flow end to end (click → approval → results shown); the user refusing approval (`approve=False`); missing permissions (e.g. `granted=[]` or without `execute_command`) does not crash; invalid input is rejected with a message and no command is run; the exact command text sent (including quoting of user input); hooks/commands/settings you use; and `assert t.warnings == []` at the end of each test (no updates to unknown elements).

`tests/conftest.py` must put the `tests` folder on `sys.path` and define `PLUGIN_DIR` pointing at the plugin folder.

==================================================================
PART 6 — SELF-CHECK BEFORE YOU ANSWER
==================================================================
Go through every line and fix anything that fails:
- [ ] `id` matches `^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,6}$` (no hyphens, no capitals); `api_version` is 1; `version` is x.y.z.
- [ ] Every permission is used, and every API call is covered by a permission in the manifest (commands/menus → register_menu, panels → register_sidebar, hooks → their permission).
- [ ] Every command in `commands` has a `@ctx.command` handler; every menu item and context menu points to a declared command; every hook you handle is listed in `hooks`.
- [ ] Panel ids used in `ctx.panel(...)` are declared in `sidebar_panels`; every element you `update` exists in the spec you rendered; elements that need an id have one.
- [ ] Only the allowed standard-library modules are imported; no subprocess/eval/exec/pickle/ctypes; no blocked imports.
- [ ] `activate` is fast; no long or blocking work in callbacks except `run_many` triggered by a user click; background threads stop on shutdown.
- [ ] Remote commands are single-line, under 4000 chars, user values quoted with `shlex.quote`, never run without a user action.
- [ ] Number settings are converted with `int()`/`float()` where needed.
- [ ] Every API call that can raise is wrapped; the plugin works (with friendly messages) when permissions are missing.
- [ ] Files are written only in `ctx.data_dir`.
- [ ] Tests use the unchanged fake, cover the cases in Part 5, and would pass with `python -m pytest -q`.

==================================================================
PART 7 — ANSWER FORMAT
==================================================================
1. **Assumptions and limits** — short bullet list (what you assumed; anything from Part 1 the API cannot do and what you did instead).
2. **Files** — the folder tree, then every file in full, each in its own code block headed by its path. Use this layout:
   ~~~
   <plugin_folder_name>/        ← this folder is what gets zipped and installed
     termora-plugin.json
     plugin.py
     README.md
     (helper modules, if any)
   tests/
     conftest.py
     fake_termora.py            ← exact copy from Part 5
     test_plugin.py
   ~~~
3. **How to test** — the commands: `python -m pip install pytest` then `python -m pytest -q` (run from the folder that contains `tests/`).
4. **How to install** — Windows PowerShell: `Compress-Archive -Path <plugin_folder_name>\* -DestinationPath <plugin_folder_name>.zip`; Linux: `cd <plugin_folder_name> && zip -r ../<plugin_folder_name>.zip .`. Then in Termora: Settings → Plugins → Install from ZIP… → choose the ZIP → tick the permissions → Save permissions → Enable. Say where the feature appears.
5. **Permissions** — one line per permission: why the plugin needs it.

==================================================================
THE FAKE (copy exactly as tests/fake_termora.py)
==================================================================
~~~python
"""Fake Termora for unit-testing a Termora plugin without Termora (standard library only).

It stands in for the ``termora_plugin`` module and for Termora itself, and checks the same rules Termora checks:
manifest format, permissions, panel and element ids, UI element types, single-line commands, setting keys.

    from fake_termora import FakeTermora
    t = FakeTermora("path/to/plugin_folder", servers=[...], ssh=lambda server, cmd: (0, "output"))
    t.activate()
    t.click("main", "run")
    assert t.find("main", "status")["text"] == "Done"
"""
from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
import tempfile
import types
from pathlib import Path

PERMISSIONS = {"read_servers", "execute_command", "read_terminal_output", "access_sftp", "access_network",
               "show_notifications", "register_menu", "register_sidebar"}
HOOKS = {"on_server_connect": "read_servers", "on_server_disconnect": "read_servers",
         "on_terminal_open": "read_terminal_output", "on_command_run": "read_terminal_output",
         "on_server_select": "read_servers"}
PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,6}$")
LOCAL_ID = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
SEMVER = re.compile(r"^(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})(?:-[0-9A-Za-z.]{1,20})?$")
ICON = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
ELEMENT_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,63}$")
TYPES = {"column", "row", "heading", "text", "button", "input", "textarea", "checklist", "select", "status",
         "outputs", "divider"}
NEEDS_ID = {"button", "input", "textarea", "checklist", "select", "status", "outputs"}
LEVELS = {"info", "success", "warning", "error", "running"}
TAB_STATUS = {"queued", "running", "ok", "failed", "cancelled", ""}


# ---------------------------------------------------------------------------------------- the termora_plugin module
class PluginError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class PermissionDenied(PluginError):
    pass


class UserDenied(PluginError):
    pass


class ui:
    @staticmethod
    def _node(kind, children=(), **props):
        node = {"type": kind, **{k: v for k, v in props.items() if v is not None}}
        if children:
            node["children"] = list(children)
        return node

    column = staticmethod(lambda *c, id=None: ui._node("column", c, id=id))
    row = staticmethod(lambda *c, id=None: ui._node("row", c, id=id))
    heading = staticmethod(lambda text, id=None: ui._node("heading", text=text, id=id))
    text = staticmethod(lambda text, id=None, style=None: ui._node("text", text=text, id=id, style=style))
    button = staticmethod(lambda id, label, style=None, enabled=True:
                          ui._node("button", id=id, label=label, style=style, enabled=enabled))
    input = staticmethod(lambda id, label="", value="", placeholder="":
                         ui._node("input", id=id, label=label, value=value, placeholder=placeholder))
    textarea = staticmethod(lambda id, label="", value="", placeholder="", rows=4, monospace=False:
                            ui._node("textarea", id=id, label=label, value=value, placeholder=placeholder, rows=rows,
                                     monospace=monospace))
    checklist = staticmethod(lambda id, items, label="": ui._node("checklist", id=id, label=label, items=items))
    select = staticmethod(lambda id, options, value="", label="":
                          ui._node("select", id=id, options=options, value=value, label=label))
    status = staticmethod(lambda id, text="", level="info": ui._node("status", id=id, text=text, level=level))
    outputs = staticmethod(lambda id, tabs=None: ui._node("outputs", id=id, tabs=tabs or []))
    divider = staticmethod(lambda: ui._node("divider"))


def _module() -> types.ModuleType:
    m = types.ModuleType("termora_plugin")
    m.PluginError, m.PermissionDenied, m.UserDenied, m.ui = PluginError, PermissionDenied, UserDenied, ui
    m.PluginContext = Context
    m.Panel, m.SshJob = Panel, SshJob
    return m


def check_spec(spec, depth=0, count=None, ids=None) -> set:
    count = count if count is not None else [0]
    ids = ids if ids is not None else set()
    assert isinstance(spec, dict), "UI elements must be dicts built with tp.ui"
    kind = spec.get("type")
    assert kind in TYPES, f"Unknown UI element type {kind!r}"
    count[0] += 1
    assert count[0] <= 400, "A panel may have at most 400 elements"
    assert depth <= 6, "The panel is nested too deeply (max depth 6)"
    eid = spec.get("id")
    if eid is not None:
        assert isinstance(eid, str) and ELEMENT_ID.match(eid), f"Invalid element id {eid!r}"
        assert eid not in ids, f"Duplicate element id {eid!r}"
        ids.add(eid)
    else:
        assert kind not in NEEDS_ID, f"{kind!r} elements need an id"
    if kind == "status":
        assert spec.get("level", "info") in LEVELS, f"bad status level {spec.get('level')!r}"
    if kind == "select":
        assert all(isinstance(o, str) for o in spec.get("options", [])), "select options must be strings"
    if kind == "outputs":
        for t in spec.get("tabs", []):
            assert t.get("status", "") in TAB_STATUS, f"bad tab status {t.get('status')!r}"
    for c in spec.get("children", []):
        check_spec(c, depth + 1, count, ids)
    return ids


def _find(spec, eid):
    if spec.get("id") == eid:
        return spec
    for c in spec.get("children", []):
        f = _find(c, eid)
        if f:
            return f
    return None


def check_manifest(m: dict) -> None:
    assert isinstance(m.get("id"), str) and PLUGIN_ID.match(m["id"]) and len(m["id"]) <= 100, \
        "id must be reverse-DNS, lowercase letters/digits/underscore, e.g. com.example.my_plugin"
    assert isinstance(m.get("name"), str) and 0 < len(m["name"].strip()) <= 60, "name is required (max 60)"
    assert isinstance(m.get("version"), str) and SEMVER.match(m["version"]), "version must be like 1.0.0"
    assert m.get("api_version") == 1, "api_version must be 1"
    assert isinstance(m.get("entry"), str) and m["entry"].endswith(".py") and ".." not in m["entry"], "bad entry"
    perms = m.get("permissions") or []
    assert set(perms) <= PERMISSIONS, f"unknown permissions {set(perms) - PERMISSIONS}"
    assert set(m.get("hooks") or []) <= set(HOOKS), "unknown hooks"
    for h in m.get("hooks") or []:
        assert HOOKS[h] in perms, f"hook {h} needs permission {HOOKS[h]}"
    if m.get("homepage"):
        assert m["homepage"].startswith(("https://", "http://")), "homepage must be http(s)"
    c = m.get("contributes") or {}
    assert set(c) <= {"commands", "menu_items", "context_menus", "sidebar_panels", "settings_page"}
    cmds = [x["id"] for x in c.get("commands", [])]
    assert len(set(cmds)) == len(cmds), "command ids must be unique"
    for x in c.get("commands", []):
        assert LOCAL_ID.match(x["id"]) and 0 < len(x.get("title", "")) <= 80
    for key in ("menu_items", "context_menus"):
        for x in c.get(key, []):
            assert LOCAL_ID.match(x["id"]) and 0 < len(x.get("title", "")) <= 80
            assert x.get("command") in cmds, f"{key} {x['id']}: command not declared in commands"
            if key == "context_menus":
                assert x.get("context") in ("server", "terminal")
    if cmds or c.get("menu_items") or c.get("context_menus"):
        assert "register_menu" in perms, "commands/menus need register_menu"
    panels = c.get("sidebar_panels", [])
    if panels:
        assert "register_sidebar" in perms and len(panels) <= 3
        for p in panels:
            assert LOCAL_ID.match(p["id"]) and 0 < len(p.get("title", "")) <= 40
            assert ICON.match(p.get("icon", "grid"))
    sp = c.get("settings_page")
    if sp:
        keys = []
        for f in sp.get("fields", []):
            assert LOCAL_ID.match(f.get("key", "")), f"bad settings key {f.get('key')!r}"
            assert f.get("type") in ("text", "number", "bool", "select")
            assert 0 < len(f.get("label", "")) <= 80
            if f["type"] == "select":
                assert f.get("options") and all(isinstance(o, str) for o in f["options"])
            keys.append(f["key"])
        assert len(set(keys)) == len(keys), "settings keys must be unique"


def _defaults(m: dict) -> dict:
    out = {}
    for f in ((m.get("contributes") or {}).get("settings_page") or {}).get("fields", []):
        d = f.get("default")
        if f["type"] == "number":
            d = float(d) if isinstance(d, (int, float)) else 0.0      # Termora stores numbers as float
        elif f["type"] == "bool":
            d = bool(d)
        elif f["type"] == "select":
            d = d if d in f["options"] else f["options"][0]
        else:
            d = str(d or "")
        out[f["key"]] = d
    return out


# ---------------------------------------------------------------------------------------- context
class Panel:
    def __init__(self, t: FakeTermora, pid: str):
        self._t, self.id = t, pid

    def render(self, spec: dict) -> None:
        self._t._need("register_sidebar")
        assert self.id in self._t.panel_ids, f"panel {self.id!r} is not declared in sidebar_panels"
        check_spec(spec)
        self._t.panels[self.id] = copy.deepcopy(spec)

    def update(self, element_id: str, **props) -> None:
        spec = self._t.panels.get(self.id)
        node = _find(spec, element_id) if spec else None
        if node is None:                       # Termora drops it and writes a warning to the plugin log
            self._t.warnings.append(f"ui.update rejected: unknown element {element_id!r} in panel {self.id!r}")
            return
        if "level" in props:
            assert props["level"] in LEVELS, f"bad level {props['level']!r}"
        node.update(copy.deepcopy(props))
        self._t.updates.append((self.id, element_id, props))

    def on(self, element_id: str, event: str = "click"):
        def deco(fn):
            self._t.ui_handlers[(self.id, element_id, event)] = fn
            return fn
        return deco


class SshJob:
    def __init__(self, t, updates):
        self._t, self._updates, self.cancelled = t, updates, False

    def on_update(self, fn):
        for u in self._updates:
            fn(dict(u))
        return fn

    def cancel(self):
        self.cancelled = True


class _Ns:
    pass


class Context:
    def __init__(self, t: FakeTermora):
        self._t = t
        self.plugin_id = t.manifest["id"]
        self.data_dir = t.data_dir
        self.permissions = set(t.granted)
        self.log = _Ns()
        for lvl in ("debug", "info", "warning", "error"):
            setattr(self.log, lvl, lambda msg, lvl=lvl: t.logs.append((lvl, str(msg))))
        self.servers = _Ns()
        self.servers.list = lambda: (t._need("read_servers"), copy.deepcopy(t.servers))[1]
        self.servers.get = t._server_get
        self.ssh = _Ns()
        self.ssh.run_many = t._run_many
        self.sftp = _Ns()
        self.sftp.list_dir = t._list_dir
        self.settings = _Ns()
        self.settings.values = t.settings
        self.settings.get = lambda k, d=None: t.settings.get(k, d)
        self.settings.set = t._set_setting

    def on(self, hook):
        def deco(fn):
            self._t.hooks.setdefault(hook, []).append(fn)
            return fn
        return deco

    def command(self, cid):
        def deco(fn):
            self._t.commands[cid] = fn
            return fn
        return deco

    def panel(self, pid):
        return self._t._panel_objs.setdefault(pid, Panel(self._t, pid))

    def on_settings_changed(self, fn):
        self._t.settings_handlers.append(fn)
        return fn

    def on_shutdown(self, fn):
        self._t.shutdown_handlers.append(fn)
        return fn

    def notify(self, title, message="", level="info"):
        self._t._need("show_notifications")
        assert level in ("info", "success", "warning", "error"), f"bad notification level {level!r}"
        self._t.notifications.append((title, message, level))

    def add_menu_item(self, item_id, title, command):
        self._t._need("register_menu")
        assert LOCAL_ID.match(item_id) and command in self._t.command_ids

    def add_context_menu(self, item_id, title, command, context):
        self._t._need("register_menu")
        assert LOCAL_ID.match(item_id) and command in self._t.command_ids and context in ("server", "terminal")

    def register_command(self, command_id, title, fn):
        self._t._need("register_menu")
        assert LOCAL_ID.match(command_id)
        self._t.commands[command_id] = fn
        self._t.command_ids.add(command_id)

    def add_sidebar_panel(self, panel_id, title, icon="grid"):
        self._t._need("register_sidebar")
        assert LOCAL_ID.match(panel_id) and ICON.match(icon)
        self._t.panel_ids.add(panel_id)
        assert len(self._t.panel_ids) <= 3, "at most 3 sidebar panels"
        return self.panel(panel_id)


class FakeTermora:
    """servers: list of server dicts. ssh(server_dict, command) -> (exit_code, output) or raise Exception to fail.
    sftp(server_dict, path) -> list of {name, size, is_dir, modified}. approve: answer of the approval dialog."""

    def __init__(self, plugin_dir, granted=None, settings=None, servers=None, ssh=None, sftp=None, approve=True):
        self.dir = Path(plugin_dir)
        self.manifest = json.loads((self.dir / "termora-plugin.json").read_text("utf-8"))
        check_manifest(self.manifest)
        requested = set(self.manifest.get("permissions") or [])
        self.granted = set(requested if granted is None else granted)
        assert self.granted <= requested, "a permission not requested in the manifest can never be granted"
        self.settings = {**_defaults(self.manifest), **(settings or {})}
        self.servers = servers or []
        self.ssh, self.sftp, self.approve = ssh, sftp, approve
        c = self.manifest.get("contributes") or {}
        self.panel_ids = {p["id"] for p in c.get("sidebar_panels", [])}
        self.command_ids = {x["id"] for x in c.get("commands", [])}
        self.data_dir = tempfile.mkdtemp(prefix="termora-plugin-data-")
        self.panels, self.updates, self.logs, self.warnings, self.notifications = {}, [], [], [], []
        self.ssh_runs, self.sftp_calls, self.setting_writes = [], [], []
        self.hooks, self.commands, self.ui_handlers = {}, {}, {}
        self.settings_handlers, self.shutdown_handlers, self._panel_objs = [], [], {}
        self.ctx = None

    # -- driving the plugin --------------------------------------------------------------------------------
    def activate(self):
        sys.modules["termora_plugin"] = _module()
        sys.path.insert(0, str(self.dir))
        spec = importlib.util.spec_from_file_location(f"plugin_under_test_{id(self)}", self.dir / self.manifest["entry"])
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert callable(getattr(mod, "activate", None)), "the entry file needs activate(ctx)"
        self.ctx = Context(self)
        mod.activate(self.ctx)
        missing = self.command_ids - set(self.commands)
        assert not missing, f"commands declared in the manifest without a @ctx.command handler: {missing}"
        for hook in self.hooks:
            assert hook in (self.manifest.get("hooks") or []), f"@ctx.on({hook!r}) but the hook is not in the manifest"
        return self.ctx

    def values(self, panel: str) -> dict:
        """What Termora sends with a UI event: current input values of the panel."""
        out = {}

        def walk(n):
            k, i = n["type"], n.get("id")
            if k in ("input", "textarea", "select"):
                out[i] = n.get("value", "") or (n.get("options") or [""])[0] if k == "select" else n.get("value", "")
            elif k == "checklist":
                out[i] = [it["value"] for it in n.get("items", []) if it.get("checked")]
            for c in n.get("children", []):
                walk(c)
        walk(self.panels[panel])
        return out

    def click(self, panel, element, event="click", **values):
        """Simulate a UI event. Keyword values override current input values, e.g. click("main", "run", servers=["1"])."""
        fn = self.ui_handlers.get((panel, element, event))
        assert fn, f"no handler for {event!r} on {panel}/{element}"
        fn({**self.values(panel), **values})

    def fire(self, hook, payload):
        """Deliver a hook the way Termora does (only when declared in the manifest AND permitted)."""
        if hook not in (self.manifest.get("hooks") or []) or HOOKS[hook] not in self.granted:
            return 0
        for fn in self.hooks.get(hook, []):
            fn(copy.deepcopy(payload))
        return 1

    def run_command(self, command_id, context=None):
        assert command_id in self.commands, f"unknown command {command_id!r}"
        ctx = dict(context or {"source": "menu"})
        if "server" in ctx and "read_servers" not in self.granted:
            ctx.pop("server")                          # Termora only sends the server with read_servers
        self.commands[command_id](ctx)

    def change_settings(self, **values):
        self.settings.update(values)
        for fn in self.settings_handlers:
            fn(dict(self.settings))

    def shutdown(self):
        for fn in self.shutdown_handlers:
            fn()

    def find(self, panel, element) -> dict:
        node = _find(self.panels.get(panel) or {}, element)
        assert node is not None, f"element {element!r} not in panel {panel!r}"
        return node

    # -- what Termora does for the plugin ------------------------------------------------------------------
    def _need(self, perm):
        if perm not in self.granted:
            raise PermissionDenied(-32001, f"The '{perm}' permission was not granted.")

    def _server_get(self, sid):
        self._need("read_servers")
        for s in self.servers:
            if s["id"] == int(sid):
                return copy.deepcopy(s)
        raise PluginError(-32602, f"No server with id {sid}")

    def _run_many(self, server_ids, command, timeout=120):
        self._need("execute_command")
        if not isinstance(command, str) or not command.strip():
            raise PluginError(-32602, "The command is empty.")
        if any(c in command for c in "\x00\r\n") or len(command) > 4000:
            raise PluginError(-32602, "The command must be a single line (max. 4000 characters).")
        ids = list(dict.fromkeys(int(s) for s in server_ids))
        if not 1 <= len(ids) <= 50:
            raise PluginError(-32602, "Select between 1 and 50 servers.")
        servers = [self._server_get(i) if "read_servers" in self.granted else
                   next(s for s in self.servers if s["id"] == i) for i in ids]
        self.ssh_runs.append((ids, command, timeout))
        if not self.approve:
            raise UserDenied(-32003, "The user did not approve the command.")
        updates = [{"server_id": s["id"], "status": "queued"} for s in servers]
        for s in servers:
            updates.append({"server_id": s["id"], "status": "running"})
            try:
                code, out = self.ssh(s, command) if self.ssh else (0, "")
                updates.append({"server_id": s["id"], "status": "ok", "exit_code": code, "output": out})
            except Exception as e:  # noqa: BLE001
                updates.append({"server_id": s["id"], "status": "failed", "error": str(e), "output": ""})
        return SshJob(self, updates)

    def _list_dir(self, server_id, path):
        self._need("access_sftp")
        if not isinstance(path, str) or not path or any(c in path for c in "\x00\r\n"):
            raise PluginError(-32602, "Invalid path.")
        server = next(s for s in self.servers if s["id"] == int(server_id))
        self.sftp_calls.append((server["id"], path))
        return self.sftp(server, path) if self.sftp else []

    def _set_setting(self, key, value):
        if not isinstance(key, str) or not LOCAL_ID.match(key):
            raise PluginError(-32602, "Invalid setting key.")
        assert len(json.dumps(value)) <= 64 * 1024, "setting value too large (64 KB)"
        self.settings[key] = value
        self.setting_writes.append((key, value))
~~~
````
