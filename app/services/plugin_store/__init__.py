"""Termora Plugin Store: a GitHub-backed plugin registry client.

The registry is a public GitHub repository holding a versioned JSON catalog (``catalog/v1/index.json``).
Plugin packages are ZIP assets of pinned GitHub Releases. Termora downloads them over HTTPS (host allow-list,
redirects checked on every hop), verifies the SHA-256 from the catalog, validates the package against the
catalog entry, asks the user to review permissions and installs atomically through the existing plugin
system (``app.plugins``). Nothing here executes plugin code.

Modules:
    registry_config   registry URL parsing / validation, host allow-lists, official publishers
    github_client     HTTPS client: timeouts, retries with back-off, ETag, rate limits, redirect checks,
                      cancellation, size limits, download progress
    catalog_schema    validation of catalogs and catalog entries (mirrors schemas/*.schema.json)
    catalog_client    fetch + validate the catalog (API, raw fallback, ETag, offline cache)
    release_client    look up the pinned GitHub Release and its asset
    download_manager  streamed, hashed, size-limited, cancellable downloads
    package_verifier  SHA-256, ZIP structure, manifest-vs-catalog and compatibility checks
    cache_manager     catalog cache (SQLite) and image cache (disk)
    repository        SQLite tables of migration v11
    store_service     the facade the UI uses (install / update / rollback / repair / reinstall)
    submission        helpers for the Developer Center (submission entries, SHA-256)
"""
