from app.modules.servidores.totals import totals


def srv(cpu, cores, mem, disks, cs, seen=1000.0, ok=True):
    return {"ok": ok, "seen": seen, "summary": {"cpu": cpu, "cores": cores, "mem": {"used": mem[0], "total": mem[1]},
            "disks": [{"used": u, "size": s, "local": loc} for u, s, loc in disks],
            "containers": [{"state": st} for st in cs]}}


def test_weighted_cpu_local_disks_and_containers():
    t = totals([srv(10.0, 12, (4, 16), [(100, 1000, True), (50, 500, False)], ["running", "running"]),
                srv(50.0, 4, (2, 8), [(10, 100, True)], ["running", "exited"])], now=1030.0)
    assert t["up"] == 2 and t["total"] == 2
    assert t["cpu"] == 20.0                      # (10·12 + 50·4) / 16
    assert t["mem"] == {"used": 6, "total": 24}
    assert t["disk"] == {"used": 110, "total": 1100}   # el disco de red no cuenta
    assert t["containers"] == {"up": 3, "total": 4}


def test_stale_or_down_servers_are_left_out():
    t = totals([srv(10.0, 2, (1, 2), [], []), srv(90.0, 2, (1, 2), [], [], seen=800.0),
                {"ok": False, "seen": None, "summary": None}], now=1000.0)
    assert t["up"] == 1 and t["total"] == 3 and t["cpu"] == 10.0


def test_missing_cores_and_cpu():
    t = totals([srv(None, None, (1, 2), [], []), srv(30.0, None, (1, 2), [], [])], now=1000.0)
    assert t["cpu"] == 30.0
    assert totals([], now=0)["cpu"] is None


def test_server_that_just_stopped_answering_is_left_out_even_with_recent_data():
    t = totals([srv(10.0, 2, (1, 2), [], ["running"]), srv(90.0, 2, (5, 8), [], ["running"], seen=990.0, ok=False)],
               now=1000.0)
    assert t["up"] == 1 and t["total"] == 2
    assert t["cpu"] == 10.0 and t["mem"] == {"used": 1, "total": 2} and t["containers"] == {"up": 1, "total": 1}
