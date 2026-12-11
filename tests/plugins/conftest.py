from __future__ import annotations

import json
import textwrap
import zipfile
from pathlib import Path

import pytest

from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore


def make_plugin(folder: Path, plugin_id: str = "com.test.sample", code: str = "def activate(ctx):\n    pass\n",
                permissions: list[str] | None = None, hooks: list[str] | None = None,
                contributes: dict | None = None, version: str = "1.0.0", **extra) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"id": plugin_id, "name": extra.pop("name", "Sample"), "version": version, "api_version": 1,
                "entry": "plugin.py", "permissions": permissions or [], "hooks": hooks or [],
                "contributes": contributes or {}, **extra}
    (folder / "termora-plugin.json").write_text(json.dumps(manifest), "utf-8")
    (folder / "plugin.py").write_text(textwrap.dedent(code), "utf-8")
    return folder


def zip_plugin(folder: Path, target: Path, nested: bool = False) -> Path:
    with zipfile.ZipFile(target, "w") as zf:
        for f in folder.rglob("*"):
            if f.is_file():
                arc = f.relative_to(folder).as_posix()
                zf.write(f, f"{folder.name}/{arc}" if nested else arc)
    return target


@pytest.fixture
def ctx(tmp_path, memory_keyring):
    c = AppContext(tmp_path / "p.db", credentials=CredentialStore("PluginTest"), openssh=detect(probe_version=False))
    yield c
    c.close()


@pytest.fixture
def manager(qtbot, ctx, tmp_path):
    from app.plugins.manager import PluginManager
    m = PluginManager(ctx, root=tmp_path / "plugins", bundled=tmp_path / "bundled")
    yield m
    m.shutdown()
