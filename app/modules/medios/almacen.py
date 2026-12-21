"""Lo que recuerda el Indexador, en data/medios/medios.db (SQLite): una tabla con las descargas, otra con las series que se
siguen y otra con lo suelto (avisos, muertos, carpetas). Cada fila es un JSON: lo que lleva dentro lo dice fichas.py.

Se escribe solo lo que ha cambiado, y cada guardado entra entero o no entra. Lo de antes (un JSON por cosa) se pasa la
primera vez y se deja al lado como <nombre>.json.migrado."""
import json
import logging
import sqlite3
from pathlib import Path

log = logging.getLogger("pocketpanel.medios")
TABLAS = ("descargas", "series", "cosas")
ANTES = {"descargas": "descargas", "seguidas": "series"}      # fichero → tabla
SUELTOS = ("avisos", "muertos", "carpetas")                  # fichero → fila de «cosas»


class Tabla:
    """Un diccionario {clave: JSON} guardado en una tabla, en el orden en que se añadió."""
    def __init__(self, db: sqlite3.Connection, nombre: str):
        self.db, self.nombre = db, nombre
        self._visto: dict[str, str] = {}

    def cargar(self) -> dict[str, dict]:
        out = {}
        self._visto = {}
        for k, v in self.db.execute(f"SELECT clave, datos FROM {self.nombre} ORDER BY n"):
            try:
                out[k] = json.loads(v)
            except ValueError:
                log.warning("%s: una fila no se entiende (%s)", self.nombre, k)
                continue
            self._visto[k] = v
        return out

    def guardar(self, d: dict) -> None:
        ahora = {k: json.dumps(v, ensure_ascii=False) for k, v in d.items()}
        cambia = [(k, v) for k, v in ahora.items() if self._visto.get(k) != v]
        sobra = [(k,) for k in self._visto if k not in ahora]
        if not cambia and not sobra:
            return
        with self.db:
            self.db.executemany(f"DELETE FROM {self.nombre} WHERE clave = ?", sobra)
            self.db.executemany(f"INSERT INTO {self.nombre} (clave, datos) VALUES (?, ?) "
                                "ON CONFLICT (clave) DO UPDATE SET datos = excluded.datos", cambia)
        self._visto = ahora

    def al_final(self, clave: str) -> None:
        """La próxima vez que se guarde esa clave, irá detrás de todas."""
        if self._visto.pop(clave, None) is not None:
            with self.db:
                self.db.execute(f"DELETE FROM {self.nombre} WHERE clave = ?", (clave,))


class Almacen:
    def __init__(self, data_dir: str):
        self.dir = Path(data_dir) / "medios"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "medios.db"
        try:
            self._abrir()
        except sqlite3.DatabaseError as e:
            if isinstance(e, sqlite3.OperationalError):  # ocupada, sin sitio…: la base está bien
                raise
            # Estropeada: no se tira, se aparta y se empieza de nuevo
            rota = self.path.with_suffix(".db.rota")
            log.error("medios.db no se puede leer (%s): queda en %s y se empieza sin ella", e, rota)
            self.db.close()
            self.path.replace(rota)
            self._abrir()

    def _abrir(self) -> None:
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.path.chmod(0o600)
        with self.db:
            for t in TABLAS:
                self.db.execute(f"CREATE TABLE IF NOT EXISTS {t} (n INTEGER PRIMARY KEY AUTOINCREMENT, clave TEXT NOT NULL UNIQUE, datos TEXT NOT NULL)")
        self.descargas, self.series, self._cosas = (Tabla(self.db, t) for t in TABLAS)
        self._d = self._cosas.cargar()
        self._importar()

    def _json(self, nombre: str):
        try:
            return json.loads((self.dir / f"{nombre}.json").read_text())
        except OSError:
            return None
        except ValueError:
            log.warning("%s.json no se entiende: no se pasa", nombre)
            return None

    def _importar(self) -> None:
        if self.db.execute("PRAGMA user_version").fetchone()[0]:
            return
        for nombre, tabla in ANTES.items():
            if isinstance(d := self._json(nombre), dict):
                getattr(self, tabla).guardar({k: v for k, v in d.items() if isinstance(v, dict)})
        for nombre in SUELTOS:
            if isinstance(d := self._json(nombre), dict):
                self.poner(nombre, d)
        self.db.execute("PRAGMA user_version = 1")
        self.db.commit()
        for nombre in (*ANTES, *SUELTOS):  # ya está dentro
            f = self.dir / f"{nombre}.json"
            if f.exists():
                f.replace(f.with_suffix(".json.migrado"))

    def leer(self, nombre: str) -> dict:
        """Una de las cosas sueltas; {} si no está."""
        d = self._d.get(nombre)
        return json.loads(json.dumps(d)) if isinstance(d, dict) else {}

    def poner(self, nombre: str, d: dict) -> None:
        self._d[nombre] = json.loads(json.dumps(d))
        self._cosas.guardar(self._d)
