"""La ficha de cada descarga hecha desde aquí: qué es, en qué estado está y qué falta por hacer con ella. Todos los campos y
todos los estados están en este fichero; las guarda almacen.py.

    bajando ──► (terminada) ──► terminado            si no se miran los subtítulos
       │                   └──► pendiente ◄──► incluidos · bajados · no_hacen_falta · faltan · sin_mirar · error
       └──► quitado · descartado   de ahí no se sale: si se vuelve a pedir, es una ficha nueva

Lo que pasa mientras baja lo lleva gestor.py; los subtítulos, subtitulos.py; lo que se cuenta, avisos.py."""
import logging

log = logging.getLogger("pocketpanel.medios")
MAX = 1000  # las que se recuerdan; las que tienen algo pendiente no se olvidan nunca

BAJANDO = "bajando"
FUERA = ("quitado", "descartado")  # ya no está: la ha quitado alguien, o no servía
SUBS = ("pendiente", "incluidos", "bajados", "no_hacen_falta", "faltan", "sin_mirar", "error")
ESTADOS = (BAJANDO, "terminado", *SUBS, *FUERA)

CAMPOS = {
    # Qué es
    "id": None, "tipo": None, "titulo": "", "anio": None, "poster": None, "temporada": None, "episodio": None,
    "nombre": "",         # el del torrent
    "pack": None,         # None, "temporada" o "varias"
    "grupo": None,        # en qué se oye (perfiles.py)
    "perfil": None, "original": None,  # "doblaje" o "vos", y el idioma en que se rodó
    "estado": BAJANDO, "detalle": "",
    # Quién la ha pedido
    "auto": False,        # la ha elegido una serie que se sigue
    "pedido": False,      # elegida a mano al seguir la serie
    "de": None, "de_nombre": None,  # el invitado del bot; None: el dueño
    # Qué trae
    "quiere": None,       # de un pack, solo esos [[temporada, episodio]]; None: entero
    "eps": None,          # los episodios que trae, en cuanto se sabe
    "pista": None,        # [archivo, temporada, episodio]: lo que dijo el proveedor
    "archivos": None,     # {archivo: [temporada, episodio]}
    "bytes": None,        # lo que ocupa de verdad
    "mirado": False,      # se ha comprobado que trae un vídeo
    "sospecha": "",       # por qué se ha parado: no trae ninguno, o trae un programa
    "previsto": 0,        # lo que se calculó que ocuparía, hasta saberlo
    "elegido": True,      # de un pack: ya se han marcado los archivos
    "existia": False,     # el torrent ya estaba en qBittorrent al pedirla
    # Cómo va
    "visto": False,       # qBittorrent ha dicho alguna vez que la tiene
    "terminado": False,
    "parado": False,      # atascada
    "relevado": False,    # ya se ha buscado otra
    "sustituye": None,    # el hash de la que se quita cuando esta empiece a bajar
    "mejora": False,      # lo que sustituye ya se tenía: solo es una versión mejor
    "malos": None,        # hashes que ya se han probado
    # Al terminar
    "nombrar": False,     # hay que cambiarle el nombre: True, o desde cuándo se intenta
    "antes": None,        # {nombre nuevo: el que traía}
    "videos": None,       # {archivo: qué pasa con sus subtítulos}
    "cuando": 0, "intentos": 0,  # cuándo se vuelven a mirar, y cuántas veces van
    "cortes": 0,          # las que no se ha podido porque no contestaba el servidor o qBittorrent
    "sin_es": False,      # se quería en español y no se oye en español
    "avisa": False,       # aún no se ha contado (avisos.py)
}


class Ficha(dict):
    """Un diccionario que solo admite los CAMPOS (uno mal escrito es un error, no un campo nuevo) y los da con su valor de
    siempre si no están. El estado se cambia con `pasa`."""
    def __init__(self, d: dict):
        super().__init__()
        self.update(d)

    def __missing__(self, k):
        return CAMPOS[k]

    def __setitem__(self, k, v):
        if k not in CAMPOS:
            raise KeyError(f"la ficha de una descarga no tiene «{k}»")
        if k == "estado" and v not in ESTADOS:
            raise ValueError(f"«{v}» no es un estado")
        super().__setitem__(k, v)

    def update(self, *a, **kw):
        for k, v in dict(*a, **kw).items():
            self[k] = v

    def pasa(self, estado: str, **mas) -> bool:
        """Cambia de estado, con lo que venga. False, y no toca nada, si ya se había quitado: lo que estuviera a medias con
        ella (mirar sus subtítulos, por ejemplo) no la resucita."""
        if self["estado"] in FUERA and estado != self["estado"]:
            return False
        self.update(estado=estado, **mas)
        return True

    @property
    def bajando(self) -> bool:
        return self["estado"] == BAJANDO

    @property
    def fuera(self) -> bool:
        return self["estado"] in FUERA

    @property
    def por_gestionar(self) -> bool:
        """gestor.py tiene algo que hacer con ella."""
        return self.bajando or bool(self["sustituye"] or self["nombrar"] or not self["elegido"])

    @property
    def episodios(self) -> list[tuple[int, int]]:
        """Los que trae o, si aún no se sabe, los que se le piden."""
        return [tuple(e) for e in self["eps"] or self["quiere"] or []]


def leer(d: dict) -> Ficha | None:
    """Una guardada. Lo que ya no se usa se deja caer; None si no se entiende."""
    if d.get("estado") not in ESTADOS:
        return None
    return Ficha({k: v for k, v in d.items() if k in CAMPOS})


class Fichas:
    """{hash: Ficha}, de la más antigua a la más nueva."""
    def __init__(self, almacen):
        self.tabla = almacen.descargas
        self.d: dict[str, Ficha] = {h: x for h, y in self.tabla.cargar().items() if (x := leer(y))}

    def guardar(self) -> None:
        sobran = len(self.d) - MAX
        if sobran > 0:
            viejas = [h for h, x in self.d.items() if not x.por_gestionar and x["estado"] != "pendiente"]
            for h in viejas[:sobran]:
                del self.d[h]
        self.tabla.guardar(self.d)

    def apuntar(self, x: dict, quiere: list | None = None, auto: bool = False, sustituye: str | None = None,
                existia: bool = False) -> Ficha:
        """Se acaba de mandar a qBittorrent. `quiere`: de un pack, solo esos [(temporada, episodio)]; None, entero.
        `auto`: lo ha elegido una serie que se sigue. `sustituye`: el hash del que se quita cuando este empiece a bajar."""
        o, t, p = x["opcion"], x["titulo"], x.get("perfil") or {}
        self.d.pop(o["hash"], None)
        self.tabla.al_final(o["hash"])
        ficha = self.d[o["hash"]] = Ficha({
            "id": t["id"], "tipo": t["tipo"], "titulo": t["titulo"], "anio": t.get("anio"), "poster": t.get("poster"),
            "temporada": x["temporada"], "episodio": x["episodio"], "pack": o["pack"], "nombre": o["nombre"], "grupo": o.get("grupo"),
            "perfil": p.get("id"), "original": p.get("idioma_original"), "estado": BAJANDO, "videos": {},
            "quiere": [list(e) for e in quiere] if quiere else None, "auto": auto, "sustituye": sustituye, "existia": existia,
            "eps": [[x["temporada"], x["episodio"]]] if x["episodio"] is not None and not o["pack"] else None, "avisa": True,
            "pista": [o.get("archivo") or "", x["temporada"], x["episodio"]], "elegido": not o["pack"] or t["tipo"] == "movie"})
        self.guardar()
        return ficha

    def bajando(self, iid: str) -> list[tuple[int | None, int | None]]:
        """Lo que está en camino de un título: (temporada, episodio); sin episodio, la temporada entera."""
        return [e for x in self.d.values() if x["id"] == iid and x.bajando
                for e in x.episodios or ([] if x["pack"] == "varias" else [(x["temporada"], None if x["pack"] else x["episodio"])])]

    def con_relevo(self) -> set[str]:
        """Las que ya tienen otra bajando para sustituirlas."""
        return {x["sustituye"] for x in self.d.values() if x["sustituye"] and x.bajando}

    def vista(self, h: str) -> dict | None:
        """{"estado", "detalle"} de los subtítulos de una descarga. None: no se añadió desde aquí."""
        x = self.d.get(h)
        return {"estado": x["estado"], "detalle": x["detalle"]} if x else None

    @staticmethod
    def titulo(x: dict) -> str:
        if x["tipo"] == "movie":
            return f"{x['titulo']} ({x['anio']})" if x.get("anio") else x["titulo"]
        if x["episodio"] is not None:
            return f"{x['titulo']} {x['temporada']}x{x['episodio']:02d}"
        return f"{x['titulo']} T{x['temporada']}" if x["pack"] != "varias" else x["titulo"]
