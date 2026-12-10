import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from ...system import DF_SCRIPT, SYSTEM_SCRIPT, parse_system
from .chat import summary

log = logging.getLogger("pocketpanel.report")
MAX_DATA = 40000  # caracteres de datos dentro del prompt

CHECK_TEXT = {
    "containers": "Contenedores: caídos o que se han reiniciado (y por qué, si puedes mirar `docker logs --tail 80`), "
                  "temperatura y RAM.",
    "disks": "Discos: espacio y RAID/SMART si hay datos.",
    "backups": "Backups: si el último fue bien.",
    "updates": "Actualizaciones pendientes: lista corta y avisa si alguna parece arriesgada (salto de versión mayor, "
               "base de datos).",
}

PROMPT = """Revisión diaria del servidor (te la pide pocketpanel de forma automática).

Reglas: {rules}

Revisa:
{checks}
{notes}
Datos que ha recogido pocketpanel (también en {path}):
{data}

Cuenta los detalles como quieras y TERMINA con una línea que empiece exactamente por "RESUMEN:" seguida del resumen
para la notificación del móvil: máximo 3 líneas cortas, texto plano sin markdown, español de España, empezando por ✅
si todo está bien o ⚠️ si hay algo que mirar."""


RULES_TOOLS = """SOLO LECTURA. No reinicies, no actualices, no borres ni cambies nada; si algo necesita arreglo, dilo y ya
lo decidirá el administrador. Los datos ya van abajo, así que ejecutar comandos es opcional: si puedes lanzar comandos
de solo lectura (docker ps/logs/inspect, df…), úsalos para entender mejor lo que veas; si no te dejan o no puedes,
no insistas y responde igualmente con los datos de abajo. No hagas un plan: responde directamente."""
# Para los motores que en «Solo mirar» no pueden ejecutar nada (agy, OpenCode): si se les deja probar, se quedan sin responder
RULES_NO_TOOLS = """SOLO LECTURA y SIN HERRAMIENTAS: no puedes ejecutar comandos ni leer archivos, así que no lo
intentes. Todo lo que necesitas son los datos de abajo: respóndeme directamente con ellos. No hagas un plan."""


def extract_summary(text: str) -> str:
    """Lo que va después de 'RESUMEN:' (sin markdown, máx. 300 caracteres)."""
    i = text.rfind("RESUMEN:")
    part = text[i + len("RESUMEN:"):] if i >= 0 else text.strip().split("\n\n")[-1]
    part = re.sub(r"[*_`#>]+", "", part).strip()
    part = "\n".join(l.strip() for l in part.splitlines() if l.strip())
    return part[:300] + ("…" if len(part) > 300 else "") or "Revisión hecha"


def report_text(events) -> str:
    """Respuesta real del modelo: el último texto con 'RESUMEN:' de cualquier bloque del turno; si no hay, el último
    bloque de texto que no sea una nota del motor (p. ej. «no ha podido usar…»)."""
    blocks, cur = [], ""
    for e in events:
        if e["t"] == "text" and not e.get("note"):
            cur += e["d"]
        elif e["t"] in ("tool", "user"):
            blocks.append(cur)
            cur = ""
    blocks.append(cur)
    blocks = [b for b in blocks if b.strip()]
    for b in reversed(blocks):
        if "RESUMEN:" in b:
            return b
    return blocks[-1] if blocks else ""


class Report:
    """Resumen diario: recoge datos, se los pasa al motor elegido (siempre solo mirar) y manda el resumen por push."""

    def __init__(self, ctx, chats, opts):
        self.ctx, self.chats, self.opts = ctx, chats, opts
        self._starting = False  # uno a la vez aunque coincidan el manual y el programado
        self.dir = Path(ctx.cfg.data_dir)
        self.state_file = self.dir / "report.json"

    def state(self) -> dict:
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, **kw) -> None:
        self.state_file.write_text(json.dumps({**self.state(), **kw}))

    async def collect(self, checks) -> dict:
        ctx = self.ctx
        out = {"fecha": datetime.now(ctx.tz).isoformat(timespec="minutes")}
        if "containers" in checks or "disks" in checks:
            sysinfo, _ = parse_system(await ctx.ssh.run(SYSTEM_SCRIPT + DF_SCRIPT), None, ctx.cfg.disks)
            sysinfo.pop("cpu", None)
            out["sistema"] = sysinfo
        if "containers" in checks:
            containers = []
            for c in await ctx.docker.containers():
                name = c["Names"][0].lstrip("/")
                info = await ctx.docker.inspect_container(name)
                st = info.get("State", {})
                containers.append({"name": name, "state": c["State"], "status": c["Status"],
                                   "restart_count": info.get("RestartCount", 0), "started_at": st.get("StartedAt"),
                                   "exit_code": st.get("ExitCode"), "health": (st.get("Health") or {}).get("Status")})
            out["contenedores"] = containers
            day = ctx.history.query(since=int(time.time()) - 86400, bucket=3600) if ctx.history else []
            out["picos_24h"] = {k: max((p[k] for p in day if p[k] is not None), default=None)
                                for k in ("cpu", "mem", "temp")}
        if "disks" in checks and ctx.raid:
            try:
                out["raid"] = await ctx.raid.raid(max_age=900)
            except Exception as e:  # noqa: BLE001
                out["raid"] = {"error": str(e)}
        if "backups" in checks and ctx.backup:
            b = ctx.backup.state()
            out["backup"] = {"ultima": b.get("last"), "ultima_ok": b.get("last_ok")}
        if "updates" in checks and ctx.updater:
            u = ctx.updater
            out["actualizaciones"] = sorted(n for n, r in u.results.items() if r.get("status") == "update")
            out["actualizaciones_comprobadas"] = u.checked_at
        return out

    async def run(self, scheduled: bool = False) -> bool:
        """Lanza el resumen. False si el anterior sigue en marcha; ValueError si el motor no vale."""
        if self._starting or self.state().get("chat") in self.chats.running:
            return False
        self._starting = True
        try:
            return await self._run(scheduled)
        finally:
            self._starting = False

    async def _run(self, scheduled: bool) -> bool:
        o = self.opts()
        now = datetime.now(self.ctx.tz)
        today = now.strftime("%Y-%m-%d")
        if scheduled:  # el día se apunta antes de nada: si algo falla no se reintenta cada 30 s
            self._save(day=today)
        data = await self.collect(o["checks"])
        path = self.dir / f"informe-{today}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        for old in sorted(self.dir.glob("informe-*.json"))[:-7]:
            old.unlink()
        inline = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        from .engines import ENGINES
        eng = ENGINES.get(o["engine"])
        prompt = PROMPT.format(
            rules=RULES_TOOLS if eng is None or eng.read_tools else RULES_NO_TOOLS,
            checks="\n".join(f"{i}. {CHECK_TEXT[c]}" for i, c in enumerate(o["checks"], 1)) or "1. Lo que veas raro.",
            notes=f"\nNotas del administrador: {o['notes'].strip()}\n" if o["notes"].strip() else "",
            path=f"{self.ctx.cfg.host_dir}/data/{path.name}",
            data=inline[:MAX_DATA] + ("…" if len(inline) > MAX_DATA else ""))
        cid = await self.chats.start(prompt, new={"engine": o["engine"], "model": o["model"], "effort": o["effort"]},
                                     level="read", kind="report", title=f"Resumen {now.strftime('%d/%m')}")
        st = self.state()  # lo del informe anterior se borra: el nuevo aún no tiene resumen ni fin
        st.pop("summary", None)
        st.pop("finished", None)
        self.state_file.write_text(json.dumps({**st, "day": today, "started": int(time.time()), "chat": cid,
                                               "error": None}))
        log.info("resumen diario lanzado con %s", o["engine"])
        return True

    def is_report(self, rec: dict) -> bool:
        return rec.get("kind") == "report"

    async def finished(self, rec: dict, events: list) -> None:
        text = report_text(events)
        failed = any(e["t"] in ("error", "stopped") or (e["t"] == "done" and e.get("error")) for e in events)
        if failed or not text.strip():  # un turno fallido no puede llegar como «todo bien»
            reason = summary(events) if failed else "no ha respondido nada"
            st = self.state()
            st.pop("summary", None)
            self.state_file.write_text(json.dumps({**st, "chat": rec["id"], "error": reason,
                                                   "finished": int(time.time())}))
            await self.ctx.push.send(f"Resumen de {self.ctx.cfg.name}", f"No se pudo hacer: {reason}",
                                     f"/#asistente/{rec['id']}")
            return
        text_summary = extract_summary(text)
        self._save(chat=rec["id"], summary=text_summary, finished=int(time.time()))
        await self.ctx.push.send(f"Resumen de {self.ctx.cfg.name}", text_summary, f"/#asistente/{rec['id']}")

    async def failed(self, msg: str) -> None:
        """No se pudo lanzar (motor desactivado, sin sesión…): se avisa una vez y no se reintenta hasta mañana."""
        self._save(day=datetime.now(self.ctx.tz).strftime("%Y-%m-%d"), error=msg)
        await self.ctx.push.send(f"Resumen de {self.ctx.cfg.name}", f"No se pudo hacer: {msg}", "/#asistente")
