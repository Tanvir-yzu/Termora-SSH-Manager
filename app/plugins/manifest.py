"""Plugin manifest (``termora-plugin.json``) model and validator.

A plugin is a folder or ZIP archive with the manifest at its root::

    {
      "id": "com.example.hello",          reverse-DNS, lowercase
      "name": "Hello",
      "version": "1.0.0",                 semantic version
      "api_version": 1,
      "entry": "plugin.py",               Python file inside the package
      "description": "...", "author": "...", "homepage": "https://...",
      "permissions": ["read_servers"],
      "hooks": ["on_server_select"],
      "contributes": {
        "commands":       [{"id": "say_hello", "title": "Say hello"}],
        "menu_items":     [{"id": "hello", "title": "Say hello", "command": "say_hello"}],
        "context_menus":  [{"id": "hello_srv", "title": "Say hello", "command": "say_hello", "context": "server"}],
        "sidebar_panels": [{"id": "main", "title": "Hello", "icon": "sparkles"}],
        "settings_page":  {"title": "Hello", "fields": [{"key": "greeting", "type": "text", "label": "Greeting",
                                                         "default": "Hi"}]}
      }
    }
"""
from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.core.errors import ValidationError
from app.plugins import API_VERSION

MANIFEST_NAME = "termora-plugin.json"
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_FILES = 500
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024

PERMISSIONS: dict[str, str] = {
    "read_servers": "See your saved servers (name, host, port, user, group — never passwords or keys)",
    "execute_command": "Run commands on your servers through Termora (you approve risky or multi-server commands)",
    "read_terminal_output": "See commands typed in terminals and terminal events",
    "read_terminal_screen": "See everything shown in your open terminals, live (output, prompts, file contents)",
    "send_terminal_input": "Type into your open terminals (you approve each terminal first, and can take it back)",
    "open_public_tunnel": "Put something the plugin serves on the internet with ngrok, Cloudflare or LocalXpose "
                          "(you confirm each time; it stops on a timer). In the Linux sandbox this gives no network "
                          "access; elsewhere, or together with network access, Termora cannot fully check what "
                          "the plugin puts online",
    "access_sftp": "List files on your servers through Termora's SFTP",
    "access_network": "Open network connections from the plugin process",
    "show_notifications": "Show notifications in Termora",
    "register_menu": "Add menu items, context-menu entries and commands",
    "register_sidebar": "Add a panel to the sidebar",
    "access_filesystem": "Read or write the folders listed in the request (only those folders when Termora's OS "
                         "sandbox is active)",
    "register_settings": "Add a settings page to Settings → Plugins",
}

# Permissions that give a plugin access to data or actions outside Termora's own UI.
SENSITIVE_PERMISSIONS = ("execute_command", "read_terminal_output", "read_terminal_screen", "send_terminal_input",
                         "open_public_tunnel", "access_network", "access_filesystem", "access_sftp")

# Folders a plugin may ask for with ``access_filesystem`` (``permission_details.access_filesystem.paths``).
FS_ROOTS = ("$HOME", "$DOCUMENTS", "$DOWNLOADS", "$DESKTOP", "$PICTURES")
FS_ACCESS = ("read", "read_write")
MAX_FS_PATHS = 10

HOOKS: dict[str, str | None] = {        # hook -> permission needed to receive it
    "on_server_connect": "read_servers",
    "on_server_disconnect": "read_servers",
    "on_terminal_open": "read_terminal_output",
    "on_command_run": "read_terminal_output",
    "on_server_select": "read_servers",
}

CONTEXTS = ("server", "terminal")
ICONS_ALLOWED = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,6}$")
_LOCAL_ID = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
_SEMVER = re.compile(r"^(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})(?:-[0-9A-Za-z.]{1,20})?$")
FIELD_TYPES = ("text", "number", "bool", "select")


@dataclass
class Manifest:
    id: str
    name: str
    version: str
    api_version: int
    entry: str
    description: str = ""
    author: str = ""
    homepage: str = ""
    permissions: list[str] = field(default_factory=list)
    hooks: list[str] = field(default_factory=list)
    contributes: dict = field(default_factory=dict)
    permission_details: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)

    @property
    def filesystem_paths(self) -> list[dict]:
        return list((self.permission_details.get("access_filesystem") or {}).get("paths") or [])

    def reason(self, permission: str) -> str:
        return str((self.permission_details.get(permission) or {}).get("reason") or "")

    @property
    def version_tuple(self) -> tuple[int, int, int]:
        return version_tuple(self.version)

    def to_json(self) -> str:
        return json.dumps(self.raw, sort_keys=True)


def version_tuple(v: str) -> tuple[int, int, int]:
    m = _SEMVER.match(v or "")
    if not m:
        return (0, 0, 0)
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _text(d: dict, key: str, limit: int, required: bool = False) -> str:
    v = d.get(key, "")
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ValidationError(f"Manifest field '{key}' must be text.")
    v = v.strip()
    if required and not v:
        raise ValidationError(f"Manifest field '{key}' is required.")
    if len(v) > limit or any(c in v for c in "\x00\r"):
        raise ValidationError(f"Manifest field '{key}' is too long or contains invalid characters.")
    return v


def _local_id(v, what: str) -> str:
    if not isinstance(v, str) or not _LOCAL_ID.match(v):
        raise ValidationError(f"{what}: '{v}' is not a valid id (lowercase letters, digits, underscore).")
    return v


def validate_contributions(c, permissions: list[str]) -> dict:
    """Validated copy of a contribution block (also used for contributions registered at runtime)."""
    if c is None:
        return {}
    if not isinstance(c, dict):
        raise ValidationError("'contributes' must be an object.")
    unknown = set(c) - {"commands", "menu_items", "context_menus", "sidebar_panels", "settings_page"}
    if unknown:
        raise ValidationError(f"Unknown contribution type(s): {', '.join(sorted(unknown))}.")
    out: dict = {}
    commands = []
    for item in c.get("commands") or []:
        if not isinstance(item, dict):
            raise ValidationError("Each command must be an object.")
        commands.append({"id": _local_id(item.get("id"), "command"), "title": _text(item, "title", 80, True)})
    command_ids = {x["id"] for x in commands}
    if len(command_ids) != len(commands):
        raise ValidationError("Command ids must be unique.")
    if commands:
        out["commands"] = commands
    for key, need_context in (("menu_items", False), ("context_menus", True)):
        items = []
        for item in c.get(key) or []:
            if not isinstance(item, dict):
                raise ValidationError(f"Each entry of '{key}' must be an object.")
            cmd = _local_id(item.get("command"), f"{key} command")
            if cmd not in command_ids:
                raise ValidationError(f"{key}: command '{cmd}' is not declared in 'commands'.")
            entry = {"id": _local_id(item.get("id"), key), "title": _text(item, "title", 80, True), "command": cmd}
            if need_context:
                ctx = item.get("context")
                if ctx not in CONTEXTS:
                    raise ValidationError(f"context_menus: context must be one of {', '.join(CONTEXTS)}.")
                entry["context"] = ctx
            items.append(entry)
        if items:
            if "register_menu" not in permissions:
                raise ValidationError(f"'{key}' needs the 'register_menu' permission.")
            out[key] = items
    if commands and "register_menu" not in permissions:
        raise ValidationError("'commands' need the 'register_menu' permission.")
    panels = []
    for item in c.get("sidebar_panels") or []:
        if not isinstance(item, dict):
            raise ValidationError("Each sidebar panel must be an object.")
        icon = item.get("icon") or "grid"
        if not isinstance(icon, str) or not ICONS_ALLOWED.match(icon):
            raise ValidationError("sidebar_panels: invalid icon name.")
        panels.append({"id": _local_id(item.get("id"), "sidebar panel"), "title": _text(item, "title", 40, True),
                       "icon": icon})
    if panels:
        if "register_sidebar" not in permissions:
            raise ValidationError("'sidebar_panels' need the 'register_sidebar' permission.")
        if len(panels) > 3:
            raise ValidationError("A plugin can add at most 3 sidebar panels.")
        out["sidebar_panels"] = panels
    sp = c.get("settings_page")
    if sp is not None:
        if not isinstance(sp, dict):
            raise ValidationError("'settings_page' must be an object.")
        fields = []
        for f in sp.get("fields") or []:
            if not isinstance(f, dict):
                raise ValidationError("Each settings field must be an object.")
            ftype = f.get("type")
            if ftype not in FIELD_TYPES:
                raise ValidationError(f"settings field type must be one of {', '.join(FIELD_TYPES)}.")
            entry = {"key": _local_id(f.get("key"), "settings field"), "type": ftype,
                     "label": _text(f, "label", 80, True), "help": _text(f, "help", 300)}
            default = f.get("default")
            if ftype == "bool":
                entry["default"] = bool(default)
            elif ftype == "number":
                entry["default"] = float(default) if isinstance(default, (int, float)) else 0.0
                for b in ("min", "max"):
                    if isinstance(f.get(b), (int, float)):
                        entry[b] = float(f[b])
            elif ftype == "select":
                opts = f.get("options")
                if not isinstance(opts, list) or not opts or not all(isinstance(o, str) for o in opts):
                    raise ValidationError("select fields need a list of text 'options'.")
                entry["options"] = [o[:80] for o in opts[:50]]
                entry["default"] = default if default in entry["options"] else entry["options"][0]
            else:
                entry["default"] = str(default or "")[:1000]
            fields.append(entry)
        if len({x["key"] for x in fields}) != len(fields):
            raise ValidationError("settings field keys must be unique.")
        out["settings_page"] = {"title": _text(sp, "title", 60) or "Settings", "fields": fields}
    return out


def validate_permission_details(details, permissions: list[str]) -> dict:
    """Validated ``permission_details``: a reason per permission, folders for ``access_filesystem`` and
    host names for ``access_network``. Required for ``access_filesystem`` (the user must see which folders)."""
    if details is None:
        details = {}
    if not isinstance(details, dict):
        raise ValidationError("'permission_details' must be an object.")
    out: dict = {}
    for perm, d in details.items():
        if perm not in permissions:
            raise ValidationError(f"permission_details: '{perm}' is not a requested permission.")
        if not isinstance(d, dict):
            raise ValidationError(f"permission_details.{perm} must be an object.")
        unknown = set(d) - {"reason", "paths", "hosts"}
        if unknown:
            raise ValidationError(f"permission_details.{perm}: unknown field(s) {', '.join(sorted(unknown))}.")
        entry: dict = {"reason": _text(d, "reason", 300)}
        if "paths" in d:
            if perm != "access_filesystem":
                raise ValidationError("'paths' is only allowed for access_filesystem.")
            entry["paths"] = _fs_paths(d["paths"])
        if "hosts" in d:
            if perm != "access_network":
                raise ValidationError("'hosts' is only allowed for access_network.")
            hosts = d["hosts"]
            if not isinstance(hosts, list) or len(hosts) > 20 or not all(
                    isinstance(h, str) and _HOST.match(h) for h in hosts):
                raise ValidationError("permission_details.access_network.hosts must be a list of host names.")
            entry["hosts"] = list(dict.fromkeys(h.lower() for h in hosts))
        out[perm] = entry
    if "access_filesystem" in permissions and not (out.get("access_filesystem") or {}).get("paths"):
        raise ValidationError("access_filesystem needs permission_details.access_filesystem.paths "
                              "(the folders the plugin wants to use).")
    return out


_HOST = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$", re.IGNORECASE)


def _fs_paths(paths) -> list[dict]:
    if not isinstance(paths, list) or not paths or len(paths) > MAX_FS_PATHS:
        raise ValidationError(f"access_filesystem.paths must list 1 to {MAX_FS_PATHS} folders.")
    out = []
    for item in paths:
        if not isinstance(item, dict):
            raise ValidationError("Each access_filesystem path must be an object with 'path' and 'access'.")
        raw = item.get("path")
        access = item.get("access", "read")
        if access not in FS_ACCESS:
            raise ValidationError(f"access_filesystem: access must be one of {', '.join(FS_ACCESS)}.")
        if not isinstance(raw, str) or len(raw) > 200 or "\x00" in raw:
            raise ValidationError("access_filesystem: invalid path.")
        norm = raw.replace("\\", "/").rstrip("/")
        root, _, rest = norm.partition("/")
        parts = [x for x in rest.split("/") if x]
        if root not in FS_ROOTS or any(x in (".", "..") or ":" in x for x in parts):
            raise ValidationError(f"access_filesystem: '{raw}' must start with one of {', '.join(FS_ROOTS)} "
                                  "and stay inside it.")
        if root == "$HOME" and not parts:
            raise ValidationError("access_filesystem: the whole home folder cannot be requested; name a subfolder.")
        out.append({"path": "/".join([root, *parts]), "access": access})
    return out


def validate(data) -> Manifest:
    """Validate a parsed manifest. Raises :class:`ValidationError` with a readable message."""
    if not isinstance(data, dict):
        raise ValidationError("The manifest must be a JSON object.")
    pid = data.get("id")
    if not isinstance(pid, str) or not _ID.match(pid) or len(pid) > 100:
        raise ValidationError("Manifest 'id' must be a reverse-DNS name such as com.example.myplugin.")
    version = data.get("version")
    if not isinstance(version, str) or not _SEMVER.match(version):
        raise ValidationError("Manifest 'version' must be a semantic version such as 1.0.0.")
    api = data.get("api_version")
    if api != API_VERSION:
        raise ValidationError(f"This plugin needs plugin API {api}; Termora supports API {API_VERSION}.")
    entry = data.get("entry")
    if not isinstance(entry, str) or not entry.endswith(".py"):
        raise ValidationError("Manifest 'entry' must be a .py file inside the plugin.")
    ep = PurePosixPath(entry.replace("\\", "/"))
    if ep.is_absolute() or ".." in ep.parts or ep.parts[0].endswith(":") or len(entry) > 200:
        raise ValidationError("Manifest 'entry' must be a relative path inside the plugin.")
    perms = data.get("permissions") or []
    if not isinstance(perms, list) or not all(isinstance(p, str) for p in perms):
        raise ValidationError("Manifest 'permissions' must be a list of names.")
    unknown = [p for p in perms if p not in PERMISSIONS]
    if unknown:
        raise ValidationError(f"Unknown permission(s): {', '.join(unknown)}.")
    hooks = data.get("hooks") or []
    if not isinstance(hooks, list) or not all(isinstance(h, str) for h in hooks):
        raise ValidationError("Manifest 'hooks' must be a list of names.")
    bad = [h for h in hooks if h not in HOOKS]
    if bad:
        raise ValidationError(f"Unknown hook(s): {', '.join(bad)}.")
    homepage = _text(data, "homepage", 300)
    if homepage and not homepage.startswith(("https://", "http://")):
        raise ValidationError("Manifest 'homepage' must be an http(s) URL.")
    return Manifest(id=pid, name=_text(data, "name", 60, True), version=version, api_version=api,
                    entry=str(ep), description=_text(data, "description", 1000), author=_text(data, "author", 100),
                    homepage=homepage, permissions=list(dict.fromkeys(perms)), hooks=list(dict.fromkeys(hooks)),
                    contributes=validate_contributions(data.get("contributes"), perms),
                    permission_details=validate_permission_details(data.get("permission_details"), perms), raw=data)


def parse(text: str | bytes) -> Manifest:
    if isinstance(text, bytes):
        if len(text) > MAX_MANIFEST_BYTES:
            raise ValidationError("The manifest is too large.")
        text = text.decode("utf-8-sig", "strict")
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValidationError(f"The manifest is not valid JSON: {e}") from None
    return validate(data)


def load_dir(folder: Path) -> Manifest:
    p = Path(folder) / MANIFEST_NAME
    if not p.is_file():
        raise ValidationError(f"{MANIFEST_NAME} not found in {folder}.")
    m = parse(p.read_bytes())
    entry = (Path(folder) / m.entry).resolve()
    if Path(folder).resolve() not in entry.parents or not entry.is_file():
        raise ValidationError(f"The entry file {m.entry} is missing.")
    return m


def inspect_zip(path: Path) -> tuple[Manifest, list[zipfile.ZipInfo]]:
    """Validate a plugin ZIP *without extracting it*: manifest, sizes, and that every member stays inside
    the plugin folder (no absolute paths, no "..", no symlinks)."""
    path = Path(path)
    if not path.is_file():
        raise ValidationError(f"{path} does not exist.")
    if path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValidationError("The plugin archive is larger than 20 MB.")
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ValidationError("The file is not a valid ZIP archive.") from None
    with zf:
        members = zf.infolist()
        if len(members) > MAX_FILES:
            raise ValidationError(f"The plugin contains more than {MAX_FILES} files.")
        prefix = _common_root(members)
        total = 0
        for info in members:
            name = info.filename.replace("\\", "/")
            pp = PurePosixPath(name)
            if pp.is_absolute() or ".." in pp.parts or (pp.parts and pp.parts[0].endswith(":")):
                raise ValidationError(f"Unsafe path in the archive: {info.filename}")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValidationError(f"Symbolic links are not allowed in plugins: {info.filename}")
            if info.file_size > MAX_FILE_BYTES:
                raise ValidationError(f"{info.filename} is larger than 10 MB.")
            total += info.file_size
            if total > MAX_ARCHIVE_BYTES * 3:
                raise ValidationError("The plugin is too large when extracted.")
        try:
            raw = zf.read(prefix + MANIFEST_NAME)
        except KeyError:
            raise ValidationError(f"{MANIFEST_NAME} not found at the root of the archive.") from None
        m = parse(raw)
        if prefix + m.entry not in {i.filename.replace("\\", "/") for i in members}:
            raise ValidationError(f"The entry file {m.entry} is missing from the archive.")
    return m, members


def _common_root(members: list[zipfile.ZipInfo]) -> str:
    """Where the plugin starts inside the archive: "" when the manifest is at the root, or "folder/" when
    the whole plugin sits in one top-level folder (what "Send to → Compressed folder" produces)."""
    names = {i.filename.replace("\\", "/") for i in members if i.filename}
    if MANIFEST_NAME in names:
        return ""
    tops = {n.split("/", 1)[0] for n in names}
    if len(tops) == 1:
        folder = next(iter(tops)) + "/"
        if folder + MANIFEST_NAME in names:
            return folder
    return ""


def archive_root(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        return _common_root(zf.infolist())
