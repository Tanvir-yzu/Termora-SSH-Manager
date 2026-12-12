"""A local fake of the GitHub endpoints the Plugin Store uses (contents API, raw, releases, assets).

The client is pointed at it through ``RegistryConfig`` test overrides (http + 127.0.0.1 allow-list). The
application itself can never set these: ``parse_registry_url`` only produces https GitHub configurations.
"""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.services.plugin_store.registry_config import RegistryConfig
from tests.plugins.conftest import ctx, make_plugin, manager, zip_plugin  # noqa: F401 - fixtures reused

OWNER, REPO = "Tanvir-yzu", "Termora-Plugin-Registry"
PUB = "Tanvir-yzu"


@dataclass
class FakeGitHub:
    catalog: dict = field(default_factory=lambda: {"schema_version": 1, "plugins": []})
    releases: dict = field(default_factory=dict)        # (owner, repo, tag) -> release json
    assets: dict = field(default_factory=dict)           # asset id -> bytes
    mode: dict = field(default_factory=dict)             # switches: api / raw / redirect / asset
    hits: list = field(default_factory=list)
    port: int = 0

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def etag(self) -> str:
        return '"' + hashlib.sha256(json.dumps(self.catalog, sort_keys=True).encode()).hexdigest()[:16] + '"'

    def add_release(self, owner: str, repo: str, tag: str, asset_name: str, data: bytes, **extra) -> int:
        aid = 1000 + len(self.assets)
        self.assets[aid] = data
        rel = {"id": aid * 10, "tag_name": tag, "draft": False, "prerelease": False, "body": "Release notes",
               "published_at": "2026-12-01T00:00:00Z",
               "assets": [{"id": aid, "name": asset_name, "size": len(data), "state": "uploaded",
                           "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}
        rel.update(extra)
        self.releases[(owner, repo, tag)] = rel
        return aid


def _handler(gh: FakeGitHub):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes = b"", headers: dict | None = None):
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        def do_GET(self):
            gh.hits.append(self.path)
            path = self.path.split("?")[0]
            if path == f"/repos/{OWNER}/{REPO}/contents/catalog/v1/index.json":
                return self._catalog(gh.mode.get("api", "ok"))
            if path == f"/{OWNER}/{REPO}/main/catalog/v1/index.json":
                return self._catalog(gh.mode.get("raw", "ok"))
            parts = path.strip("/").split("/")
            if len(parts) >= 6 and parts[0] == "repos" and parts[3] == "releases" and parts[4] == "tags":
                rel = gh.releases.get((parts[1], parts[2], "/".join(parts[5:])))
                if rel is None:
                    return self._send(404, b'{"message":"Not Found"}')
                return self._send(200, json.dumps(rel).encode(), {"Content-Type": "application/json"})
            if len(parts) == 6 and parts[3] == "releases" and parts[4] == "assets":
                aid = int(parts[5])
                if aid not in gh.assets:
                    return self._send(404)
                target = gh.mode.get("redirect", "ok")
                host = "localhost" if target == "foreign" else "127.0.0.1"
                return self._send(302, b"", {"Location": f"http://{host}:{gh.port}/storage/{aid}"})
            if len(parts) == 2 and parts[0] == "storage":
                data = gh.assets.get(int(parts[1]))
                if data is None:
                    return self._send(404)
                if gh.mode.get("asset") == "tamper":
                    data = data[:-1] + bytes([data[-1] ^ 1])
                return self._send(200, data, {"Content-Type": "application/octet-stream"})
            if parts[0] == "img":
                return self._send(200, b"\x89PNG\r\n\x1a\n" + b"0" * 32, {"Content-Type": "image/png"})
            return self._send(404)

        def _catalog(self, mode: str):
            if mode == "down":
                self.close_connection = True
                self.connection.close()
                return None
            if mode == "rate":
                return self._send(403, b'{"message":"API rate limit exceeded"}',
                                  {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1999999999"})
            if mode == "500":
                return self._send(500, b"oops")
            if mode == "invalid":
                return self._send(200, b"{not json", {"ETag": '"bad"'})
            etag = gh.etag()
            if self.headers.get("If-None-Match") == etag:
                return self._send(304, b"", {"ETag": etag})
            return self._send(200, json.dumps(gh.catalog).encode(), {"ETag": etag,
                                                                     "Content-Type": "application/json"})
    return H


@pytest.fixture
def fake_github():
    gh = FakeGitHub()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(gh))
    gh.port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield gh
    server.shutdown()
    server.server_close()


@pytest.fixture
def registry(fake_github) -> RegistryConfig:
    hosts = frozenset({"127.0.0.1"})
    return RegistryConfig(owner=OWNER, repo=REPO, api_base=fake_github.base, raw_base=fake_github.base,
                          require_https=False, catalog_hosts=hosts, download_hosts=hosts, image_hosts=hosts)


def make_entry(pid: str = "com.termora.sample", version: str = "1.0.0", sha: str = "0" * 64, **over) -> dict:
    e = {
        "id": pid, "name": "Sample", "description": "A sample plugin.", "version": version, "author": "Tester",
        "publisher": {"name": "Tester", "github": PUB}, "repository": f"https://github.com/{PUB}/sample-plugin",
        "release": {"tag": f"v{version}", "asset": f"sample-{version}.zip", "sha256": sha},
        "category": "utilities", "tags": ["sample"], "icon": "", "screenshots": [], "changelog": "First.",
        "license": "MIT", "min_termora_version": "1.0.0", "api_version": 1, "platforms": ["windows", "linux"],
        "permissions": ["show_notifications"], "hooks": [], "dependencies": [], "verification": "reviewed",
        "channel": "official", "status": "active", "updated_at": "2026-12-01",
    }
    for k, v in over.items():
        if k == "release":
            e["release"] = {**e["release"], **v}
        else:
            e[k] = v
    return e


def publish(gh: FakeGitHub, tmp: Path, pid: str = "com.termora.sample", version: str = "1.0.0",
            permissions: list[str] | None = None, code: str = "def activate(ctx):\n    pass\n",
            entry_over: dict | None = None, manifest_over: dict | None = None) -> tuple[dict, bytes]:
    """Build a real plugin ZIP, attach it to a fake release and return (catalog entry, zip bytes)."""
    perms = permissions if permissions is not None else ["show_notifications"]
    folder = make_plugin(tmp / f"src-{pid}-{version}", pid, code=code, permissions=perms, version=version,
                         **(manifest_over or {}))
    z = zip_plugin(folder, tmp / f"{pid}-{version}.zip")
    data = z.read_bytes()
    entry = make_entry(pid, version, hashlib.sha256(data).hexdigest(), permissions=perms,
                       release={"size": len(data)}, **(entry_over or {}))
    gh.add_release(PUB, "sample-plugin", entry["release"]["tag"], entry["release"]["asset"], data)
    return entry, data
