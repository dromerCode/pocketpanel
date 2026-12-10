"""Asistente IA: chat con la IA del servidor (Claude Code, agy, OpenCode…), diagnóstico y resumen diario.

Sus ajustes de motores y del resumen son diccionarios (`options`), validados aquí mismo por `normalize`: este
fichero se importa siempre, así que no importa nada más del módulo."""
import copy
import re

from ...module import Module, field

ENGINE_IDS = ("claude", "agy", "opencode", "codex")
READY = ("claude", "agy", "opencode")  # Codex llega en la fase 3
LEVELS = ("read", "edit", "all")
CHECKS = ("containers", "disks", "backups", "updates")
ENGINE_DEFAULT = {"enabled": False, "bin": "", "home": "", "cwd": "", "level": "read", "model": "", "effort": ""}
REPORT_DEFAULT = {"at": "09:00", "engine": "claude", "model": "", "effort": "", "checks": list(CHECKS), "notes": ""}
NAME_RE = re.compile(r"^(?!-)[A-Za-z0-9._:/#@+-]*$")  # modelo y esfuerzo: van como argumento del CLI
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
# permission_mode del módulo claude viejo → nivel
PERM_LEVEL = {"": "read", "default": "read", "plan": "read", "acceptEdits": "edit",
              "auto": "all", "dontAsk": "all", "bypassPermissions": "all"}


def default_engines() -> dict:
    e = {k: copy.deepcopy(ENGINE_DEFAULT) for k in ENGINE_IDS}
    e["claude"].update(enabled=True, model="sonnet")
    return e


OPTIONS = {"default_engine": "claude", "engines": default_engines(), "report": copy.deepcopy(REPORT_DEFAULT)}


def _engine(eid: str, given) -> dict:
    if not isinstance(given, dict):
        raise ValueError(f"engines.{eid}: tiene que ser un diccionario")
    for k in given:
        if k not in ENGINE_DEFAULT:
            raise ValueError(f"engines.{eid}.{k}: opción desconocida")
    e = {**default_engines()[eid], **given}
    for k, v in e.items():
        if type(v) is not type(ENGINE_DEFAULT[k]):
            raise ValueError(f"engines.{eid}.{k}: tipo no válido")
        if isinstance(v, str) and ("\n" in v or "\0" in v):
            raise ValueError(f"engines.{eid}.{k}: no puede tener saltos de línea")
    if e["level"] not in LEVELS:
        raise ValueError(f"engines.{eid}.level: tiene que ser uno de {', '.join(LEVELS)}")
    for k in ("model", "effort"):
        if not NAME_RE.match(e[k]):
            raise ValueError(f"engines.{eid}.{k}: no válido")
    if e["enabled"] and eid not in READY:
        raise ValueError(f"engines.{eid}: aún no está disponible")
    return e


def _report(given) -> dict:
    if not isinstance(given, dict):
        raise ValueError("report: tiene que ser un diccionario")
    for k in given:
        if k not in REPORT_DEFAULT:
            raise ValueError(f"report.{k}: opción desconocida")
    r = {**copy.deepcopy(REPORT_DEFAULT), **given}
    if r["at"] is not None and (not isinstance(r["at"], str) or not TIME_RE.match(r["at"])):
        raise ValueError("report.at: hora no válida (formato HH:MM, o null para no hacerlo)")
    if r["engine"] not in ENGINE_IDS:
        raise ValueError("report.engine: motor desconocido")
    for k in ("model", "effort"):
        if not isinstance(r[k], str) or not NAME_RE.match(r[k]):
            raise ValueError(f"report.{k}: no válido")
    if not isinstance(r["checks"], list):
        raise ValueError("report.checks: tiene que ser una lista")
    for c in r["checks"]:
        if c not in CHECKS:
            raise ValueError(f"report.checks: {c} no se puede revisar (vale: {', '.join(CHECKS)})")
    if not isinstance(r["notes"], str):
        raise ValueError("report.notes: tipo no válido")
    return r


def normalize(m: dict) -> dict:
    """Comprueba y completa modules.asistente (lo llama config.py con los valores ya mezclados con los de defecto)."""
    m = dict(m)
    engines = m.get("engines")
    if not isinstance(engines, dict):
        raise ValueError("engines: tiene que ser un diccionario")
    for eid in engines:
        if eid not in ENGINE_IDS:
            raise ValueError(f"engines.{eid}: motor desconocido")
    m["engines"] = {eid: _engine(eid, engines.get(eid) or {}) for eid in ENGINE_IDS}
    if m.get("default_engine") not in ENGINE_IDS:
        raise ValueError("default_engine: motor desconocido")
    m["report"] = _report(m.get("report"))
    return m


def from_claude(old: dict) -> dict:
    """modules.claude (módulo viejo) → modules.asistente con el motor claude activo y sus valores."""
    eng = default_engines()
    eng["claude"].update(enabled=True, home=str(old.get("home") or ""), cwd=str(old.get("cwd") or ""),
                         bin=str(old.get("bin") or ""),
                         level=PERM_LEVEL.get(str(old.get("permission_mode") or ""), "read"))
    report = copy.deepcopy(REPORT_DEFAULT)
    if "report_at" in old:
        report["at"] = old["report_at"]
    report["notes"] = str(old.get("report_notes") or "")
    new = {"enabled": bool(old.get("enabled", False)), "default_engine": "claude", "engines": eng, "report": report}
    if old.get("diagnosis"):
        new["diagnosis"] = str(old["diagnosis"])
    return new


MODULE = Module(
    icon="✦", title="Asistente IA",
    desc="Chat con la IA de tu servidor (Claude Code, Google Antigravity, OpenCode con IA local…): varias conversaciones a la vez, "
         "botón de diagnóstico y resumen diario por push.",
    order=40,
    options=OPTIONS, validate=normalize,
    fields=[field("diagnosis", "Prompt del diagnóstico", help="Vacío = uno genérico")],
)
