# Publishing policy

## Who can publish what

| Channel | Who | How |
|---|---|---|
| Official | Termora maintainers, from repositories owned by an account in `policies/permissions.json` → `official_publishers` | pull request that edits `catalog/v1/official.json`, reviewed by another maintainer when possible |
| Community | anyone with a public GitHub repository | pull request that adds `submissions/<id>.json` (see CONTRIBUTING.md) |

Termora enforces the Official rule on its side as well: it rejects an Official entry whose repository owner is
not an official publisher.

## Requirements for every version

1. A public GitHub repository owned by the publisher (`repository` owner = `publisher.github`).
2. A published (non-draft) GitHub Release with an explicit tag. The ZIP is attached as a release asset.
3. The catalog pins the tag, the asset name and the asset's SHA-256. Assets must never be replaced. A fix is
   a new version. Immutable releases are recommended.
4. The manifest inside the ZIP matches the entry (`id`, `version`, `api_version`, `permissions`, `hooks`).
5. Source code only: no compiled binaries, no obfuscated or minified code, no downloaded code (no
   `exec`/`eval` of fetched data).
6. A plugin must never ask the user for SSH passwords, private keys, API keys or tokens, and must never try to
   read Termora's credential store or data folder.
7. Each high-risk permission has a clear `reason`. Plugins request only the permissions they need.

## Review

* **Automated (CI):** schema, rules, duplicate ids, versions, release and asset availability, SHA-256, ZIP
  structure, manifest consistency, repository ownership, plus an **advisory** pattern scan. CI never approves
  or publishes anything.
* **Maintainer:** reads the code of the submitted version and decides:
  * `reviewed`: the code was read and nothing harmful was found,
  * `unreviewed`: listed at the publisher's own risk (Termora shows a warning). Use this sparingly,
  * rejected: the pull request is closed with the reason.
* Updates are reviewed like new submissions. Added permissions get extra attention.

## Deprecation and blocking

* `deprecated`: the plugin is unmaintained or superseded. It stays installable with a warning
  (`status_message`).
* `blocked`: malicious behaviour, a serious unfixed vulnerability, or a broken integrity promise (for example
  a replaced asset). Termora refuses to install or start it. Blocking takes effect on the user's next catalog
  refresh.

## Removal

Entries are not deleted while users may still have the plugin installed. Block or deprecate them instead.
