# Termora Plugin Registry

The catalog of plugins for [Termora](https://github.com/Tanvir-yzu/Termora-SSH-Manager), the SSH / SFTP / terminal
manager. Termora reads this catalog to fill its **Plugin Store**.

```
https://raw.githubusercontent.com/Tanvir-yzu/Termora-Plugin-Registry/main/catalog/v1/index.json
```

This repository holds **metadata only**. Plugin code lives in each publisher's own public GitHub repository. Every
version is a **GitHub Release** with the plugin ZIP attached, and the catalog pins the ZIP's **SHA-256**. Termora
downloads the ZIP from that release and refuses it if a single byte differs.

## Layout

| Path | |
|---|---|
| `catalog/v1/index.json` | the catalog Termora reads. **Generated**, do not edit by hand |
| `catalog/v1/official.json` | Official plugins (published by Termora maintainers) |
| `catalog/v1/community.json` | community plugins that maintainers accepted |
| `submissions/<id>.json` | pending community submissions (added by pull requests) |
| `schemas/` | JSON Schemas: `catalog`, `plugin` (catalog entry), `submission` |
| `policies/permissions.json` | the permissions plugins can request, their risk level, official publishers, limits |
| `policies/publishing-policy.md` | the rules for publishing, reviewing, deprecating and blocking plugins |
| `tools/registry_tools.py` | validation, catalog generation, promotion, SHA-256 and advisory scan (stdlib only) |
| `.github/workflows/` | `validate-submission`, `validate-release`, `build-catalog` |

## Channels and states

| Field | Values | Meaning in Termora |
|---|---|---|
| `channel` | `official` | published by Termora maintainers from approved repositories (`policies/permissions.json` → `official_publishers`). Termora rejects an Official entry from any other GitHub owner |
| | `community` | published by anyone through a pull request |
| `verification` | `reviewed` | a maintainer read the code of this exact version |
| | `unreviewed` | listed, but nobody has reviewed the code. Termora shows a warning |
| `status` | `active` | normal |
| | `deprecated` | still installable, with a warning and the `status_message` |
| | `blocked` | cannot be installed. Installed copies are stopped and cannot be started (e.g. malware) |

Automated validation is **not** a security approval. A green check means the metadata, the release asset and the
ZIP are consistent. It says nothing about whether the plugin is safe.

## Publishing

* **Community plugins:** see [CONTRIBUTING.md](CONTRIBUTING.md). In short: publish a GitHub Release with the
  ZIP, then open a pull request that adds `submissions/<your-plugin-id>.json`.
* **Official plugins:** maintainers edit `catalog/v1/official.json` in a pull request. After the merge,
  `build-catalog` regenerates `index.json`.

## Maintainer commands

```bash
python tools/registry_tools.py validate-catalog
python tools/registry_tools.py validate-submission submissions/com.example.plugin.json --download
python tools/registry_tools.py promote submissions/com.example.plugin.json --verification reviewed
python tools/registry_tools.py build-catalog
python tools/registry_tools.py verify-all          # re-download and re-check every published package
```

Install `jsonschema==4.23.0` to add JSON Schema checks on top of the built-in rules.

## Reporting a malicious plugin

See [SECURITY.md](SECURITY.md).
