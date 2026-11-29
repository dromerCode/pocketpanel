"""Los recursos de todos los servidores juntos (solo los que están contestando)."""
FRESH_FOR = 120  # s: un dato más viejo no cuenta en el total (el servidor sale aparte como caído)


def totals(servers: list, now: float) -> dict:
    out = {"up": 0, "total": len(servers), "cpu": None, "mem": {"used": 0, "total": 0},
           "disk": {"used": 0, "total": 0}, "containers": {"up": 0, "total": 0}}
    cpu_sum = cores_sum = 0.0
    for s in servers:
        d = s.get("summary")
        # Solo los que contestan ahora: el último dato de uno caído ya no es lo que hay
        if not d or not s.get("ok") or s.get("seen") is None or now - s["seen"] >= FRESH_FOR:
            continue
        out["up"] += 1
        if d.get("cpu") is not None:
            w = d.get("cores") or 1  # CPU media ponderada por núcleos: un 8 núcleos al 50 % pesa más que un 2
            cpu_sum, cores_sum = cpu_sum + d["cpu"] * w, cores_sum + w
        if d.get("mem"):
            out["mem"]["used"] += d["mem"]["used"]
            out["mem"]["total"] += d["mem"]["total"]
        for k in d.get("disks") or []:
            if k.get("local"):  # un disco que otro servidor monta por la red ya cuenta en el suyo
                out["disk"]["used"] += k["used"]
                out["disk"]["total"] += k["size"]
        cs = d.get("containers") or []
        out["containers"]["total"] += len(cs)
        out["containers"]["up"] += sum(1 for c in cs if c.get("state") == "running")
    if cores_sum:
        out["cpu"] = round(cpu_sum / cores_sum, 1)
    return out
