"""Rename to Termora: names, and lossless migration of the former OpenSSHManager data folder."""
from __future__ import annotations

import shutil
import sys

import config


def test_product_names():
    assert config.APP_NAME == "Termora"
    assert config.APP_FULL_NAME == "Termora SSH Manager"
    assert config.APP_WINDOW_TITLE == "Termora — Server Management"
    assert config.APP_TAGLINE == "Your Servers. One Terminal."
    ext = ".exe" if sys.platform == "win32" else ""
    assert config.APP_EXE == f"Termora{ext}" and config.ASKPASS_EXE == f"termora-askpass{ext}"
    # credential identifiers are intentionally unchanged (saved passwords must keep working)
    assert config.KEYRING_SERVICE == "OpenSSHManager"


def test_legacy_folder_is_copied_once_and_kept(tmp_path):
    old, new = tmp_path / "OpenSSHManager", tmp_path / "Termora"
    (old / "logs").mkdir(parents=True)
    (old / "runtime").mkdir()
    (old / "openssh_manager.db").write_bytes(b"db")
    (old / "logs" / "x.log").write_text("log")
    assert config._migrate_legacy_dir(old, new) == new
    assert (new / "openssh_manager.db").read_bytes() == b"db" and (new / "logs" / "x.log").exists()
    assert not (new / "runtime").exists(), "generated helper files are not copied"
    assert (old / "openssh_manager.db").exists() and (old / "MOVED_TO_TERMORA.txt").exists()
    (new / "openssh_manager.db").write_bytes(b"changed")
    assert config._migrate_legacy_dir(old, new) == new      # second start: nothing copied again
    assert (new / "openssh_manager.db").read_bytes() == b"changed"


def test_failed_copy_keeps_using_old_folder(tmp_path, monkeypatch):
    old, new = tmp_path / "OpenSSHManager", tmp_path / "Termora"
    old.mkdir()
    (old / "openssh_manager.db").write_bytes(b"db")

    def boom(*a, **k):
        (new / "partial").mkdir(parents=True)
        raise OSError("disk full")
    monkeypatch.setattr(shutil, "copytree", boom)
    assert config._migrate_legacy_dir(old, new) == old and not new.exists()


def test_fresh_install_has_nothing_to_migrate(tmp_path):
    assert config._migrate_legacy_dir(tmp_path / "missing", tmp_path / "Termora") == tmp_path / "Termora"


def test_database_file_renamed_with_wal(tmp_path, monkeypatch):
    monkeypatch.setenv("OSM_DATA_DIR", str(tmp_path))
    for suffix in ("", "-wal", "-shm"):
        (tmp_path / f"openssh_manager.db{suffix}").write_bytes(suffix.encode() or b"main")
    p = config.database_path()
    assert p.name == "termora.db" and p.read_bytes() == b"main"
    assert (tmp_path / "termora.db-wal").exists() and not (tmp_path / "openssh_manager.db").exists()
    assert config.database_path() == p


def test_window_title_and_brand(qtbot, tmp_path, memory_keyring):
    from PySide6.QtWidgets import QLabel

    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    from app.ui.main_window import MainWindow
    ctx = AppContext(tmp_path / "b.db", credentials=CredentialStore("Brand"), openssh=detect(probe_version=False))
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    try:
        assert w.windowTitle() == "Termora — Server Management"
        texts = {lb.text() for lb in w.findChildren(QLabel)}
        assert "Termora" in texts and "Your Servers. One Terminal." in texts
        assert "Termora SSH Manager" in texts
    finally:
        w.shutdown()
        ctx.close()
