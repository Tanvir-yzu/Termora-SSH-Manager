# Pending community submissions

One file per plugin: `submissions/<plugin-id>.json`, matching `schemas/submission.schema.json`.
See CONTRIBUTING.md. Maintainers promote approved submissions into `catalog/v1/community.json`
with `python tools/registry_tools.py promote submissions/<id>.json --verification reviewed|unreviewed`.
