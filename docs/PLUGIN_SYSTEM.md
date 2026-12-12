# Plugin system and Plugin Store: architecture

Termora's plugin system has two layers:

* the **plugin runtime** (`app/plugins/`, migration v10): plugins run as separate processes, talk to Termora over
  authenticated JSON-RPC, and use only the permissions the user granted. See [PLUGINS.md](PLUGINS.md) for
  using and writing plugins.
* the **Plugin Store** (`app/services/plugin_store/`, migration v11): a client for a public GitHub repository
  (the *registry*) that lists plugins. It downloads pinned GitHub Release assets, verifies them and installs
  them through the runtime.

Related documents: [PLUGIN_STORE.md](PLUGIN_STORE.md) (for users) · [PLUGIN_SECURITY.md](PLUGIN_SECURITY.md) ·
[PLUGIN_DEVELOPER_GUIDE.md](PLUGIN_DEVELOPER_GUIDE.md) · [PLUGIN_PUBLISHING_GUIDE.md](PLUGIN_PUBLISHING_GUIDE.md) ·
[PLUGIN_REGISTRY_SETUP.md](PLUGIN_REGISTRY_SETUP.md).

## Overview

```
Termora (desktop)
 ├─ Plugin Store page (app/ui/pages/plugin_store_page.py, app/ui/components/plugin_store/)
 │    └─ PluginStoreService (store_service.py)
 │         ├─ CatalogClient ── HTTPS ──► api.github.com /repos/{o}/{r}/contents/catalog/v1/index.json
 │         │                              (fallback raw.githubusercontent.com, ETag, offline cache)
 │         ├─ ReleaseClient ── HTTPS ──► api.github.com /repos/{o}/{r}/releases/tags/{tag}
 │         ├─ DownloadManager ─ HTTPS ─► api.github.com /repos/{o}/{r}/releases/assets/{id}
 │         │                              → 302 → objects / release-assets.githubusercontent.com
 │         ├─ package_verifier (SHA-256, ZIP structure, manifest == registry entry, compatibility)
 │         ├─ CacheManager + StoreRepository (SQLite v11, image cache on disk)
 │         └─ PluginManager (app/plugins) ── atomic install, permissions, runtime, rollback
 └─ Plugin runtime: one process per plugin (termora-plugin-host)
      token-authenticated JSON-RPC over loopback TCP, or a UNIX socket inside the Linux bubblewrap sandbox
```

GitHub is the only backend. There is no Termora server, no account and no token. When GitHub cannot be reached,
the store shows the last validated catalog from SQLite, and installed plugins keep working.

## Modules

| Module | Responsibility |
|---|---|
| `registry_config.py` | registry URL parsing (raw / blob URLs), host allow-lists per purpose, Official publishers |
| `github_client.py` | HTTPS-only client: timeouts, retries with back-off, ETag, rate-limit detection, redirect checks on every hop, size limits, cancellation, progress |
| `catalog_schema.py` | catalog and entry validation (mirrors `schemas/*.schema.json`), SemVer, compatibility |
| `catalog_client.py` | fetch order API → raw → cache. Never overwrites a good cache with a bad catalog |
| `release_client.py` | exact tag, asset name, size, GitHub's own digest. Builds the download URL itself |
| `download_manager.py` | streamed, hashed, size-limited downloads into a private temporary folder |
| `package_verifier.py` | SHA-256 (constant-time), ZIP checks, manifest vs entry, dependencies, folder digest for Repair |
| `cache_manager.py` | catalog cache (SQLite), images (allow-listed hosts, ≤ 1 MB, image signatures) |
| `repository.py` | SQLite tables of migration v11 |
| `store_service.py` | the facade: list, policy, prepare, commit, rollback, repair, reinstall, uninstall |
| `submission.py` | Developer Center: package inspection, submission JSON, submission status |
| `app/plugins/sandbox.py` | sandbox capability detection, bubblewrap launch plan |
| `app/plugins/monitor.py` | `PluginCrashMonitor` (runtime events) and `PluginLogManager` (logs, export) |

The runtime classes the specification names map to existing code: `PluginProcessHost` → `process_host.py`
(`PluginProcess`), `PluginRuntimeManager` → `runtime.py`, `PluginPermissionManager` → `registry.py`,
`PluginAPI` → `api.py`, `PluginLifecycleManager` → `lifecycle.py`.

## Install and update workflow

1. **Fetch catalog**: validated entries only. Duplicate ids are all dropped. An Official claim from a
   non-approved owner is rejected.
2. **Display**: Discover lists entries with trust badges and the actions allowed on this computer.
3. **Select**: the user clicks Install / Update.
4. **Prepare** (worker thread, nothing installed yet):
   blocked? → policy (community plugins without an OS sandbox) → may it replace what is installed (same
   repository; never a sideloaded ZIP; no downgrade) → compatibility (plugin API, Termora version, platform,
   dependencies) → **release lookup** (exact tag, asset name, size, GitHub digest) → **download** (allow-listed
   redirects, size limit, progress, cancel) → **verify** (SHA-256, ZIP structure, manifest == entry).
5. **Permission review**: every permission in plain words, with reasons, folders, NEW markers for updates,
   removed permissions, the sandbox status, and an extra confirmation for community plugins without a sandbox.
6. **Commit** (GUI thread): stop the plugin → extract into a staging folder (path checks again, the extracted
   manifest must equal the verified one) → swap folders by rename, keeping the previous version in
   `plugins/previous/<id>` → write `plugins` + `plugin_permissions` + `installed_plugins` in one transaction (on
   failure the files are put back) → apply the user's permission decisions → record history.
7. **Start**: a new plugin stays **disabled** until the user enables it. An update restarts the plugin only if
   it was enabled. If the updated version then fails to start, the previous version is **restored
   automatically** (`auto-rollback` in the history).

Rollback swaps the kept previous version back in (and can itself be undone). Repair compares the installed
files with the digest recorded at install time and re-downloads the exact pinned version. Reinstall always
re-downloads it. Both use the catalog entry, or rebuild it from the recorded provenance when the catalog has
moved on.

## Database (migration v11, additive)

| Table | Content |
|---|---|
| `plugin_sources` | registries (the Settings URL is the default) with ETag, last fetch / success / error |
| `plugin_catalog_cache` | last valid catalog per source, one row per plugin (FK → source, cascade) |
| `installed_plugins` | store provenance: channel, review state, repository, tag, asset, SHA-256, folder digest, previous version, acknowledgement (FK → `plugins`, cascade) |
| `plugin_install_history` | every install / update / rollback / auto-rollback / repair / reinstall / uninstall, success or failure |
| `plugin_runtime_logs` | started / stopped / crashed / failed / blocked with the sandbox level |
| `plugin_permissions.scope` | new column (default `''`) for permission scopes |

The v10 tables (`plugins`, `plugin_permissions`, `plugin_settings`, `plugin_logs`) are unchanged. Catalog data
is kept apart from install records. `Database.downgrade(10)` reverses v11 without touching v10 data. Backups
include the new tables.

## Settings keys

`plugin_store_registry_url`, `plugin_store_auto_refresh`, `plugin_store_refresh_hours`, `plugin_store_timeout`,
`plugin_store_max_download_mb` (≤ 20), `plugin_store_community_policy` (`block` | `allow_reviewed` |
`allow_all`), `plugin_store_show_unreviewed`, `plugin_store_github_user`, `plugin_sandbox_enabled`.

## Tests

`tests/plugin_store/` (86 tests): a local fake GitHub (contents API, raw, releases, asset redirects), real plugin
processes and a real `MainWindow`.

* `test_github.py`: registry URLs, allow-lists, ETag, invalid JSON, offline, rate limit, retries, release
  lookup, redirects, size limits
* `test_install.py`: install, SHA-256 mismatch, traversal, symlinks, invalid manifest, oversized,
  incompatible, blocked, sideload protection, atomicity, update / rollback / auto-rollback, repair, policy
* `test_sandbox.py`: capability detection, bubblewrap command, scopes, `register_settings`, the crash
  monitor, and real bubblewrap enforcement on Linux (skipped where bubblewrap cannot run)
* `test_database.py`: v10 → v11 upgrade with data, cascades, downgrade, backup
* `test_registry_scaffold.py`: scaffold ↔ Termora agreement, the reproducible Official package, the registry
  tools
* `test_ui.py`: discovery, search, details, install dialog, permission review and revoke, updates, offline
  and error states, Developer Center
