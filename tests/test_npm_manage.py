import pytest

from app.npm import ADVANCED, NPMError, api_of, is_managed, parse_forward
from tests.test_files_share import FakeNPM


async def session():
    fake = FakeNPM()
    npm = fake.npm()
    return fake, npm, await npm.login("yo@example.com", "bien")


def test_parse_forward():
    assert parse_forward("http://192.0.2.9:8096") == ("http", "192.0.2.9", 8096)
    assert parse_forward(" https://jellyfin:8920/ ") == ("https", "jellyfin", 8920)
    for bad in ("", "192.0.2.9:80", "ftp://x:1", "http://x", "http://x:0", "http://x:70000", "http://x:80/ruta",
                "http://a b:80", "http://[x:80", "http://user@x:80", "http://x:80#algo", "http://x:80?q"):
        with pytest.raises(NPMError):
            parse_forward(bad)


def test_npm_address():
    assert api_of("http://127.0.0.1:81/") == api_of("http://127.0.0.1:81/api") == "http://127.0.0.1:81/api"
    for bad in ("", "http://[x:81", "http://192.0.2.9:99999", "http://192.0.2.9:abc", "http://192.0.2.9:0",
                "http://yo@192.0.2.9:81", "http://192.0.2.9:81#x", "ftp://192.0.2.9:81",
                "http://bad host:81", "http://npm%20host:81", "http://np\nm:81"):
        with pytest.raises(NPMError, match="dirección de NPM"):
            api_of(bad)


def test_is_managed():
    base = {"access_list_id": 0, "advanced_config": "", "locations": []}
    assert is_managed(base) and is_managed({**base, "advanced_config": ADVANCED})
    assert not is_managed({**base, "access_list_id": 1})
    assert not is_managed({**base, "advanced_config": "location /x {}"})
    assert not is_managed({**base, "locations": [{"path": "/api"}]})
    assert not is_managed({**base, "domain_names": ["*.example.com"]})


async def test_hosts_and_certs_lists():
    fake, npm, tok = await session()
    hosts = await npm.hosts(tok)
    assert hosts[0] == {"id": 2, "domains": ["archivos.example.com"], "forward": "http://192.0.2.9:8799", "port": 8799,
                        "cert_id": 3, "enabled": True, "websockets": False, "managed": False}
    assert hosts[1]["managed"] and hosts[1]["domains"] == ["a.example.com", "b.example.com"]
    fake.certs[2]["expires_on"] = "?"
    certs = {c["id"]: c for c in await npm.certs(tok, hosts)}
    assert list(certs) == [4, 3, 5] and certs[5]["days"] is None
    assert certs[3]["used_by"] == [2] and certs[3]["days"] > 1000
    assert certs[4]["days"] < 0 and certs[4]["used_by"] == []


async def test_create_update_and_protections():
    fake, npm, tok = await session()
    h = await npm.create(tok, ["nuevo.example.com", "NUEVO.example.com"], "http://192.0.2.9:8096", "new", websockets=True)
    assert h["id"] == 8
    _, _, body = fake.calls[-1]
    assert body["domain_names"] == ["nuevo.example.com"] and body["certificate_id"] == 9 and body["ssl_forced"]
    assert body["allow_websocket_upgrade"] and body["advanced_config"] == ADVANCED and body["block_exploits"]
    await npm.create(tok, ["sinssl.example.com"], "http://192.0.2.9:81", 0)
    assert fake.calls[-1][2]["certificate_id"] == 0 and not fake.calls[-1][2]["ssl_forced"]
    with pytest.raises(NPMError, match="ya está en"):
        await npm.create(tok, ["a.example.com"], "http://192.0.2.9:80", 0)
    for domains in (["no valido"], []):
        with pytest.raises(NPMError):
            await npm.create(tok, domains, "http://192.0.2.9:80", 0)
    for cert in (True, -1, "3"):
        with pytest.raises(NPMError, match="certificado"):
            await npm.create(tok, ["otro.example.com"], "http://192.0.2.9:80", cert)
    await npm.update(tok, 7, ["a.example.com"], "http://192.0.2.10:81", 0)
    assert fake.calls[-1][0] == "PUT" and fake.calls[-1][2]["forward_host"] == "192.0.2.10"
    with pytest.raises(NPMError, match="NPM"):
        await npm.update(tok, 2, ["archivos.example.com"], "http://192.0.2.9:1", 3)
    with pytest.raises(NPMError, match="panel"):
        await npm.update(tok, 7, ["a.example.com"], "http://192.0.2.9:80", 0, protect_ports=(81,))
    with pytest.raises(NPMError):
        await npm.update(tok, 99, ["z.example.com"], "http://192.0.2.9:80", 0)


async def test_toggle_delete_renew():
    fake, npm, tok = await session()
    await npm.toggle(tok, 7, False)
    assert fake.hosts[1]["enabled"] is False
    await npm.toggle(tok, 7, False)
    await npm.toggle(tok, 2, False)
    with pytest.raises(NPMError, match="panel"):
        await npm.toggle(tok, 7, True, protect_ports=(80,))
    with pytest.raises(NPMError, match="panel"):
        await npm.delete(tok, 7, protect_ports=(80,))
    await npm.delete(tok, 7)
    assert [h["id"] for h in fake.hosts] == [2]
    await npm.renew(tok, 3)
    assert fake.calls[-1][:2] == ("POST", "/api/nginx/certificates/3/renew")
    with pytest.raises(NPMError, match="usa"):
        await npm.delete_cert(tok, 3)
    await npm.delete_cert(tok, 4)
    assert [c["id"] for c in fake.certs] == [3, 5]


@pytest.mark.parametrize("kind, item, name", [
    ("redirection-hosts", {"domain_names": ["viejo.example.com"]}, "la redirección viejo.example.com"),
    ("dead-hosts", {"domain_names": ["nada.example.com"]}, "el host 404 nada.example.com"),
    ("streams", {"incoming_port": 8443}, "el stream del puerto 8443"),
])
async def test_cert_used_by_something_else_is_not_deleted(kind, item, name):
    fake, npm, tok = await session()
    fake.other[kind] = [{"id": 1, "certificate_id": 4, **item}, {"id": 2, "certificate_id": 0, **item}]
    certs = {c["id"]: c for c in await npm.certs(tok, await npm.hosts(tok))}
    assert certs[4]["used_by"] == [] and certs[4]["others"] == [name] and certs[5]["others"] == []
    with pytest.raises(NPMError, match=name):
        await npm.delete_cert(tok, 4)
    assert [c["id"] for c in fake.certs] == [3, 4, 5]
    fake.other[kind] = []
    await npm.delete_cert(tok, 4)
    assert [c["id"] for c in fake.certs] == [3, 5]


async def test_cert_is_not_deleted_when_its_uses_cannot_be_seen():
    fake, npm, tok = await session()
    del fake.other["streams"]  # la cuenta no tiene permiso para verlos
    assert {c["others"] for c in await npm.certs(tok, await npm.hosts(tok))} == {None}
    with pytest.raises(NPMError, match="algo más"):
        await npm.delete_cert(tok, 4)
    assert [c["id"] for c in fake.certs] == [3, 4, 5]


async def test_update_keeps_forced_https_with_the_same_certificate():
    fake, npm, tok = await session()
    fake.hosts[1].update(certificate_id=3, ssl_forced=False)  # así lo tiene puesto en NPM
    await npm.update(tok, 7, ["a.example.com"], "http://192.0.2.10:81", 3)
    assert fake.hosts[1]["ssl_forced"] is False
    await npm.update(tok, 7, ["a.example.com"], "http://192.0.2.10:81", 5)
    assert fake.hosts[1]["ssl_forced"] is True
    await npm.update(tok, 7, ["a.example.com"], "http://192.0.2.10:81", 0)
    assert fake.hosts[1]["ssl_forced"] is False


async def test_npm_refuses_redirects():
    import httpx
    from app.npm import NPM

    requests = []

    def redirect(req):
        requests.append(req.url.host)
        return httpx.Response(307, headers={"Location": "https://other.example.com/"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(redirect), follow_redirects=True) as client:
        with pytest.raises(NPMError, match="redirige"):
            await NPM("http://npm:81", client).login("test@example.com", "test")
    assert requests == ["npm"]
