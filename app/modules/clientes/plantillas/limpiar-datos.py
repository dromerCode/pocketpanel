#!/usr/bin/env python3
"""Deja una copia de los datos de producción lista para usarla en pruebas sin que pueda avisar a nadie.

Uso: limpiar-datos.py <carpeta>

- Borra las claves de avisos push (archivos con «vapid» en el nombre) y la clave de sesión (secret_key): la prueba
  crea las suyas, y con claves nuevas ninguna suscripción vieja serviría aunque quedara alguna.
- En las bases de datos SQLite vacía las tablas de suscripciones push (nombre con suscrip/subscri/push o con una
  columna «endpoint»).
- En los JSON, vacía los que guardan suscripciones push (tienen «endpoint» y «p256dh»).
Imprime lo que ha quitado.
"""
import json
import os
import re
import sqlite3
import sys

TABLA = re.compile(r"suscrip|subscri|push", re.I)
root = sys.argv[1]
cambios = 0


def es_sqlite(f):
    try:
        with open(f, "rb") as h:
            return h.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def tiene_suscripciones(x):
    if isinstance(x, dict):
        if "endpoint" in x and ("p256dh" in json.dumps(x) or "keys" in x):
            return True
        return any(tiene_suscripciones(v) for v in x.values())
    if isinstance(x, list):
        return any(tiene_suscripciones(v) for v in x)
    return False


for d, _, files in os.walk(root):
    for name in files:
        f = os.path.join(d, name)
        rel = os.path.relpath(f, root)
        if "vapid" in name.lower() or name == "secret_key":
            os.remove(f)
            print(f"  borrado {rel} (clave)")
            cambios += 1
        elif es_sqlite(f):
            c = sqlite3.connect(f)
            for (t,) in c.execute("select name from sqlite_master where type='table'").fetchall():
                cols = [r[1] for r in c.execute(f'pragma table_info("{t}")')]
                if TABLA.search(t) or "endpoint" in cols:
                    k = c.execute(f'select count(*) from "{t}"').fetchone()[0]
                    c.execute(f'delete from "{t}"')
                    print(f"  {rel}: vaciada la tabla {t} ({k} filas)")
                    cambios += 1
            c.commit()
            c.close()
        elif name.endswith(".json"):
            try:
                x = json.load(open(f))
            except (OSError, ValueError):
                continue
            if tiene_suscripciones(x):
                json.dump({} if isinstance(x, dict) else [], open(f, "w"))
                print(f"  {rel}: vaciado (suscripciones push)")
                cambios += 1

print(f"  {cambios} cosa(s) quitada(s)" if cambios else "  no había suscripciones ni claves de avisos")
