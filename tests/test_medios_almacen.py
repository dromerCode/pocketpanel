"""Lo que recuerda el Indexador: medios.db y las fichas de las descargas."""
import json
import sqlite3

import pytest

from app.modules.medios import fichas
from app.modules.medios.almacen import Almacen
from app.modules.medios.descargas import Carpetas
from app.modules.medios.fichas import Ficha, Fichas
from app.modules.medios.gestor import Muertos


def pedida(h, ep=1, pack=None):
    return {"opcion": {"hash": h, "nombre": "X", "pack": pack}, "titulo": {"id": "tt1", "tipo": "series", "titulo": "X"}, "temporada": 1,
            "episodio": ep}


def test_the_old_files_are_moved_once(tmp_path):
    d = tmp_path / "medios"
    d.mkdir()
    vieja = {"id": "tt1", "tipo": "series", "titulo": "X", "temporada": 1, "episodio": 2, "estado": "bajando", "pack": None, "videos": {},
             "eps": [[1, 2]], "avisado": True}  # «avisado» ya no se usa
    (d / "descargas.json").write_text(json.dumps({"b": vieja, "a": {**vieja, "estado": "incluidos"}, "c": {"estado": "raro"}, "d": 5}))
    (d / "seguidas.json").write_text(json.dumps({"tt1": {"temporadas": [1], "titulo": "X"}}))
    (d / "muertos.json").write_text(json.dumps({"z": 1_800_000_000}))
    (d / "carpetas.json").write_text("{roto")
    a = Almacen(str(tmp_path))
    f = Fichas(a)
    assert list(f.d) == ["b", "a"] and f.d["b"].bajando and "avisado" not in f.d["b"] and f.bajando("tt1") == [(1, 2)]
    assert a.series.cargar()["tt1"]["temporadas"] == [1] and "z" in Muertos(a, lambda: 1_800_000_001) and Carpetas(a).d == {}
    assert sorted(p.name for p in d.iterdir()) == ["carpetas.json.migrado", "descargas.json.migrado", "medios.db", "muertos.json.migrado", "seguidas.json.migrado"]
    assert (d / "medios.db").stat().st_mode & 0o777 == 0o600
    (d / "descargas.json").write_text("{}")  # si vuelve a aparecer uno, no pisa nada
    assert list(Fichas(Almacen(str(tmp_path))).d) == ["b", "a"]


def test_only_what_changes_is_written(tmp_path):
    f = Fichas(Almacen(str(tmp_path)))
    for h in "abc":
        f.apuntar(pedida(h))
    antes = f.tabla.db.total_changes
    f.guardar()
    assert f.tabla.db.total_changes == antes
    f.d["b"]["parado"] = True
    f.guardar()
    assert f.tabla.db.total_changes == antes + 1
    f.apuntar(pedida("a"))  # pedida otra vez: es la más nueva
    otra = Fichas(Almacen(str(tmp_path)))
    assert list(otra.d) == list(f.d) == ["b", "c", "a"] and otra.d["b"]["parado"]


def test_a_broken_database_is_set_aside(tmp_path):
    (tmp_path / "medios").mkdir()
    (tmp_path / "medios" / "medios.db").write_bytes(b"esto no es sqlite" * 100)
    assert Fichas(Almacen(str(tmp_path))).d == {} and (tmp_path / "medios" / "medios.db.rota").exists()


def test_a_busy_database_is_not(tmp_path, monkeypatch):
    def ocupada(self):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(Almacen, "_abrir", ocupada)
    with pytest.raises(sqlite3.OperationalError):
        Almacen(str(tmp_path))
    assert not list((tmp_path / "medios").iterdir())


def test_what_is_still_going_is_never_forgotten(tmp_path, monkeypatch):
    monkeypatch.setattr(fichas, "MAX", 3)
    f = Fichas(Almacen(str(tmp_path)))
    for h in "abcde":
        f.apuntar(pedida(h))
    assert len(f.d) == 5
    for h in "bc":
        f.d[h].pasa("incluidos")
    f.apuntar(pedida("f"))
    assert list(f.d) == ["a", "d", "e", "f"]


def test_a_record_has_only_its_fields_and_does_not_come_back():
    x = Ficha({"estado": "bajando"})
    assert x["parado"] is False and x["eps"] is None and x.por_gestionar
    for mal in ({"prado": True}, {"estado": "bajado"}):
        with pytest.raises((KeyError, ValueError)):
            x.update(mal)
    assert x.pasa("quitado", detalle="") and not x.pasa("bajados", detalle="añadidos") and x["estado"] == "quitado" and x["detalle"] == ""
    assert x.fuera and not x.por_gestionar
