<!--
Use this template for a community plugin submission:
https://github.com/Tanvir-yzu/Termora-Plugin-Registry/compare/main...YOUR-BRANCH?template=plugin-submission.md
-->

## Plugin submission

- **Plugin id:** `com.example.myplugin`
- **Version:** `1.0.0`
- **Repository:** https://github.com/OWNER/REPO
- **Release:** https://github.com/OWNER/REPO/releases/tag/TAG
- **New plugin or update:** new / update from `x.y.z`

### What it does

<!-- One or two sentences. -->

### Why it needs each permission

| Permission | Why |
|---|---|
| `read_servers` | … |

### Checklist

- [ ] This pull request only adds or changes `submissions/<plugin-id>.json`.
- [ ] The repository is public and I own it (its owner equals `publisher.github`).
- [ ] The release is published (not a draft), and the ZIP asset is attached to it.
- [ ] `release.sha256` is the SHA-256 of that exact ZIP (`python tools/registry_tools.py sha256 my.zip`
      or Termora → Plugin Store → Developer → Manifest validator).
- [ ] `termora-plugin.json` in the ZIP has the same `id`, `version`, `api_version`, `permissions` and `hooks`
      as the submission.
- [ ] The package contains source code only (no compiled binaries, no obfuscated code).
- [ ] The plugin never asks users for passwords, keys or API tokens.
- [ ] I have read [CONTRIBUTING.md](../../CONTRIBUTING.md) and the
      [publishing policy](../../policies/publishing-policy.md).

> Automated checks validate structure and integrity only. A maintainer still reviews the code; passing
> checks are not a security approval.
