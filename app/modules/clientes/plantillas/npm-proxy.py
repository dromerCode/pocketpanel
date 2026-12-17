#!/usr/bin/env python3
"""Deja los proxies de Nginx Proxy Manager (casa) de un proyecto como dice proyectos.conf.

Uso: npm-proxy.py <nombre> <puerto> <ip> <carpeta-certs> [--antes "dominios de antes"] [dominios...]

Por cada zona (example.com) hay un proxy con los dominios del proyecto en esa zona, que reenvía a <ip>:<puerto> con el
certificado de origen de Cloudflare. Crea los que falten, actualiza dominios y puerto de los que existan y borra los
que se queden sin dominios (los de --antes que ya no estén). Credenciales: $NPM_CRED (correo y contraseña; por
defecto ~/.config/npm-cred). API de NPM: $NPM_API (por defecto http://127.0.0.1:81/api).
"""
import json
import os
import sys
import urllib.request

args = sys.argv[1:]
antes = []
if "--antes" in args:
    i = args.index("--antes")
    antes = args[i + 1].split()
    del args[i:i + 2]
n, puerto, ip, certdir, *doms = args
API = os.environ.get("NPM_API", "http://127.0.0.1:81/api").rstrip("/")
cred = [l.strip() for l in open(os.environ.get("NPM_CRED") or os.path.expanduser("~/.config/npm-cred")) if l.strip()]


def req(method, path, data=None, token=None, raw=None, ctype="application/json"):
    h = {"Content-Type": ctype}
    if token:
        h["Authorization"] = "Bearer " + token
    body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
    r = urllib.request.urlopen(urllib.request.Request(API + path, data=body, headers=h, method=method)).read()
    return json.loads(r) if r.strip() else None


def zona(d):
    return ".".join(d.split(".")[-2:])


tok = req("POST", "/tokens", {"identity": cred[0], "secret": cred[1]})["token"]
certs = req("GET", "/nginx/certificates", token=tok)
hosts = req("GET", "/nginx/proxy-hosts", token=tok)
nuestros = set(doms) | set(antes)

for z in sorted({zona(d) for d in nuestros}):
    quiero = [d for d in doms if zona(d) == z]
    # proxies que ya tienen alguno de los dominios (de ahora o de antes) de esta zona
    suyos = [h for h in hosts if any(d in nuestros and zona(d) == z for d in h["domain_names"])]
    if not quiero:
        for h in suyos:
            resto = [d for d in h["domain_names"] if d not in nuestros]
            if resto:
                req("PUT", f"/nginx/proxy-hosts/{h['id']}", {"domain_names": resto}, token=tok)
                print(f"  NPM: quitados de un proxy compartido los dominios de {z}")
            else:
                req("DELETE", f"/nginx/proxy-hosts/{h['id']}", token=tok)
                print(f"  NPM: proxy borrado ({', '.join(h['domain_names'])})")
        continue

    nombre = f"Cloudflare origen {z}"
    c = next((c for c in certs if c["nice_name"] == nombre), None)
    if not c:
        c = req("POST", "/nginx/certificates", {"provider": "other", "nice_name": nombre}, token=tok)
        b = "----npmlimite"
        partes = []
        for campo, f in (("certificate", f"{certdir}/{z}.pem"), ("certificate_key", f"{certdir}/{z}.key")):
            partes.append(f'--{b}\r\nContent-Disposition: form-data; name="{campo}"; filename="{os.path.basename(f)}"\r\n'
                          f'Content-Type: application/octet-stream\r\n\r\n'.encode() + open(f, "rb").read() + b"\r\n")
        req("POST", f"/nginx/certificates/{c['id']}/upload", token=tok, raw=b"".join(partes) + f"--{b}--\r\n".encode(),
            ctype=f"multipart/form-data; boundary={b}")
        print(f"  certificado de {z} subido a NPM")

    if suyos:
        h, sobran = suyos[0], suyos[1:]
        otros = [d for d in h["domain_names"] if d not in nuestros]   # por si alguien añadió más a mano
        nuevos = quiero + otros
        if sorted(h["domain_names"]) != sorted(nuevos) or int(h["forward_port"]) != int(puerto) or h["forward_host"] != ip:
            req("PUT", f"/nginx/proxy-hosts/{h['id']}",
                {"domain_names": nuevos, "forward_host": ip, "forward_port": int(puerto)}, token=tok)
            print(f"  NPM: proxy actualizado: {', '.join(nuevos)} -> {ip}:{puerto}")
        else:
            print(f"  {z}: ya hay proxy en NPM")
        for s in sobran:   # dominios del proyecto repartidos en más de un proxy: se dejan en uno
            resto = [d for d in s["domain_names"] if d not in nuestros]
            if resto:
                req("PUT", f"/nginx/proxy-hosts/{s['id']}", {"domain_names": resto}, token=tok)
            else:
                req("DELETE", f"/nginx/proxy-hosts/{s['id']}", token=tok)
        continue

    req("POST", "/nginx/proxy-hosts", {
        "domain_names": quiero, "forward_scheme": "http", "forward_host": ip, "forward_port": int(puerto),
        "certificate_id": c["id"], "ssl_forced": True, "http2_support": True, "block_exploits": True,
        "allow_websocket_upgrade": True, "caching_enabled": False, "hsts_enabled": False, "hsts_subdomains": False,
        "access_list_id": 0, "advanced_config": "real_ip_header CF-Connecting-IP;", "meta": {}, "locations": []}, token=tok)
    print(f"  proxy creado en NPM: {', '.join(quiero)} -> {ip}:{puerto}")
