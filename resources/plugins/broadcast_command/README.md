# Broadcast Command (example Termora plugin)

Runs one command on several SSH servers and shows each server's output and result in its own tab.

* Choose servers in the checklist (or right-click a server in the Server Manager → **Add to Broadcast**).
* Enter a single-line command and click **Run on selected servers**.
* Termora shows the command and every server and asks you to approve the run; dangerous commands are flagged
  and need an extra confirmation. Nothing runs without your approval.
* Each server gets a tab with ✓ / ✗ / ■ status, the exit code and the output. **Cancel** stops the run.

Permissions: `read_servers`, `execute_command`, `register_sidebar`, `register_menu`, `show_notifications`.
Commands run through Termora's own SSH service (your saved credentials and host-key checks); the plugin never
sees passwords or keys.

## Version history

* **1.1.0**: declares `register_settings` for its settings page and explains each permission
  (`permission_details`). Published in the Termora Plugin Registry as an Official plugin.
* **1.0.0**: first version (bundled with Termora).

## Packaging for the Plugin Registry

The plugin is published from this repository as a GitHub Release asset:

```bash
python scripts/build_plugin_package.py resources/plugins/broadcast_command \
    --name broadcast-command --tag-prefix plugin-broadcast-command-v --out dist/plugins
```

The ZIP is reproducible: the same sources always give the same SHA-256. Pushing the tag
`plugin-broadcast-command-v<version>` runs `.github/workflows/plugin-release.yml`, which builds the ZIP, checks it
and attaches it to that release. The registry entry (`catalog/v1/official.json` in Termora-Plugin-Registry) pins
the tag, the asset name and the SHA-256 the script prints.

The plugin contains no credentials. Server data comes from Termora's allow-listed `read_servers` API, and commands
run through Termora's SSH service after you approve them.
