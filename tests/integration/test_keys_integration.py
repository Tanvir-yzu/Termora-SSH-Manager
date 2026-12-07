from __future__ import annotations

from pathlib import Path

import pytest

from app.core.errors import ValidationError
from app.services.key_service import KeyService, looks_like_private_key

pytestmark = pytest.mark.integration


@pytest.fixture
def ks(openssh, tmp_path):
    return KeyService(openssh, tmp_path / "ssh")


def test_generate_ed25519(ks):
    p = ks.generate("ed25519", "id_test_ed", comment="me@test")
    assert p.is_file() and Path(str(p) + ".pub").is_file()
    assert looks_like_private_key(p)
    m = ks.build_model(p)
    assert m.key_type == "ED25519" and m.fingerprint.startswith("SHA256:")
    assert m.comment == "me@test" and not m.has_passphrase
    assert ks.read_public_key(m).startswith("ssh-ed25519 ")


def test_generate_rsa_4096_with_passphrase(ks):
    p = ks.generate("rsa", "id_test_rsa", comment="rsa", passphrase="correct horse")
    m = ks.build_model(p)
    assert m.key_type == "RSA" and m.bits == 4096 and m.has_passphrase
    # derive the public key back using the passphrase (via PTY prompt)
    Path(str(p) + ".pub").unlink()
    m.public_key_path = None
    pub = ks.derive_public_key(m, "correct horse")
    assert pub.read_text().startswith("ssh-rsa ")


def test_generate_validation(ks):
    with pytest.raises(ValidationError):
        ks.generate("dsa", "x")
    with pytest.raises(ValidationError):
        ks.generate("ed25519", "../evil")
    ks.generate("ed25519", "dup")
    with pytest.raises(ValidationError):
        ks.generate("ed25519", "dup")


def test_import_and_discover(ks, tmp_path):
    src_dir = tmp_path / "elsewhere"
    other = KeyService(ks.openssh, src_dir)
    src = other.generate("ed25519", "id_imp")
    dst = ks.import_key(src)
    assert dst.parent == ks.keys_dir and Path(str(dst) + ".pub").is_file()
    assert dst in ks.discover()
    notkey = tmp_path / "notes.txt"
    notkey.write_text("hello")
    with pytest.raises(ValidationError):
        ks.import_key(notkey)


def test_export_public_key(ks, tmp_path):
    m = ks.build_model(ks.generate("ed25519", "id_exp"))
    out = ks.export_public_key(m, tmp_path / "exported.pub")
    assert out.read_text().startswith("ssh-ed25519") and "PRIVATE" not in out.read_text()


def test_agent_status_reports(ks):
    st = ks.agent_status()
    assert st.state in ("running", "empty", "unavailable")
