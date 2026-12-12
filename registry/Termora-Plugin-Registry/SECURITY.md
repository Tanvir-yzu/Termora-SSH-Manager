# Security

## Reporting a malicious or vulnerable plugin

* **Malicious plugin** (steals data, hides behaviour, abuses permissions): open a private report through
  **Security → Report a vulnerability** in this repository. If that is unavailable, open an issue titled
  `Malicious plugin: <plugin id>` with no exploit details. A maintainer will contact you.
* **Vulnerability in a plugin:** contact the plugin's publisher first (their repository). Tell us as well when
  users are at risk.
* **Vulnerability in Termora itself:** report it to the Termora repository (see its `SECURITY.md`).

Please include the plugin id, the version, what you observed, and how to reproduce it.

## What happens next

1. A maintainer confirms the report.
2. If users are at risk, the entry gets `"status": "blocked"` with a short `status_message`, and the catalog is
   rebuilt. On its next catalog refresh, Termora:
   * refuses to install the plugin,
   * stops an installed copy and refuses to start it,
   * shows the reason in the Plugin Store.
3. The publisher is told, unless that would put users at risk.

A blocked plugin stays in the catalog, so Termora can recognise installed copies.

## What the registry does and does not guarantee

* **Integrity:** Termora installs only the exact ZIP whose SHA-256 is pinned in the catalog, downloaded over
  HTTPS from GitHub hosts it allow-lists.
* **Consistency:** CI checks that the metadata, the release, the ZIP structure and the manifest agree.
* **Not guaranteed:** that a plugin is safe. Automated checks and the advisory scan are not a security review.
  `reviewed` means a maintainer read the code of that version. It is still a human judgement, not a guarantee.

Users can revoke a plugin's permissions, disable it or uninstall it in Termora at any time.
