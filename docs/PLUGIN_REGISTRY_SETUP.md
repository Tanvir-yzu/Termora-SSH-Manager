# Setting up the plugin registry repository

Termora's default registry is `https://github.com/Tanvir-yzu/Termora-Plugin-Registry`.

**Status (2026-12-12): set up and live.** The repository is public, the scaffold is pushed, workflows default to a
read-only token, private vulnerability reporting is on, and Broadcast Command 1.1.0 is published
(`plugin-broadcast-command-v1.1.0`, verified with `validate-release` and a real install from Termora). The steps
below document how it was done (and how to set up another registry). The scaffold source stays in this repository
under `registry/Termora-Plugin-Registry/`. Keep both copies' `catalog/` in sync, or edit the registry repository
only and copy back.

Not done yet: branch protection for `main` (step 3) and GitHub's immutable releases setting for this repository.

## 1. Create the repository

1. On GitHub: **New repository** → owner `Tanvir-yzu`, name `Termora-Plugin-Registry`, **Public**, no README
   (the scaffold has one).
2. Settings → General → *Pull Requests*: allow squash merging.
3. Settings → Actions → General:
   * *Workflow permissions*: **Read repository contents** (the workflows ask for write access only where
     needed).
   * *Fork pull request workflows*: require approval for first-time contributors.
4. Settings → Code security: enable **Private vulnerability reporting** (used by `SECURITY.md`).

## 2. Push the scaffold

From this repository (Git Bash or any shell):

```bash
cp -r "registry/Termora-Plugin-Registry" /tmp/Termora-Plugin-Registry
cd /tmp/Termora-Plugin-Registry
git init -b main
git add .
git commit -m "Termora Plugin Registry: catalog v1, schemas, policies, workflows"
git remote add origin https://github.com/Tanvir-yzu/Termora-Plugin-Registry.git
git push -u origin main
```

(PowerShell: `Copy-Item -Recurse "registry\Termora-Plugin-Registry" $env:TEMP\Termora-Plugin-Registry`.)

## 3. Protect `main`

Settings → Branches → add a rule (or ruleset) for `main`:

* require a pull request with 1 approval,
* require status checks: **Validate submission / validate**,
* require review from Code Owners (`.github/CODEOWNERS`),
* allow **GitHub Actions** to bypass the rule (or the `build-catalog` workflow cannot push `index.json`).
  Alternative: keep the rule strict and regenerate `index.json` locally (`python tools/registry_tools.py
  build-catalog`) in each maintainer pull request. `validate-catalog` fails while it is out of date.

## 4. Publish the first Official plugin (Broadcast Command)

The scaffold's `official.json` already contains Broadcast Command 1.1.0, pinned to:

* repository `Tanvir-yzu/Termora-SSH-Manager`,
* tag `plugin-broadcast-command-v1.1.0`,
* asset `broadcast-command-1.1.0.zip`,
* SHA-256 `8b221090515ebc550e03eda409053a0bcfe1c92e71253d98a126202e933fd976` (4410 bytes).

That release must exist before Termora can install it. In the Termora repository:

```bash
git tag plugin-broadcast-command-v1.1.0
git push origin plugin-broadcast-command-v1.1.0
```

The `Plugin release` workflow builds the same bytes and attaches them. Check that the SHA-256 printed in the
workflow summary equals the one above. If you change anything in `resources/plugins/broadcast_command` first,
rebuild with `scripts/build_plugin_package.py` and update `official.json` and `index.json`.

## 5. Verify

* Registry → Actions → **Validate release** → Run workflow with the four values above. It must pass.
* Termora → Plugin Store → **Refresh**. Broadcast Command appears as *Official · Reviewed*. Install it: the
  download, SHA-256 check and permission review run against the real GitHub release.

## Using another registry

Any public GitHub repository with the same layout works. Point Termora at it in Plugin Store → Settings →
Registry URL, for example:

```
https://raw.githubusercontent.com/<owner>/<repo>/<branch>/catalog/v1/index.json
```

Official entries are accepted only from the owners in Termora's built-in list (`OFFICIAL_OWNERS` in
`app/services/plugin_store/registry_config.py`). A custom registry cannot mark its own plugins Official.

## Maintenance

| Task | How |
|---|---|
| review a submission | read the code at the pinned tag. CI output shows SHA-256, ZIP and manifest results and the advisory scan |
| accept | `python tools/registry_tools.py promote submissions/<id>.json --verification reviewed` → commit → merge |
| deprecate / block | set `status` + `status_message` in `official.json` / `community.json` → merge (index rebuilt automatically) |
| weekly integrity check | `Validate release` runs `verify-all` every Monday and re-downloads every published package |
| add an Official publisher | `policies/permissions.json` → `official_publishers` **and** Termora's `OFFICIAL_OWNERS` (new Termora release) |
