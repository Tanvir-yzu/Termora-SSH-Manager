# Publishing plugins

Two channels publish into the same registry (`Tanvir-yzu/Termora-Plugin-Registry`):

| | Official | Community |
|---|---|---|
| Who | Termora maintainers | anyone |
| Repository owner | an account in the registry's `policies/permissions.json` → `official_publishers` | your own public GitHub account |
| Catalog file | `catalog/v1/official.json` (edited by maintainers) | `submissions/<id>.json` → promoted into `catalog/v1/community.json` |
| Review | always `reviewed` | `reviewed` or `unreviewed`, decided by a maintainer |
| Termora | always allowed to run | blocked without an OS sandbox unless the user allows it |

In both channels every version is a GitHub Release with the ZIP attached, and the catalog pins **tag + asset
name + SHA-256**.

## Official plugins (maintainers)

Example: Broadcast Command, which lives in this repository under `resources/plugins/broadcast_command`.

1. Bump `version` in the plugin's `termora-plugin.json` and update its README changelog.
2. Build it locally to see the digest:
   ```bash
   python scripts/build_plugin_package.py resources/plugins/broadcast_command \
       --name broadcast-command --tag-prefix plugin-broadcast-command-v --out dist/plugins
   ```
3. Commit, then tag and push:
   ```bash
   git tag plugin-broadcast-command-v1.1.0
   git push origin plugin-broadcast-command-v1.1.0
   ```
   `.github/workflows/plugin-release.yml` rebuilds the ZIP reproducibly (and rebuilds it a second time to
   prove the build is reproducible), checks that the tag version equals the manifest version, and attaches
   `broadcast-command-1.1.0.zip` and its `.sha256` to the release. It never replaces an existing asset.
4. In the registry repository, open a pull request that updates the entry in `catalog/v1/official.json`
   (`version`, `release.tag`, `release.asset`, `release.sha256`, `release.size`, `changelog`, `updated_at`,
   permissions if changed). The CI validates it. After the merge, `build-catalog` regenerates `index.json`.
5. Optional: run **Actions → Validate release** in the registry with the tag, asset and SHA-256.

`tests/plugin_store/test_registry_scaffold.py` checks that the Official Broadcast entry in the scaffold matches
the reproducible build of the bundled sources. Update both together.

## Community plugins

Step by step (also in the registry's `CONTRIBUTING.md`):

1. **Repository**: a public GitHub repository you own with `termora-plugin.json` and your code.
2. **Manifest**: validate it in Termora → Plugin Store → Developer → *Manifest validator*.
3. **Release**: create a GitHub Release (tag e.g. `v1.0.0`).
4. **ZIP**: attach the plugin ZIP to the release. Never replace it later.
5. **SHA-256**: Developer → *Submit plugin* → *Check ZIP* computes it (or `sha256sum`, `Get-FileHash`).
6. **Pull request**: *Submit plugin* generates `submissions/<id>.json`. *Open GitHub to submit* opens
   GitHub's editor for that file (GitHub forks the registry for you). Commit and open the pull request with the
   `plugin-submission` template.
7. **GitHub Actions** validates the submission: schema, id, versions, permission rules, repository ownership,
   release and asset availability, SHA-256, ZIP structure, manifest consistency, plus an advisory scan. The
   workflow runs the **base branch's** tools against your files without secrets, and community pull requests
   may only touch `submissions/`.
8. **Review**: a maintainer reads the code.
9. **Merge**: the maintainer promotes the submission:
   `python tools/registry_tools.py promote submissions/<id>.json --verification reviewed` and commits.
10. **Catalog**: `build-catalog` regenerates `index.json`. Users see the plugin after their next refresh.

Check progress in Developer → **Submission status** (enter your GitHub user name).

## Updating a plugin

Publish a new release, then submit a new version of the same submission file (community) or edit
`official.json` (Official). The version must increase and the repository must stay the same. New permissions
are highlighted to reviewers, and users have to approve them again.

## Deprecating and blocking

Maintainers set `"status": "deprecated"` or `"blocked"` with a `status_message` and rebuild the catalog. See
the registry's `policies/publishing-policy.md` and `SECURITY.md`.
