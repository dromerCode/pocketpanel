import asyncio
import json

import httpx
import pytest

from app.webs import DEFAULTS, SiteMonitor, WebsError, check_site, label, load_webs, npm_hosts_urls, save_webs


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_check_site_ok_and_error():
    h = client(lambda r: httpx.Response(200) if r.url.host == "a.example.com" else httpx.Response(502))
    ok = await check_site(h, "https://a.example.com")
    assert ok["ok"] is True and ok["status"] == 200 and ok["ms"] >= 0 and ok["error"] is None
    bad = await check_site(h, "https://b.example.com")
    assert bad["ok"] is False and bad["status"] == 502 and bad["error"] == "HTTP 502"


async def test_check_site_unreachable():
    def boom(r):
        raise httpx.ConnectError("connection refused")
    r = await check_site(client(boom), "https://c.example.com")
    assert r["ok"] is False and r["status"] is None and "connection refused" in r["error"]


def test_label():
    assert label("https://media.example.com/web/") == "media.example.com/web"
    assert label("http://127.0.0.1:8096") == "127.0.0.1:8096"


class Clock:
    def __init__(self):
        self.day = "2026-10-15"


def monitor(tmp_path, states, certs, clock=None, npm=None, extra=None):
    """states: url -> lista de códigos que irá devolviendo (None = sin conexión)."""
    def handler(r):
        url = str(r.url).rstrip("/")
        code = states[url].pop(0) if len(states[url]) > 1 else states[url][0]
        if isinstance(code, Exception):
            raise code
        if code is None:
            raise httpx.ConnectError("refused")
        return httpx.Response(code)

    async def cert(url):
        return certs.get(url)

    async def npm_urls():
        if isinstance(npm, Exception):
            raise npm
        return list(npm or [])

    save_webs(str(tmp_path), {"extra": extra if extra is not None else list(states),
                              "interval": 5, "cert_warn_days": 14})
    clock = clock or Clock()
    return SiteMonitor(str(tmp_path), npm_urls, http=client(handler), cert_days=cert,
                       today=lambda: clock.day), clock


async def test_down_needs_two_failures_and_recovery_is_announced(tmp_path):
    u = "https://a.example.com"
    m, _ = monitor(tmp_path, {u: [200, 502, 502, 502, 200]}, {})
    assert await m.check_all() == []
    assert await m.check_all() == []                       # un fallo suelto no avisa
    assert await m.check_all() == [("a.example.com no responde (HTTP 502)", "/#status")]
    assert await m.check_all() == []                       # no se repite
    assert await m.check_all() == [("a.example.com vuelve a funcionar", "/#status")]


async def test_cert_warning_once_a_day(tmp_path):
    u = "https://a.example.com"
    m, clock = monitor(tmp_path, {u: [200]}, {u: 9})
    assert await m.check_all() == [("El certificado de a.example.com caduca en 9 días", "/#status")]
    assert await m.check_all() == []
    clock.day = "2026-10-16"
    assert len(await m.check_all()) == 1


async def test_results_view(tmp_path):
    u = "https://a.example.com"
    m, _ = monitor(tmp_path, {u: [200]}, {u: 60})
    await m.check_all()
    v = m.view()
    assert v[0]["name"] == "a.example.com" and v[0]["ok"] and v[0]["cert_days"] == 60 and v[0]["checked"]


async def test_tick_respects_interval(tmp_path):
    m, _ = monitor(tmp_path, {"https://a.example.com": [200]}, {})
    calls = []

    async def fake():
        calls.append(1)
        return [("x", "/#status")]

    m.check_all = fake  # type: ignore[method-assign]
    got = [await m.tick(n, 0) for n in range(21)]
    assert len(calls) == 3                     # vueltas 0, 10 y 20: cada 5 min con vueltas de 30 s
    assert got[10] == [("x", "/#status")] and got[5] == []


def _tls_server(tmp_path, days):
    import datetime as dt
    import socket
    import ssl
    import threading

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=days, hours=1)).sign(key, hashes.SHA256()))
    (tmp_path / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
    srv = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = srv.accept()
        try:
            ctx.wrap_socket(conn, server_side=True).close()
        except OSError:
            pass
    threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1]


async def test_cert_days_real_tls(tmp_path):
    from app.webs import cert_days
    port = _tls_server(tmp_path, 30)
    assert await cert_days(f"https://127.0.0.1:{port}/") == 30


async def test_cert_days_http_is_none():
    from app.webs import cert_days
    assert await cert_days("http://127.0.0.1:1/") is None


def test_settings_defaults_and_validation(tmp_path):
    assert load_webs(tmp_path) == DEFAULTS
    for raw in ('{roto', '{"extra": "x", "interval": "5"}', '{"interval": true}'):
        (tmp_path / "webs.json").write_text(raw)
        assert load_webs(tmp_path) == DEFAULTS
    ok = save_webs(tmp_path, {"extra": [" https://a.example.com/ ", "https://a.example.com"],
                              "interval": 10, "cert_warn_days": 7})
    assert ok == {**DEFAULTS, "extra": ["https://a.example.com"], "interval": 10, "cert_warn_days": 7}
    for bad in ({"extra": ["ftp://x"]}, {"extra": ["https://"]}, {"interval": 0}, {"interval": 1441},
                {"cert_warn_days": 0}, {"cert_warn_days": 91}, {"extra": ["https://a.example.com"] * 101},
                {"interval": True}, [], {"extra": ["https://["]}, {"extra": ["https://a.example.com:abc"]},
                {"muted": "https://a.example.com"}, {"muted": [1]}, {"muted": [str(i) for i in range(501)]},
                {"strict_http": 1}):
        with pytest.raises(WebsError):
            save_webs(tmp_path, bad)
    assert load_webs(tmp_path) == ok


def test_npm_hosts_urls():
    hosts = [{"domain_names": ["a.example.com", "b.example.com", "*.example.com", "bad.example.com:81"], "enabled": True, "certificate_id": 3},
             {"domain_names": ["c.example.com"], "enabled": 1, "certificate_id": 0},
             {"domain_names": ["off.example.com"], "enabled": False, "certificate_id": 3}]
    assert npm_hosts_urls(hosts) == ["https://a.example.com", "https://b.example.com", "http://c.example.com"]


async def test_npm_and_extra_merge_and_npm_failure_keeps_last(tmp_path):
    a, b = "https://a.example.com", "https://b.example.com"
    m, _ = monitor(tmp_path, {a: [200], b: [200]}, {}, npm=[b, a], extra=[b])
    await m.check_all()
    assert m.urls() == [a, b]
    assert {r["url"]: r["source"] for r in m.view()} == {a: "npm", b: "npm"}
    m, _ = monitor(tmp_path, {a: [200], b: [200]}, {}, npm=[a], extra=[b])
    await m.check_all()

    async def boom():
        raise RuntimeError("NPM caído")

    m.npm_urls = boom
    assert await m.check_all() == [] and m.urls() == [a, b]
    assert [r["source"] for r in m.view()] == ["npm", "extra"]


async def test_set_settings_applies_and_drops_old_results(tmp_path):
    a, b = "https://a.example.com", "https://b.example.com"
    m, _ = monitor(tmp_path, {a: [200], b: [200]}, {}, extra=[a])
    await m.check_all()
    m.set_settings({"extra": [b], "interval": 5, "cert_warn_days": 14})
    await m.check_all()
    assert [r["url"] for r in m.view()] == [b]
    assert a not in m.results


async def test_npm_timeout_keeps_extra(tmp_path, monkeypatch):
    url = "https://a.example.com"
    m, _ = monitor(tmp_path, {url: [200]}, {})

    async def blocked():
        await asyncio.Event().wait()

    monkeypatch.setattr("app.webs.NPM_TIMEOUT", 0)
    m.npm_urls = blocked
    assert await asyncio.wait_for(m.check_all(), timeout=1) == []
    assert m.view()[0]["ok"] is True


def test_migrate_sites_once(tmp_path):
    from app.webs import migrate_sites

    assert migrate_sites(str(tmp_path), None) is False
    assert not (tmp_path / "webs.json").exists()
    legacy = {"enabled": True, "urls": ["https://a.example.com", "ftp://malo"], "interval": 10, "cert_warn_days": 7}
    assert migrate_sites(str(tmp_path), legacy) is True
    assert load_webs(str(tmp_path)) == {**DEFAULTS, "extra": ["https://a.example.com"], "interval": 10, "cert_warn_days": 7}
    assert migrate_sites(str(tmp_path), {"urls": ["https://b.example.com"]}) is False
    assert load_webs(str(tmp_path))["extra"] == ["https://a.example.com"]


def test_migrate_sites_says_what_it_does_not_keep(tmp_path, caplog):
    from app.webs import migrate_sites

    legacy = {"urls": ["https://a.example.com"], "interval": 5, "cert_warn_days": 120}
    assert migrate_sites(str(tmp_path), legacy) is True
    assert load_webs(str(tmp_path))["cert_warn_days"] == 14
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1 and "cert_warn_days" in warned[0] and "se usa 14" in warned[0]


def test_migrate_sites_without_settings_is_silent(tmp_path, caplog):
    from app.webs import migrate_sites

    assert migrate_sites(str(tmp_path), {"urls": []}) is True
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_migrate_sites_bad_values_use_defaults(tmp_path):
    from app.webs import migrate_sites

    assert migrate_sites(str(tmp_path), {"urls": "no", "interval": "x"}) is True
    assert load_webs(str(tmp_path)) == DEFAULTS


# --- silenciar una web ---

A, B = "https://a.example.com", "https://b.example.com"


async def test_muted_site_keeps_its_state_but_does_not_alert(tmp_path):
    m, clock = monitor(tmp_path, {A: [502], B: [502]}, {A: 3, B: 60})
    m.set_muted(A, True)
    assert await m.check_all() == []                       # tampoco el certificado
    assert await m.check_all() == [("b.example.com no responde (HTTP 502)", "/#status")]
    rows = {r["url"]: r for r in m.view()}
    assert rows[A]["muted"] is True and rows[A]["ok"] is False and rows[A]["error"] == "HTTP 502" and rows[A]["cert_days"] == 3
    assert rows[B]["muted"] is False


async def test_unmuting_a_site_still_down_alerts(tmp_path):
    m, _ = monitor(tmp_path, {A: [502]}, {A: 3})
    m.set_muted(A, True)
    for _ in range(3):
        assert await m.check_all() == []
    m.set_muted(A, False)
    assert await m.check_all() == [("a.example.com no responde (HTTP 502)", "/#status"),
                                   ("El certificado de a.example.com caduca en 3 días", "/#status")]


async def test_recovery_while_muted_is_silent_and_forgotten(tmp_path):
    m, _ = monitor(tmp_path, {A: [502, 502, 200]}, {})
    await m.check_all()
    assert len(await m.check_all()) == 1
    m.set_muted(A, True)
    assert await m.check_all() == []
    m.set_muted(A, False)
    assert await m.check_all() == []


async def test_muting_during_a_check_counts(tmp_path):
    m, _ = monitor(tmp_path, {A: [502]}, {})
    await m.check_all()

    async def cert(url):
        m.set_muted(A, True)

    m.cert_days = cert
    assert await m.check_all() == []


async def test_muted_survives_restart_npm_failure_and_other_settings(tmp_path):
    m, _ = monitor(tmp_path, {A: [404], B: [200]}, {}, npm=[A], extra=[B])
    await m.check_all()
    m.set_muted(A, True)
    m.set_settings({"extra": [B], "interval": 10, "cert_warn_days": 7})   # el formulario no manda las silenciadas
    assert load_webs(tmp_path)["muted"] == [A]

    async def boom():
        raise RuntimeError("NPM caído")

    again = SiteMonitor(str(tmp_path), boom, http=m.http, cert_days=m.cert_days)
    await again.check_all()
    assert again.settings["muted"] == [A]                  # sin la lista de NPM no se olvida
    again.npm_urls = m.npm_urls
    await again.check_all()
    assert {r["url"]: r["muted"] for r in again.view()} == {A: True, B: False}


def test_set_muted_validation(tmp_path):
    m, _ = monitor(tmp_path, {A: [200]}, {})
    for url, muted in ((None, True), (A, "sí"), (A, None), (B, True)):
        with pytest.raises(WebsError):
            m.set_muted(url, muted)
    assert m.set_muted(A, True)["muted"] == [A] and m.set_muted(A, True)["muted"] == [A]
    m.set_settings({"extra": []})
    assert m.set_muted(A, False)["muted"] == []            # quitar el silencio vale aunque ya no se vigile


# --- 401, 403 y 404 ---

@pytest.mark.parametrize("code", [401, 403, 404])
async def test_codes_that_mean_it_answers(tmp_path, code):
    m, _ = monitor(tmp_path, {A: [code]}, {})
    for _ in range(3):
        assert await m.check_all() == []
    row = m.view()[0]
    assert row["ok"] is True and row["status"] == code and row["error"] is None
    m.set_settings({"strict_http": True})
    assert load_webs(tmp_path)["strict_http"] is True
    assert m.view()[0]["ok"] is False                      # se ve al momento, sin esperar a la siguiente vuelta
    assert await m.check_all() == []
    assert await m.check_all() == [(f"a.example.com no responde (HTTP {code})", "/#status")]
    m.set_settings({"strict_http": False})
    assert m.view()[0]["ok"] is True
    assert await m.check_all() == []                       # cambiar la regla no es una recuperación


@pytest.mark.parametrize("code", [400, 410, 429, 500, 502, 503, 504])
async def test_other_errors_are_still_down(code):
    r = await check_site(client(lambda _: httpx.Response(code)), A)
    assert r["ok"] is False and r["error"] == f"HTTP {code}"


async def test_going_from_down_to_404_is_a_recovery(tmp_path):
    m, _ = monitor(tmp_path, {A: [502, 502, 404]}, {})
    await m.check_all()
    assert len(await m.check_all()) == 1
    assert await m.check_all() == [("a.example.com vuelve a funcionar", "/#status")]


# --- datos guardados por una versión anterior ---

def test_old_file_loads_without_losing_anything_and_is_not_rewritten(tmp_path, caplog):
    raw = '{"extra": ["https://a.example.com"], "interval": 10, "cert_warn_days": 7}'
    f = tmp_path / "webs.json"
    f.write_text(raw)
    m = SiteMonitor(str(tmp_path), None)
    assert m.settings == {"extra": [A], "interval": 10, "cert_warn_days": 7, "muted": [], "strict_http": False}
    assert f.read_text() == raw and not caplog.records
    m.set_muted(A, True)
    assert json.loads(f.read_text()) == {**json.loads(raw), "muted": [A], "strict_http": False}


def test_a_bad_value_does_not_lose_the_others(tmp_path, caplog):
    (tmp_path / "webs.json").write_text(json.dumps({"extra": [A], "interval": 10, "muted": "x", "cert_warn_days": -1}))
    assert load_webs(tmp_path) == {**DEFAULTS, "extra": [A], "interval": 10}
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 2


async def test_timeout_and_server_error_count_as_consecutive_failures(tmp_path):
    m, _ = monitor(tmp_path, {A: [503, 403, httpx.ReadTimeout("timeout"), 500]}, {})
    assert await m.check_all() == []
    assert await m.check_all() == []
    assert await m.check_all() == []
    row = m.view()[0]
    assert row["ok"] is False and row["status"] is None and row["error"] == "timeout"
    assert await m.check_all() == [("a.example.com no responde (HTTP 500)", "/#status")]


class Endless(httpx.AsyncByteStream):
    """Un cuerpo que no acaba nunca: si alguien lo lee, el test falla."""
    async def __aiter__(self):
        raise AssertionError("se ha leído el cuerpo de la respuesta")
        yield b""


async def test_check_site_never_reads_bodies_even_when_redirected():
    def handler(r):
        if r.url.path == "/fin":
            return httpx.Response(200, stream=Endless())
        return httpx.Response(302, headers={"location": "/fin"}, stream=Endless())
    r = await check_site(client(handler), "https://a.example.com/")
    assert r["ok"] is True and r["status"] == 200


async def test_check_site_gives_up_on_redirect_loops():
    seen = []

    def handler(r):
        seen.append(r.url)
        return httpx.Response(302, headers={"location": "/otra"})
    r = await check_site(client(handler), "https://a.example.com/")
    assert r["ok"] is False and r["status"] is None and "redirecciones" in r["error"]
    assert len(seen) < 30


async def test_check_site_has_a_total_deadline():
    """Cada salto cabe en el tiempo, pero la suma no."""
    async def handler(r):
        await asyncio.sleep(0.04)
        return httpx.Response(302, headers={"location": "/otra"})
    r = await asyncio.wait_for(check_site(client(handler), "https://a.example.com/", timeout=0.1), 2)
    assert r["ok"] is False and r["status"] is None and "no contesta" in r["error"]


def test_urls_with_credentials_are_refused_without_repeating_them(tmp_path, caplog):
    bad, good = "https://ana:secreta@a.example.com", "https://b.example.com"
    with pytest.raises(WebsError) as e:
        save_webs(str(tmp_path), {"extra": [bad]})
    assert "secreta" not in str(e.value) and "usuario" in str(e.value)
    # Guardada por una versión anterior: se quita esa, no la lista entera
    (tmp_path / "webs.json").write_text(json.dumps({"extra": [bad, good]}))
    assert load_webs(str(tmp_path))["extra"] == [good]
    assert "secreta" not in caplog.text and "usuario" in caplog.text


def test_label_leaves_credentials_and_query_out():
    assert label("https://ana:secreta@a.example.com:8443/x?token=1") == "a.example.com:8443/x"
    assert label("http://[::1]:8096/") == "[::1]:8096"
