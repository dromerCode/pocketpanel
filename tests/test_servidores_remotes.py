import pytest

from app.modules.servidores.remotes import MAX_REMOTES, Remotes, normalize_url


@pytest.mark.parametrize("raw,want", [
    ("http://192.168.1.20:9300", "http://192.168.1.20:9300"),
    ("http://192.168.1.20:9300/", "http://192.168.1.20:9300"),
    ("  https://nas.example.com/panel/ ", "https://nas.example.com/panel"),
])
def test_normalize_ok(raw, want):
    assert normalize_url(raw) == want


@pytest.mark.parametrize("raw", ["", "192.168.1.20:9300", "ftp://x", "http://u:p@x", "http://x/?a=1", "http://x/#f",
                                 "http://"])
def test_normalize_bad(raw):
    with pytest.raises(ValueError):
        normalize_url(raw)


def test_add_public_hides_key_and_update_keeps_it(tmp_path):
    r = Remotes(str(tmp_path))
    pub = r.add("servidor-1", "http://192.168.1.20:9300/", "pp_secreta")
    assert pub["url"] == "http://192.168.1.20:9300" and pub["has_key"] is True and "key" not in pub
    assert "pp_secreta" not in str(r.public())
    r.update(pub["id"], name="nas", key="")
    full = r.get(pub["id"])
    assert full["name"] == "nas" and full["key"] == "pp_secreta"
    r.update(pub["id"], key="pp_nueva")
    assert r.get(pub["id"])["key"] == "pp_nueva"


def test_order_remove_and_limit(tmp_path):
    r = Remotes(str(tmp_path))
    a, b = r.add("a", "http://192.168.1.2", "k"), r.add("b", "http://192.168.1.3", "k")
    r.move(b["id"], -1)
    assert [x["name"] for x in r.public()] == ["b", "a"]
    assert r.remove(a["id"]) is True and r.remove(a["id"]) is False
    for i in range(MAX_REMOTES - 1):
        r.add(f"s{i}", f"http://192.168.1.{10 + i}", "k")
    with pytest.raises(ValueError):
        r.add("uno más", "http://192.168.1.99", "k")


def test_validation(tmp_path):
    r = Remotes(str(tmp_path))
    with pytest.raises(ValueError):
        r.add("", "http://192.168.1.2", "k")
    with pytest.raises(ValueError):
        r.add("a", "http://192.168.1.2", "")
    with pytest.raises(ValueError):
        r.add("a", "http://192.168.1.2", "k", open_url="javascript:alert(1)")
