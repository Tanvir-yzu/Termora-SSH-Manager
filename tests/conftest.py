from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Newer Windows builds may refuse to resolve the "<name>current" links pytest creates next to its
# temporary folders (WinError 448, "untrusted mount point"). Pytest's clean-up of dead links then
# crashes after all tests passed; skip links Windows will not follow instead.
import _pytest.pathlib as _pytest_pathlib  # noqa: E402

_cleanup_dead_symlinks = _pytest_pathlib.cleanup_dead_symlinks


def _tolerant_cleanup_dead_symlinks(root):
    try:
        _cleanup_dead_symlinks(root)
    except OSError:
        pass


_pytest_pathlib.cleanup_dead_symlinks = _tolerant_cleanup_dead_symlinks
import _pytest.tmpdir as _pytest_tmpdir  # noqa: E402  (it imported the function by name)

if hasattr(_pytest_tmpdir, "cleanup_dead_symlinks"):
    _pytest_tmpdir.cleanup_dead_symlinks = _tolerant_cleanup_dead_symlinks

# Isolate application data for the whole test session before app modules are used.
_DATA = Path(tempfile.mkdtemp(prefix="osm_test_data_"))
os.environ["OSM_DATA_DIR"] = str(_DATA)

import keyring  # noqa: E402
from keyring.backend import KeyringBackend  # noqa: E402


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        from keyring.errors import PasswordDeleteError
        if (service, username) not in self.store:
            raise PasswordDeleteError("not found")
        del self.store[(service, username)]


@pytest.fixture
def memory_keyring():
    previous = keyring.get_keyring()
    kr = MemoryKeyring()
    keyring.set_keyring(kr)
    yield kr
    keyring.set_keyring(previous)


@pytest.fixture
def db(tmp_path):
    from app.database.db import Database
    d = Database(tmp_path / "test.db")
    yield d
    d.close()


@pytest.fixture
def settings(db):
    from app.repositories.repositories import SettingsRepository
    return SettingsRepository(db)


@pytest.fixture(scope="session")
def openssh():
    from app.core.openssh import detect
    inst = detect()
    if not inst.available:
        pytest.skip("Windows OpenSSH client not installed")
    return inst


@pytest.fixture
def make_server():
    from app.models.models import AuthMethod, Server

    def _make(**kw):
        base = dict(name=f"srv-{uuid.uuid4().hex[:6]}", host="example.com", username="deploy", port=22,
                    auth_method=AuthMethod.AGENT)
        base.update(kw)
        return Server(**base)
    return _make
