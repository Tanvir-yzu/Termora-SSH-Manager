# Plugin Store plugins (not bundled)

Official Termora plugins that are published **only** through the Plugin Store. Unlike
`resources/plugins/`, these folders are not shipped inside the Termora installer.

| Folder | Plugin id | Release tag |
|---|---|---|
| `hello_world` | `com.termora.helloworld` | `plugin-hello-world-v<version>` |
| `live_share` | `com.tanvir.live_share` | `plugin-live-share-v<version>` |
| `number_game` | `com.tanvir.number_game` | `plugin-number-game-v<version>` |
| `tic_tac_toe` | `com.tanvir.tic_tac_toe` | `plugin-tic-tac-toe-v<version>` |
| `typing_speed` | `com.tanvir.typing_speed` | `plugin-typing-speed-v<version>` |

To release a version:
1. Bump `version` in the plugin's `termora-plugin.json`.
2. Push the tag `plugin-<name>-v<version>`. `.github/workflows/plugin-release.yml` builds the reproducible ZIP
   (without `tests/`) and attaches it to the release.
3. Pin tag, asset name and SHA-256 in `catalog/v1/official.json` of Termora-Plugin-Registry, and in the copy
   under `registry/Termora-Plugin-Registry/`.

`tests/plugin_store/test_registry_scaffold.py` fails when a pinned digest no longer matches these sources.
These folders replace the ZIPs in `Free_Plugins/`, which are kept as the original uploads.
