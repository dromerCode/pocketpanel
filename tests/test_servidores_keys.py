import os
import stat

import pytest

from app.modules.servidores.keys import KeyStore


def test_create_shows_token_once_and_stores_hash(tmp_path):
    ks = KeyStore(str(tmp_path))
    entry, token = ks.create("panel principal", "ver")
    assert token.startswith("pp_") and len(token) > 40
    raw = (tmp_path / "servidores" / "keys.json").read_text()
    assert token not in raw and entry["id"] in raw
    assert "hash" not in ks.list()[0] and ks.list()[0]["name"] == "panel principal"
    assert stat.S_IMODE(os.stat(tmp_path / "servidores" / "keys.json").st_mode) == 0o600


def test_check_and_perm_and_revoke(tmp_path):
    t = [1000.0]
    ks = KeyStore(str(tmp_path), clock=lambda: t[0])
    e, tok = ks.create("a", "tocar")
    assert ks.check(tok)["perm"] == "tocar"
    assert ks.check("pp_otra") is None and ks.check("") is None
    assert ks.list()[0]["last_used"] == 1000.0
    t[0] = 1030.0
    ks.check(tok)
    assert ks.list()[0]["last_used"] == 1000.0   # como mucho una escritura por minuto
    t[0] = 1061.0
    ks.check(tok)
    assert ks.list()[0]["last_used"] == 1061.0
    assert ks.revoke(e["id"]) is True and ks.check(tok) is None
    assert ks.revoke(e["id"]) is False


@pytest.mark.parametrize("name,perm", [("", "ver"), ("x" * 41, "ver"), ("a", "root")])
def test_create_validates(tmp_path, name, perm):
    with pytest.raises(ValueError):
        KeyStore(str(tmp_path)).create(name, perm)
