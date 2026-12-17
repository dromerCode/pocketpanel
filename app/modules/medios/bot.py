"""Lo que contesta el bot de Telegram (app/telegram.py, que es quien lleva y trae los mensajes): {"texto": HTML de Telegram,
"foto": URL o None, "botones": filas de {"texto", "boton"}}.

Un botón lleva todo lo que hace falta para contestarlo («s|tt123|6|0»), así que no hay conversaciones que guardar. Cabe en
los 64 bytes de Telegram porque las opciones van con su código corto (descargas.Opciones), que caduca a las dos horas.
Solo se puede buscar, descargar lo que salga de una búsqueda y mirar cómo va: lo demás, desde el panel."""
import html
import inspect
from datetime import datetime

from fastapi import HTTPException

from .avisos import QUIEN, portada

RESULTADOS = 8
EPISODIOS = 40       # botones por página
DESCARGAS = 12
MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
IDIOMAS = {"es": "español", "lat": "latino", "en": "inglés", "ja": "japonés", "ko": "coreano", "zh": "chino", "fr": "francés",
           "it": "italiano", "de": "alemán", "pt": "portugués", "ru": "ruso", "hi": "hindi", "th": "tailandés", "cs": "checo", "pl": "polaco", "nl": "neerlandés", "tr": "turco", "uk": "ucraniano", "hu": "húngaro"}
SUBS = {"si": "✓ subs en español", "quiza": "puede traer subs en español", "no": "sin subs en español", "no_dice": "no dice si trae subs"}
ORDENES = [("descargas", "Cómo van las descargas"), ("ayuda", "Qué se puede hacer")]
AYUDA = ("Escribe el título de una película o una serie y elige.\n\n/descargas — cómo van las descargas\n\n"
         "Seguir series, pausar y quitar se hace desde el panel.")
AYUDA_OTROS = ("Escribe el título de una película o una serie y elige. Te aviso cuando termine de descargarse.\n\n"
               "/descargas — cómo va lo que has pedido")
CADUCADO = "Ese botón ya no vale. Vuelve a buscar."


def e(x) -> str:
    return html.escape(str(x), quote=False)


def b(texto: str, *partes) -> dict:
    return {"texto": texto, "boton": "|".join("" if p is None else str(p) for p in partes)}


def filas(botones: list[dict], n: int) -> list[list[dict]]:
    return [botones[i:i + n] for i in range(0, len(botones), n)]


def msg(texto: str, botones=(), foto: str | None = None) -> dict:
    return {"texto": texto[:4000], "foto": foto, "botones": [f for f in botones if f]}


def tam(n) -> str:
    if not n:
        return "tamaño desconocido"
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


def nombre(t: dict) -> str:
    return f"{t['titulo']} ({t['anio']})" if t.get("anio") else t["titulo"]


def temp(n: int) -> str:
    return f"Temporada {n}" if n else "Especiales"


def dia(f: datetime) -> str:
    return f"{f.day} {MESES[f.month - 1]}"


class Bot:
    """`api`: las funciones del módulo (api.py): buscar, titulo, opciones, anadir, temporada, descargas, tarea, tengo; `queda()`,
    la frase de lo que puede bajar aún quien escribe (None: sin límite); `de_que(código)`, la opción de un botón; `carpeta(t)`, en cuál va."""
    def __init__(self, api, idiomas: list[str]):
        self.api, self.idiomas = api, idiomas

    async def contesta(self, texto: str | None, boton: str | None) -> dict:
        try:
            return await (self.boton(boton) if boton else self.texto(texto or ""))
        except HTTPException as err:  # lo que la app enseñaría como error
            return msg(f"⚠ {e(err.detail)}")

    async def texto(self, texto: str) -> dict:
        orden, _, resto = texto.strip().partition(" ")
        if not orden.startswith("/"):
            return await self.busca(texto)
        orden = orden[1:].split("@")[0].lower()
        if orden == "descargas":
            return await self.descargas()
        return await self.busca(resto) if orden == "buscar" and resto.strip() else msg(self.ayuda())

    def ayuda(self) -> str:
        return AYUDA_OTROS + (f"\n\n{q}" if (q := self.api.queda()) else "") if QUIEN.get() else AYUDA

    async def boton(self, boton: str) -> dict:
        que, *p = boton.split("|")
        fn = {"t": self.titulo, "s": self.temporada, "o": self.opciones, "a": self.anadir, "f": self.faltan, "j": self.tarea,
              "d": self.descargas}.get(que)
        try:
            inspect.signature(fn).bind(*p)
            return await fn(*p)
        except (TypeError, ValueError):  # de una versión anterior, o inventado
            return msg(CADUCADO)

    async def busca(self, q: str) -> dict:
        rs = (await self.api.buscar(q))["resultados"][:RESULTADOS]
        if not rs:
            return msg(f"No encuentro «{e(q)}».")
        return msg(f"Resultados de «{e(q)}»:", [[b(f"{'🎬' if r['tipo'] == 'movie' else '📺'} {nombre(r)}"[:60], "t", r["tipo"], r["id"])] for r in rs])

    async def titulo(self, tipo: str, iid: str) -> dict:
        if tipo == "movie":
            return await self.opciones(tipo, iid)
        t = await self.api.titulo(tipo, iid)
        hay = await self.api.tengo(t)
        bs = []
        for s in sorted(t["temporadas"], key=lambda s: (not s["temporada"], s["temporada"])):
            eps = [x["episodio"] for x in s["episodios"] if x["emitido"]]
            if eps:
                bs.append(b(("✓ " if all((s["temporada"], n) in hay for n in eps) else "") + temp(s["temporada"]), "s", iid, s["temporada"], 0))
        return msg(f"<b>{e(nombre(t))}</b>" + ("" if bs else "\nAún no ha salido ningún capítulo."), filas(bs[:90], 2), t.get("poster"))

    async def temporada(self, iid: str, s: str, pag: str = "0") -> dict:
        s, pag = int(s), int(pag)
        t = await self.api.titulo("series", iid)
        suya = next((x for x in t["temporadas"] if x["temporada"] == s), None)
        if not suya:
            return msg(CADUCADO)
        hay = await self.api.tengo(t)
        salen = [x for x in suya["episodios"] if x["emitido"]]
        faltan = [x for x in salen if (s, x["episodio"]) not in hay]
        texto = f"<b>{e(nombre(t))}</b> · {temp(s)}\n" + (
            "Los tienes todos." if not faltan else f"Tienes {len(salen) - len(faltan)} de {len(salen)}." if len(faltan) < len(salen) else f"{len(salen)} capítulos.")
        if prox := next((x for x in suya["episodios"] if not x["emitido"] and x.get("fecha")), None):
            texto += f"\nEl {prox['episodio']} sale el {dia(datetime.fromisoformat(str(prox['fecha']).replace('Z', '+00:00')).astimezone())}."
        pag = max(0, min(pag, (len(salen) - 1) // EPISODIOS))
        ven = salen[pag * EPISODIOS:(pag + 1) * EPISODIOS]
        return msg(texto, [
            *filas([b(("" if x in faltan else "✓") + str(x["episodio"]), "o", "series", iid, s, x["episodio"]) for x in ven], 5),
            [b("← Anteriores", "s", iid, s, pag - 1)] * (pag > 0) + [b("Siguientes →", "s", iid, s, pag + 1)] * ((pag + 1) * EPISODIOS < len(salen)),
            [b(f"⬇ Elegir por mí los {len(faltan)} que faltan" if len(faltan) > 1 else "⬇ Elegir por mí el que falta", "f", iid, s)] if faltan else [],
            [b("Torrents de la temporada entera", "o", "series", iid, s)],
            [b("← Temporadas", "t", "series", iid)]], t.get("poster"))

    async def opciones(self, tipo: str, iid: str, s: str = "", ep: str = "", idioma: str = "") -> dict:
        s, ep = int(s) if s else None, int(ep) if ep else None
        todos = idioma == "*"
        r = await self.api.opciones(tipo, iid, s, ep, "" if todos else idioma, todos)
        peli, entera = tipo == "movie", tipo == "series" and ep is None
        que = "" if peli else f" · {temp(s)}" if entera else f" · {s}x{ep:02d}"
        lineas, bs = [f"<b>{e(nombre(r['titulo']))}</b>{que}"], []
        if r["tengo"]:
            lineas.append("✓ Ya lo tienes o está bajando.")
        if q := self.api.queda():
            lineas.append(q)
        for i, o in enumerate(r["opciones"], 1):
            datos = [o["calidad"], tam(o["tamano"]) + (" el pack" if o["pack"] and o["tamano_de"] == "torrent" else ""),
                     f"{o['seeds']} seeds" if o["seeds"] is not None else None,
                     ", ".join(IDIOMAS.get(k, k) for k in o["audio"][:4]) or "no dice el idioma", SUBS.get(o["subs_es"]),
                     "de un pack: solo este capítulo" if o["pack"] and not peli and not entera else "trae varias películas" if o["pack"] and peli else None]
            lineas.append(f"\n<b>{i}.</b> {e(o['nombre'][:160])}\n{e(' · '.join(d for d in datos if d))}\n<i>{e(', '.join(o['proveedores']))}</i>")
            modo = ("p?" if o["pack"] else "") if peli else ("f" if r["faltan"] and len(r["faltan"]) < r["emitidos"] else "") if entera else "e" if o["pack"] else ""
            bs.append(b(f"⬇ {i}", "a", o["opcion"], modo))
        if not r["opciones"]:
            lineas.append("No hay " + ("ningún torrent con la temporada entera" if entera else "ninguna opción") + ("." if todos else " en tus idiomas."))
        suyos = list(dict.fromkeys("es" if k == "lat" else k for k in self.idiomas))
        otros = [("", "Todos")] + [(k, IDIOMAS.get(k, k).capitalize()) for k in suyos] if len(suyos) > 1 else [("", "Mis idiomas")] if todos else []
        if r["otros_idiomas"] and not todos:
            otros.append(("*", f"Otros idiomas ({r['otros_idiomas']})"))
        return msg("\n".join(lineas), [bs, *filas([b(("• " if k == idioma else "") + txt, "o", tipo, iid, s, ep, k) for k, txt in otros], 3),
                                       [] if peli else [b("← Capítulos", "s", iid, s, 0)]])

    async def dudosa(self, t: dict, *boton) -> dict | None:
        """Si no está claro si es anime, se pregunta en qué carpeta va: el mismo botón, con la respuesta detrás."""
        c = await self.api.carpeta(t)
        return msg(f"No está claro si <b>{e(t['titulo'])}</b> es anime. ¿En qué carpeta va?",
                   [[b(n, *boton, k) for n, k in zip(c["nombres"], ("normal", "anime"))]]) if c and c["anime"] is None else None

    async def anadir(self, cod: str, modo: str = "", donde: str = "") -> dict:
        if modo == "p?":
            return msg("Ese torrent trae varias películas y se bajan todas.", [[b("⬇ Bajarlas todas", "a", cod, "p")]])
        x = self.api.de_que(cod)
        if x and not donde and (d := await self.dudosa(x["titulo"], "a", cod, modo)):
            return d
        try:
            r = await self.api.anadir({"opcion": cod, "carpeta": donde, **{"e": {"solo": "este"}, "f": {"solo": "faltan"}, "p": {"pack": True}}.get(modo, {})})
        except HTTPException as err:
            return msg(f"⚠ {e(err.detail)}", [[b("← Otras opciones", "o", x["titulo"]["tipo"], x["titulo"]["id"], x["temporada"], x["episodio"])]] if x else [])
        return msg(f"⬇ Añadido a qBittorrent:\n{e(r['nombre'])}", [[b("Ver descargas", "d")]], x and portada(x["titulo"]))

    async def faltan(self, iid: str, s: str, donde: str = "") -> dict:
        if not donde and (d := await self.dudosa(await self.api.titulo("series", iid), "f", iid, int(s))):
            return d
        r = await self.api.temporada({"id": iid, "temporada": int(s), "carpeta": donde})
        return msg("Buscando la mejor opción de cada capítulo que falta…", [[b("Ver cómo va", "j", r["tarea"])]])

    async def tarea(self, tid: str) -> dict:
        j = await self.api.tarea(tid)
        sigue = j["status"] == "running"
        return msg(f"<b>{e(j['name'])}</b>\n" + e("\n".join(x[:140] for x in j["lines"][-15:]) or "Buscando…"),
                   [[b("↻ Actualizar", "j", tid)] if sigue else [b("Ver descargas", "d")]])

    async def descargas(self) -> dict:
        vs = (await self.api.descargas())["titulos"]
        lineas = []
        for v in vs[:DESCARGAS]:
            bajan, s = [d for d in v["descargas"] if not d["done"]], v["siguiendo"]
            if bajan:
                total = sum(d["size"] or 1 for d in bajan)
                dl = sum(d["dl"] or 0 for d in bajan)
                como = ("en pausa" if all(d["paused"] for d in bajan) else f"{tam(dl)}/s" if dl else "parado" if any(d["parado"] for d in bajan) else "esperando")
                n = f" · {len(bajan)} torrents" if len(bajan) > 1 else ""
                lineas.append(f"⬇ <b>{e(v['titulo'])}</b>\n{int(100 * sum((d['progress'] or 0) * (d['size'] or 1) for d in bajan) / total)} %{n} · {como}")
            elif s:
                prox = s["proximo"]
                lineas.append(f"👁 <b>{e(v['titulo'])}</b>\n" + (f"buscando {', '.join(s['buscando'][:5])}" if s["buscando"] else f"{prox['episodio']} el {dia(datetime.fromtimestamp(prox['cuando']))}" if prox else "al día"))
            else:
                lineas.append(f"✓ {e(v['titulo'])}")
        if len(vs) > DESCARGAS:
            lineas.append(f"Y {len(vs) - DESCARGAS} más en el panel.")
        if q := self.api.queda():
            lineas.append(q)
        return msg("\n\n".join(lineas) or "No hay ninguna descarga.", [[b("↻ Actualizar", "d")]])
