# Plugin security

This page lists what protects you from a plugin, and what does not.

## Threat model

A plugin may be buggy or malicious. A registry entry may be wrong, and a GitHub account or release may be
compromised. Termora must not leak credentials, must not run code it has not verified, and must not suggest
isolation it does not have.

## Layers

| Layer | Protection | Where |
|---|---|---|
| Transport | HTTPS only with certificate verification. Per-purpose host allow-lists (catalog: `api.github.com`, `raw.githubusercontent.com`. Downloads: `api.github.com`, `github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com`). **Every redirect hop is re-checked.** No credentials, no token, no cookies. | `github_client.py`, `registry_config.py` |
| Catalog | schema + rules (`catalog_schema.py`), duplicate ids dropped, Official entries only from approved owners, a broken catalog never replaces the cached one | `catalog_client.py` |
| Release | exact tag, not a draft, exactly one asset with the pinned name, fully uploaded, size limit, GitHub's digest must match | `release_client.py` |
| Integrity | SHA-256 of the downloaded bytes == the digest pinned in the catalog (constant-time). One changed byte means rejection | `package_verifier.py` |
| Package | ZIP checked before extraction and again during it: no absolute paths, `..`, drive letters, symlinks, encrypted or duplicate members, or control characters. Limits: 20 MB archive, 500 files, 10 MB per file, 60 MB extracted | `manifest.inspect_zip`, `package_verifier`, `lifecycle.stage_zip` |
| Metadata | the package manifest must equal the registry entry (id, version, API, permissions, hooks, folders). The package alone is never trusted | `check_manifest_matches` |
| Install | staging folder + atomic rename, previous version kept, DB transaction with file rollback, automatic rollback when an update fails to start, never replaces a sideloaded plugin | `store_service.commit` |
| Consent | permission review before install, NEW permissions after updates need approval, nothing granted by default, plugins disabled until enabled, revoke at any time | dialogs, `PluginPermissionManager` |
| Runtime | separate process, 256-bit launch token, length-limited frames (4 MiB), request timeouts, rate limit, a permission check on **every** API call, no Qt objects for plugins (declarative UI), every SSH command approved by the user | `app/plugins` |
| Secrets | plugins never receive passwords, private keys, key paths, API keys or tokens. The server data is an allow-list. Scrubbed environment | `api.py`, `process_host.py` |
| Policy | registry `blocked` entries cannot be installed or started (checked before every start). Without an OS sandbox, community plugins are blocked by default | `store_service.start_policy` |

## OS isolation: what is real

Plugin Store → plugin details → **Sandbox**, and Settings → **Security**, show the state on your computer.

### Linux with bubblewrap (verified sandbox)

When `bwrap` is installed and a probe sandbox starts (unprivileged user namespaces work), each plugin host
starts inside bubblewrap:

* **files**: an empty root with read-only system folders, the Python runtime or Termora folder (read-only),
  the plugin folder (read-only), its own data folder (read-write), a private `/tmp`, and only the folders you
  granted through `access_filesystem`. Your home folder, `~/.ssh`, Termora's database and the credential store
  are not mounted.
* **network**: a new network namespace without interfaces, unless `access_network` is granted. Termora reaches
  the plugin through a UNIX socket in a private (0700) folder that is mounted into the sandbox, with the same
  token check.
* **internet tunnels**: `open_public_tunnel` alone gives **no** network. The plugin serves on a Unix socket in a
  second private (0700) folder mounted at `/run/termora-tunnel` (`ctx.tunnel.socket_path()`); Termora listens
  on a random `127.0.0.1` port, points the tunnel program at it and forwards each connection to that socket
  (`app/plugins/tunnel_forwarder.py`). Before every connection Termora checks that the socket is a plain socket
  (not a link to another program's socket) and, with `SO_PEERCRED`, that the plugin's own process serves it.
  So the plugin can only put online what it serves itself, never a proxy to another local service. The
  forwarder stops with the tunnel, when the permission is taken back and when the plugin exits.
  With `access_network` too, or without bubblewrap (Windows, Linux without bubblewrap), Termora can only check
  that the port belongs to the plugin's process; a plugin could still forward other services through it, so the
  confirm dialog says: "This plugin also has network access, so Termora cannot fully check what it puts online.
  Only allow this for plugins you trust."
* **processes**: separate PID/IPC/UTS namespaces, `--die-with-parent`, `--new-session`, no capabilities,
  `no_new_privs`, 1 GB address-space limit.

`tests/plugin_store/test_sandbox.py::test_bubblewrap_blocks_files_and_network` checks this with a plugin that
tries to read a file outside its folders and to open a raw socket (bypassing the in-process guard). It runs on
the Linux CI, which installs `bubblewrap`. It is skipped on machines where bubblewrap cannot run.

### Linux without bubblewrap

rlimits, `no_new_privs`, parent-death signal. **Not a sandbox.** Install the `bubblewrap` package.
`TERMORA_PLUGIN_SANDBOX=off` disables bubblewrap for troubleshooting.

### Windows

A **Job Object** per plugin: killed with Termora, cannot start other programs, 512 MB memory limit, no
clipboard, desktop, display or system-parameter changes. This is lifecycle and resource control. **It is not a
security sandbox.** A plugin can read the files your Windows account can read and can open network
connections. The in-process network guard and import blocker are cooperative and native code can bypass them.

AppContainer was evaluated and is **not implemented**, for two reasons:

* the Python runtime, plugin and data folders would need ACL changes,
* AppContainers cannot connect to loopback servers without an administrator exemption, so the IPC would
  need inherited pipe handles and a custom `CreateProcess` path.

Because of this, the Plugin Store **blocks community plugins on Windows by default**. Settings → Community
plugins can allow reviewed (or all) community plugins. Each such plugin then needs an explicit
"runs without an OS sandbox" confirmation, recorded per plugin.

## What automated checks are not

Registry CI (schema, SHA-256, ZIP structure, manifest consistency, repository ownership) and the advisory pattern
scan check **consistency and integrity**, not safety. "Reviewed" means a maintainer read that version's code,
which is a human judgement. Install only plugins you trust.

## Revoking and reporting

* Revoke: Plugin Store → Installed → **Permissions** → untick or **Revoke all** (a running plugin restarts
  without them). Disable or Uninstall stop it completely.
* Report a malicious plugin: see the registry's `SECURITY.md` (private vulnerability report or an issue titled
  `Malicious plugin: <id>`). Maintainers set `"status": "blocked"`. On their next catalog refresh, Termora
  stops the plugin and will not start it again.

## Known limitations

* Windows has no OS-level file/network isolation for plugins (see above).
* `access_network` is all-or-nothing at the OS level. Declared hosts are informational.
* Official and bundled plugins run without a confirmation on Windows. Their protection is the review and the
  Official publisher check, not isolation.
* Plugins installed from a ZIP file (Settings → Plugins → Install from ZIP) are your explicit choice and are not
  subject to the community policy.
* GitHub's `immutable` release flag is reported but not required. The pinned SHA-256 protects against
  replaced assets either way.
