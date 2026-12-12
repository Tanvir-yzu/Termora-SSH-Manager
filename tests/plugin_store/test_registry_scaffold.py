"""The registry scaffold (registry/Termora-Plugin-Registry) agrees with Termora: schemas, policy, catalog, the
official Broadcast Command entry (its SHA-256 must be the reproducible build of resources/plugins), and the
standalone registry tools."""
from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

from app.core.errors import ValidationError
from app.plugins import manifest as mf
from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store.package_verifier import verify_package
from app.services.plugin_store.registry_config import OFFICIAL_OWNERS
from tests.plugin_store.conftest import make_entry

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "registry" / "Termora-Plugin-Registry"


def load_tools(root: Path = REG):
    spec = importlib.util.spec_from_file_location("registry_tools_under_test", root / "tools" / "registry_tools.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read(rel: str):
    return json.loads((REG / rel).read_text("utf-8"))


def test_scaffold_files_exist():
    for rel in ("catalog/v1/index.json", "catalog/v1/official.json", "catalog/v1/community.json",
                "schemas/catalog.schema.json", "schemas/plugin.schema.json", "schemas/submission.schema.json",
                "policies/permissions.json", "policies/publishing-policy.md",
                ".github/workflows/validate-submission.yml", ".github/workflows/validate-release.yml",
                ".github/workflows/build-catalog.yml", ".github/PULL_REQUEST_TEMPLATE/plugin-submission.md",
                "CONTRIBUTING.md", "SECURITY.md", "README.md"):
        assert (REG / rel).is_file(), rel


def test_schema_and_policy_match_termora():
    plugin = read("schemas/plugin.schema.json")
    policy = read("policies/permissions.json")
    assert set(plugin["$defs"]["permission"]["enum"]) == set(mf.PERMISSIONS) == set(policy["permissions"])
    assert set(plugin["properties"]["hooks"]["items"]["enum"]) == set(mf.HOOKS)
    assert tuple(plugin["properties"]["category"]["enum"]) == cs.CATEGORIES
    assert set(plugin["properties"]["platforms"]["items"]["enum"]) == set(cs.PLATFORMS)
    assert {o.lower() for o in policy["official_publishers"]} == {o.lower() for o in OFFICIAL_OWNERS}
    assert policy["limits"]["max_archive_bytes"] == mf.MAX_ARCHIVE_BYTES
    assert set(plugin["required"]) == set(cs.REQUIRED_FIELDS)
    for p, rule in policy["permissions"].items():
        assert rule["reason_required"] == (p in mf.SENSITIVE_PERMISSIONS), p


def test_catalogs_valid_for_termora():
    for rel in ("catalog/v1/official.json", "catalog/v1/index.json", "catalog/v1/community.json"):
        cat = cs.validate_catalog(read(rel), official_owners=OFFICIAL_OWNERS, strict=True)
        assert all(e.channel in cs.CHANNELS for e in cat.entries)
    tools = load_tools()
    assert tools.cmd_build_catalog(type("A", (), {"check": True})()) == 0       # index.json is up to date


def official_sources() -> dict[str, Path]:
    """Plugin id → source folder for Official plugins in this repository (store-only first, then bundled)."""
    out: dict[str, Path] = {}
    for base in (ROOT / "resources" / "plugins", ROOT / "plugins"):
        for folder in sorted(p for p in base.iterdir() if (p / mf.MANIFEST_NAME).is_file()):
            out[mf.load_dir(folder).id] = folder
    return out


OFFICIAL_IDS = [e["id"] for e in read("catalog/v1/official.json")["plugins"]]


@pytest.mark.parametrize("plugin_id", OFFICIAL_IDS)
def test_official_entry_matches_reproducible_build(plugin_id, tmp_path):
    """Every Official entry pins exactly the ZIP that scripts/build_plugin_package.py builds from the sources in
    this repository (the same bytes plugin-release.yml publishes), and that ZIP passes Termora's verifier."""
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from build_plugin_package import build
    finally:
        sys.path.pop(0)
    entry = cs.validate_catalog(read("catalog/v1/official.json"), official_owners=OFFICIAL_OWNERS).get(plugin_id)
    folder = official_sources().get(plugin_id)
    assert entry is not None and folder is not None, f"no source folder for {plugin_id}"
    name = entry.asset_name.removesuffix(f"-{entry.version}.zip")
    assert entry.release_tag == f"plugin-{name}-v{entry.version}"
    zip_path, m = build(folder, name, tmp_path)
    assert entry.version == m.version and entry.asset_name == zip_path.name
    assert entry.size == zip_path.stat().st_size
    verified = verify_package(zip_path, entry)          # SHA-256 + structure + manifest == registry entry
    assert verified.sha256 == entry.sha256
    assert not any(n.startswith("tests/") for n in __import__("zipfile").ZipFile(zip_path).namelist())


def write_submission(root: Path, data: dict) -> Path:
    (root / "submissions").mkdir(exist_ok=True)
    p = root / "submissions" / f"{data['id']}.json"
    p.write_text(json.dumps(data), "utf-8")
    return p


def community_submission(**over) -> dict:
    base = {"repository": "https://github.com/alice/uptime", "publisher": {"name": "Alice", "github": "alice"}}
    e = make_entry("com.alice.uptime", **{**base, **over})
    for k in ("channel", "verification", "status", "updated_at"):
        e.pop(k, None)
    return e


@pytest.fixture
def reg_copy(tmp_path):
    dst = tmp_path / "registry"
    shutil.copytree(REG, dst)
    return dst


def test_tools_validate_submission(reg_copy, capsys):
    tools = load_tools(reg_copy)
    ok = write_submission(reg_copy, community_submission())
    args = type("A", (), {"files": [str(ok)], "download": False})()
    assert tools.cmd_validate_submission(args) == 0
    bad = write_submission(reg_copy, {**community_submission(), "channel": "official"})
    assert tools.cmd_validate_submission(type("A", (), {"files": [str(bad)], "download": False})()) == 1
    assert "decided by maintainers" in capsys.readouterr().out
    wrong_owner = write_submission(reg_copy, community_submission(publisher={"name": "M", "github": "mallory"}))
    assert tools.cmd_validate_submission(type("A", (), {"files": [str(wrong_owner)], "download": False})()) == 1
    risky = write_submission(reg_copy, community_submission(permissions=["execute_command"]))
    assert tools.cmd_validate_submission(type("A", (), {"files": [str(risky)], "download": False})()) == 1
    assert "needs permission_details.execute_command.reason" in capsys.readouterr().out
    takeover = write_submission(reg_copy, {**community_submission(), "id": "com.termora.broadcast"})
    assert tools.cmd_validate_submission(type("A", (), {"files": [str(takeover)], "download": False})()) == 1
    assert "Official plugin" in capsys.readouterr().out


def test_tools_promote_and_rebuild(reg_copy):
    tools = load_tools(reg_copy)
    sub = write_submission(reg_copy, community_submission())
    assert tools.cmd_promote(type("A", (), {"submission": str(sub), "verification": "reviewed"})()) == 0
    assert not sub.exists()
    assert tools.cmd_build_catalog(type("A", (), {"check": False})()) == 0
    index = json.loads((reg_copy / "catalog/v1/index.json").read_text("utf-8"))
    assert {e["id"] for e in index["plugins"]} == set(OFFICIAL_IDS) | {"com.alice.uptime"}
    assert index["counts"]["community"] == 1
    cat = cs.validate_catalog(index, official_owners=OFFICIAL_OWNERS, strict=True)
    assert cat.get("com.alice.uptime").verification == "reviewed"
    assert tools.cmd_validate_catalog(None) == 0


def test_tools_detect_duplicate_ids(reg_copy, capsys):
    tools = load_tools(reg_copy)
    community = json.loads((reg_copy / "catalog/v1/community.json").read_text("utf-8"))
    dup = read("catalog/v1/official.json")["plugins"][0]
    community["plugins"].append({**dup, "channel": "community"})
    (reg_copy / "catalog/v1/community.json").write_text(json.dumps(community), "utf-8")
    assert tools.cmd_validate_catalog(None) == 1
    assert "duplicate plugin id" in capsys.readouterr().out


@pytest.mark.parametrize("over", [
    {}, {"version": "1.0"}, {"api_version": 0}, {"permissions": ["fly"]},
    {"hooks": ["on_command_run"]}, {"repository": "https://github.com/x/y"},
    {"permissions": ["access_filesystem"], "permission_details": {"access_filesystem": {
        "reason": "r", "paths": [{"path": "$HOME/../etc", "access": "read"}]}}},
])
def test_tools_and_termora_agree(over):
    tools = load_tools()
    base = {"repository": "https://github.com/alice/x", "publisher": {"name": "A", "github": "alice"},
            "channel": "community"}
    entry = make_entry("com.alice.x", **{**base, **over})
    p = tools.Problems()
    tools.entry_rules(entry, "x", p)
    try:
        cs.validate_entry(entry, official_owners=OFFICIAL_OWNERS)
        termora_ok = True
    except ValidationError:
        termora_ok = False
    assert termora_ok == (not p.errors), (over, p.errors)


def test_future_api_version_policy():
    """The registry refuses API versions Termora does not support; Termora itself lists such entries (from a newer
    registry) as incompatible instead of dropping the whole catalog, and refuses to install them."""
    tools = load_tools()
    entry = make_entry(api_version=2)
    p = tools.Problems()
    tools.entry_rules(entry, "x", p)
    assert any("api_version" in e for e in p.errors)
    e = cs.validate_entry(entry, official_owners=OFFICIAL_OWNERS)
    assert any("plugin API 2" in x for x in cs.compatibility_problems(e, "1.0.0", "windows"))
