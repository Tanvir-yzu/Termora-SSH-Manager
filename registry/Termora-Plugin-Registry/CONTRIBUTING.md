# Submitting a community plugin

Thank you for building a Termora plugin. To learn how to write one, read the plugin developer guide
(`docs/PLUGIN_DEVELOPER_GUIDE.md` in the Termora repository). This page covers publishing.

## 1. Prepare the plugin repository

1. Create a **public** GitHub repository that you own, for example `github.com/you/termora-uptime`.
2. Put `termora-plugin.json` and your Python entry file at its root (or in one top-level folder).
3. In Termora, check the manifest under **Plugin Store → Developer → Manifest validator**.

## 2. Build the ZIP and create a GitHub Release

1. Zip the plugin folder (the manifest at the root of the ZIP). Include source files only: no `.pyc`, no
   binaries, no secrets.
2. Create a release whose tag names the version, e.g. `v1.0.0`, and attach the ZIP, e.g.
   `termora-uptime-1.0.0.zip`.
3. Do not replace the asset later. To fix something, publish a new version. If you can, turn on GitHub's
   *immutable releases* for the repository.
4. Calculate the SHA-256 of the exact file you uploaded:

   ```bash
   python tools/registry_tools.py sha256 termora-uptime-1.0.0.zip
   # or: sha256sum termora-uptime-1.0.0.zip   /   Get-FileHash -Algorithm SHA256 termora-uptime-1.0.0.zip
   ```

   You can also run **Actions → Validate release** in this repository. It downloads your release and prints
   the hash.

## 3. Write the submission

Create `submissions/<plugin-id>.json`, for example `submissions/com.example.uptime.json`:

```json
{
  "id": "com.example.uptime",
  "name": "Uptime",
  "description": "Shows the uptime of your servers.",
  "version": "1.0.0",
  "author": "Your Name",
  "publisher": {"name": "Your Name", "github": "you"},
  "repository": "https://github.com/you/termora-uptime",
  "release": {"tag": "v1.0.0", "asset": "termora-uptime-1.0.0.zip",
              "sha256": "<64 lowercase hex characters>", "size": 4096},
  "category": "monitoring",
  "tags": ["uptime", "servers"],
  "icon": "",
  "screenshots": [],
  "changelog": "First release.",
  "license": "MIT",
  "min_termora_version": "1.0.0",
  "api_version": 1,
  "platforms": ["windows", "linux"],
  "permissions": ["read_servers", "execute_command", "register_sidebar"],
  "permission_details": {"execute_command": {"reason": "Runs `uptime` on the servers you select."}},
  "hooks": [],
  "dependencies": []
}
```

Rules (checked automatically):

* The `repository` owner must be your GitHub account (`publisher.github`).
* `id`, `version`, `api_version`, `permissions` and `hooks` must match the `termora-plugin.json` inside the ZIP.
* High-risk permissions need a `reason` (`policies/permissions.json` → `reason_required`).
  `access_filesystem` must list the folders it needs.
* An update must come from the same repository, with a higher version.
* You cannot set `channel`, `verification`, `status` or `featured`. Maintainers decide those.

Termora's **Developer → Submit plugin** page can generate this file from your ZIP.

## 4. Open the pull request

Open a pull request that adds **only** your submission file. Use the template:
`?template=plugin-submission.md`. GitHub Actions then:

1. validates the file against `schemas/submission.schema.json` and the rules above,
2. downloads the release asset from GitHub and verifies its SHA-256 and size,
3. checks the ZIP structure (no path traversal, no symlinks, size limits) and the manifest,
4. runs an **advisory** pattern scan that tells reviewers where to look.

None of these checks approves your plugin. A maintainer reviews the code. If it is accepted, they move the
entry into `catalog/v1/community.json` as `reviewed` or `unreviewed`, and the catalog is rebuilt. Users see the
plugin after their next catalog refresh.

## Updates

Publish a new release and open a new pull request with the updated submission file (new `version`, `release`
and `sha256`). New permissions are flagged in the review, and Termora asks users to approve them again.
