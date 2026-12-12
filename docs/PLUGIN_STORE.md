# Plugin Store

Sidebar → **SYSTEM → Plugin Store** (also: the grid button in the sidebar footer → *Plugin Store…*).

The store lists plugins from the **Termora Plugin Registry**, a public GitHub repository. Plugins are downloaded
from GitHub Releases, and Termora checks every byte against the registry before installing.

## Tabs

| Tab | |
|---|---|
| **Discover** | search, filters (All, Featured, Official, Community, Recently updated), categories. Click a card for details |
| **Installed** | every installed plugin (from the store, shipped with Termora, or from a ZIP): Enable/Disable, Update, Rollback, Repair, Reinstall, Permissions, Logs, Uninstall |
| **Updates** | available updates with the version change, new / removed permissions and release notes. Previous versions kept for rollback |
| **Developer** | create-plugin guide, manifest validator, submission generator, submission status |
| **Settings** | registry URL, automatic refresh, timeout, download limit, community plugin policy, sandbox status, cache |

The header shows **Online**, **Cached …** or **Offline (cached)**. Without internet the store shows the catalog
it last downloaded, and installed plugins keep working.

## Badges

* **Official**: published by Termora maintainers from an approved repository.
* **Community**: published by anyone through the registry.
* **Reviewed**: a maintainer read this version's code. **Unreviewed**: nobody did.
* **Deprecated**: still installable, no longer maintained. **Blocked**: reported as unsafe. It cannot be
  installed, and an installed copy is stopped.

## Installing a plugin

1. Click **Install** (or open the details first).
2. Termora downloads the ZIP from the plugin's pinned GitHub Release and verifies its SHA-256 and contents.
   Progress is shown. **Cancel** stops it, and nothing is installed.
3. **Review the permissions.** Each permission is described in plain words, for example *"Broadcast Command
   wants permission to execute commands on selected servers."* Folder access lists the folders it needs. Tick
   what you accept (low-risk permissions are pre-ticked, sensitive ones never are).
4. Click **Install**. The plugin is installed **disabled**. Click **Enable now** (or later in Installed) to
   start it.

## Community plugins

Whether community plugins can run depends on whether your computer has an OS sandbox for plugins:

* **Linux with bubblewrap**: yes. They run sandboxed (see [PLUGIN_SECURITY.md](PLUGIN_SECURITY.md)).
* **Windows, or Linux without bubblewrap**: blocked by default. Settings → *Community plugins when there is
  no OS sandbox* can allow reviewed community plugins, or all of them. You then confirm for each plugin that
  it runs without a sandbox.

## Updating

Updates appear in **Updates** (and as a notice after the automatic refresh). If an update requests new
permissions, they are marked **NEW** and are not granted until you approve them. Permissions you granted before
stay. If the new version fails to start, Termora restores the previous version automatically.

## Rollback, repair, reinstall

* **Rollback**: returns to the version kept by the last update. The current one is kept, so you can switch back.
* **Repair**: checks the installed files against what was verified at install time. If anything changed, it
  re-downloads the exact same version.
* **Reinstall**: re-downloads and reinstalls the installed version.

Settings, permissions and plugin data are kept in all three cases.

## Permissions

Installed → **Permissions**: tick or untick, or **Revoke all**. A running plugin restarts with the new
permissions. The same controls are in Settings → Plugins.

## Logs

Installed → **Logs**: the plugin's own log, runtime events (started, stopped, crashed, blocked, with the sandbox
level) and the install history. **Export…** saves everything as a text file.

## Settings

* **Registry URL**: `https://raw.githubusercontent.com/Tanvir-yzu/Termora-Plugin-Registry/main/catalog/v1/index.json`
  by default. Any public GitHub repository with the same layout works (`raw.githubusercontent.com/...` or
  `github.com/.../blob/...` URLs).
* **Refresh**: automatic refresh every N hours (default 12), at start-up and when you open the store.
* **Network timeout** and **maximum download** (up to 20 MB).
* **Cache**: shows the cached catalog and its size. **Clear cache** removes images, leftover downloads and the
  cached catalog. Installed plugins are not affected.

## Troubleshooting

| Message | Meaning |
|---|---|
| GitHub rate limit | GitHub allows about 60 anonymous API requests per hour per IP. Termora falls back to `raw.githubusercontent.com` and the cache. Try later |
| SHA-256 mismatch / package rejected | the downloaded file is not the one the registry pinned. Nothing was installed. Report it to the registry |
| Release not found | the publisher has not published (or removed) the pinned release |
| Not compatible | the plugin needs a newer Termora, another platform, or another plugin first |
| Installed from a ZIP file | uninstall the sideloaded copy before installing the registry version |
