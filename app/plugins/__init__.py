"""Termora plugin system.

Plugins run in separate processes (``termora-plugin-host``) and talk to Termora over authenticated
JSON-RPC on a loopback socket. Plugin code is never imported into the Termora process. Every call a
plugin makes is checked against the permissions the user granted; credentials are never exposed.

Process isolation limits what a plugin can do *through Termora*; it is not a complete security sandbox
(a plugin runs as the same OS user). See docs/PLUGINS.md.
"""

API_VERSION = 1
