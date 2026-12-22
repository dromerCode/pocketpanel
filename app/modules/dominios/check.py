"""Por qué no va un dominio: a dónde apunta, si su certificado vale y si contesta la web. Solo mira, no cambia nada.

Se mira desde este servidor: si el router no deja volver a entrar por la IP pública desde casa, aquí falla y desde
fuera va (se dice en el detalle)."""
import asyncio
import socket
import ssl
import time

import httpx

from ...apikeys import private_ip
from ...npm import HOST_RE

DNS_WAIT, TLS_WAIT, WEB_WAIT = 6, 8, 10
MAX_DOMAINS = 20
ORDER = ("ok", "warn", "bad")
LOOPBACK = "Si desde fuera de casa sí va, es que tu router no deja entrar por la dirección pública desde dentro."
CERT_ERRORS = {10: "ha caducado", 62: "es de otro dominio"}  # códigos de OpenSSL; los demás: no es de confianza


def step(name: str, state: str, detail: str) -> dict:
    return {"name": name, "state": state, "detail": detail}


async def resolve(domain: str) -> list[str]:
    infos = await asyncio.wait_for(asyncio.to_thread(socket.getaddrinfo, domain, 443, 0, socket.SOCK_STREAM), DNS_WAIT)
    return list(dict.fromkeys(i[4][0] for i in infos))


async def cert_days(domain: str, port: int = 443) -> int:
    """Días que le quedan al certificado que sirve; SSLCertVerificationError si un navegador no lo aceptaría."""
    _, w = await asyncio.wait_for(asyncio.open_connection(domain, port, ssl=ssl.create_default_context()), TLS_WAIT)
    try:
        return int((ssl.cert_time_to_seconds(w.get_extra_info("peercert")["notAfter"]) - time.time()) // 86400)
    finally:
        w.close()


async def status(url: str) -> int:
    async with httpx.AsyncClient(verify=False, timeout=WEB_WAIT) as http:  # el certificado ya se ha mirado aparte
        async with http.stream("GET", url) as r:
            return r.status_code


async def _dns(domain: str) -> dict:
    try:
        ips = await resolve(domain)
    except (OSError, UnicodeError):  # TimeoutError también es OSError
        ips = []
    if not ips:
        return step("DNS", "bad", "No apunta a ningún sitio: crea su registro A o CNAME donde tengas el dominio.")
    only_home = all(private_ip(ip) for ip in ips)
    return step("DNS", "ok", f"Apunta a {', '.join(ips)}{' (red privada: solo va desde casa)' if only_home else ''}")


async def _cert(domain: str) -> tuple[dict, bool]:
    """El paso y si tiene sentido seguir (se ha podido conectar)."""
    try:
        days = await cert_days(domain)
    except ssl.SSLCertVerificationError as e:
        why = CERT_ERRORS.get(e.verify_code, "no es de confianza (autofirmado o de una entidad desconocida)")
        return step("Certificado", "bad", f"El que sirve {why}."), True
    except ssl.SSLError:
        return step("Certificado", "bad", "Contesta, pero no por HTTPS: ¿va el puerto 443 a Nginx Proxy Manager?"), False
    except OSError:
        return step("Certificado", "bad", f"No conecta por el puerto 443. {LOOPBACK}"), False
    return step("Certificado", "warn" if days <= 14 else "ok",
                f"Válido, {'caduca hoy' if days < 1 else 'le queda 1 día' if days == 1 else f'le quedan {days} días'}"), True


async def _web(url: str, forward: str) -> dict:
    try:
        code = await status(url)
    except (httpx.HTTPError, httpx.InvalidURL):
        return step("Web", "bad", f"No contesta. {LOOPBACK}")
    if code in (502, 503, 504):
        return step("Web", "bad", f"NPM contesta, pero {forward} no (error {code}): ¿está en marcha y es ese el puerto?")
    if code >= 500:
        return step("Web", "warn", f"Contesta con un error suyo ({code})")
    return step("Web", "ok", f"Contesta ({code})")


async def check_domain(domain: str, https: bool, forward: str) -> dict:
    if "*" in domain:
        steps = [step("DNS", "warn", "Es un comodín: no hay una dirección concreta que comprobar.")]
    elif not HOST_RE.fullmatch(domain):
        steps = [step("DNS", "bad", "El nombre que devuelve NPM no es válido. Revísalo en NPM.")]
    else:
        steps = [await _dns(domain)]
        go = steps[0]["state"] != "bad"
        if go and https:
            s, go = await _cert(domain)
            steps.append(s)
        elif go:
            steps.append(step("Certificado", "warn", "Sin HTTPS: lo que se envía va sin cifrar."))
        if go:
            steps.append(await _web(f"{'https' if https else 'http'}://{domain}/", forward))
    return {"domain": domain, "state": max((s["state"] for s in steps), key=ORDER.index), "steps": steps}


async def check_host(host: dict) -> list[dict]:
    """Un resultado por dominio del host (de NPM.hosts)."""
    return await asyncio.gather(*(check_domain(d, bool(host["cert_id"]), host["forward"]) for d in host["domains"][:MAX_DOMAINS]))


async def check_all(hosts: list[dict]) -> dict:
    """Una sola lectura de NPM. Limita las conexiones simultáneas sin recortar los alias."""
    slots = asyncio.Semaphore(MAX_DOMAINS)

    async def one(h, domain):
        async with slots:
            try:
                return await check_domain(domain, bool(h["cert_id"]), h["forward"])
            except Exception:  # noqa: BLE001  (un fallo aislado no pierde los demás resultados)
                return {"domain": domain, "state": "bad",
                        "steps": [step("Comprobación", "bad", "No se ha podido completar. Vuelve a intentarlo.")]}

    results = await asyncio.gather(*(one(h, d) for h in hosts if h["enabled"] for d in h["domains"]))
    results.sort(key=lambda r: ORDER.index(r["state"]), reverse=True)
    return {"results": results, "disabled": sum(not h["enabled"] for h in hosts)}
