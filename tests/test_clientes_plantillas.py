"""Plantillas de los scripts de clientes (app/modules/clientes/plantillas).

Que sean bash/python válidos, que no lleven datos de nadie (todo lo propio va en clientes.conf, fuera del repo), que
sigan de acuerdo con lo que el módulo les pide y lee, y que funcionen de verdad en un HOME de mentira: sin red, con
ssh, curl, docker y crontab falsos."""
import os
import py_compile
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.modules.clientes import clientes as mod
from app.modules.clientes.clientes import parse_crons, parse_estado, parse_job

ROOT = Path(__file__).parent.parent
TPL = ROOT / "app/modules/clientes/plantillas"
SCRIPTS = sorted(TPL.glob("*.sh"))
FILES = sorted(p for p in TPL.rglob("*") if p.is_file() and "__pycache__" not in p.parts)


def test_there_are_templates():
    names = {p.name for p in SCRIPTS}
    assert {"comun.sh", "panel.sh", "copia-vm.sh", "actualizar.sh", "vigilar-vm.sh", "a-casa.sh", "a-la-vm.sh",
            "cf-ddns.sh", "nuevo-proyecto.sh", "editar-proyecto.sh", "quitar-proyecto.sh", "restaurar.sh",
            "pruebas.sh"} <= names
    assert (TPL / "README.md").is_file() and (TPL / "clientes.conf.example").is_file()


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_are_valid_bash(script):
    subprocess.run(["bash", "-n", str(script)], check=True)
    assert os.access(script, os.X_OK), f"{script.name} no es ejecutable"


@pytest.mark.parametrize("script", sorted(TPL.glob("*.py")), ids=lambda p: p.name)
def test_python_helpers_compile(script, tmp_path):
    py_compile.compile(str(script), cfile=str(tmp_path / "x.pyc"), doraise=True)


# ------------------------------------------------------------------ nada personal
OK_IPS = {"127.0.0.1", "0.0.0.0", "1.1.1.1", "203.0.113.10", "10.0.0.2"}   # localhost, 1.1.1.1/cdn-cgi/trace, ejemplos
OK_HOSTS = re.compile(r"^((.+\.)?example\.(com|org)|api\.cloudflare\.com|www\.cloudflare\.com|ntfy\.sh|github\.com|"
                      r"api\.ipify\.org)$")
HOST = re.compile(r"\b((?:[a-z0-9-]+\.)+(?:com|org|net|es|io|dev|app|eu|cat|info|me|co|sh))\b", re.I)
IP = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.]|/\d)")   # sin los rangos CIDR (/20) de Cloudflare
SECRETISH = re.compile(r"(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])\b[A-Za-z0-9_-]{24,}\b")  # token o clave


def test_no_personal_data_in_templates():
    hits = []
    for f in FILES:
        rel = f.relative_to(TPL)
        for i, line in enumerate(f.read_text(errors="ignore").splitlines(), 1):
            for ip in IP.findall(line):
                if ip not in OK_IPS:
                    hits.append(f"{rel}:{i}: IP {ip}")
            for host in HOST.findall(line):
                # comun.sh, panel.sh…: son archivos, no dominios
                if not OK_HOSTS.match(host.lower()) and not re.fullmatch(r"[a-z0-9-]+\.sh", host.lower()):
                    hits.append(f"{rel}:{i}: dominio {host}")
            if re.search(r"/home/|/mnt/|/Users/|/media/", line):
                hits.append(f"{rel}:{i}: ruta de una máquina concreta")
            if SECRETISH.search(line):
                hits.append(f"{rel}:{i}: parece un secreto: {SECRETISH.search(line).group()[:12]}…")
    assert not hits, "\n".join(hits)


def test_real_config_never_lives_in_the_repo():
    for name in ("clientes.conf", "proyectos.conf", "pruebas.conf"):
        assert not (TPL / name).exists(), f"{name} es configuración real: va fuera del repo (solo .example)"
        assert (TPL / f"{name}.example").is_file()
    assert [p.name for p in (TPL / "servicios").glob("*.yml")] == []
    # y si alguien la crea aquí para probar, git no la ve
    ignored = subprocess.run(["git", "check-ignore", "-q", str(TPL / "clientes.conf")], cwd=ROOT).returncode
    assert ignored == 0


def test_example_projects_are_commented_out():
    """Copiar proyectos.conf.example tal cual no debe dar de alta nada."""
    for name in ("proyectos.conf.example", "pruebas.conf.example"):
        lines = [x for x in (TPL / name).read_text().splitlines() if x.strip()]
        assert lines and all(x.startswith("#") for x in lines)


# ------------------------------------------------------------------ contrato con el módulo
def _cases(script: str, func: str) -> set[str]:
    """Las etiquetas del «case» de una función de bash: «a) …» o «a|b) …»."""
    body = re.search(rf"^{func}\(\) \{{\n(.*?)^\}}", script, re.S | re.M).group(1)
    return {x for lab in re.findall(r"(?:^|;;)\s*([a-z|*-]+)\)", body, re.M) for x in lab.split("|")} - {"*"}


PANEL = (TPL / "panel.sh").read_text()


def test_every_action_the_app_sends_exists_in_panel_sh():
    js = (ROOT / "app/modules/clientes/web/clientes.js").read_text()
    sent = set(re.findall(r'action: "([a-z-]+)"', js))
    accepted = set(re.findall(r'"([a-z]+(?:-[a-z]+)*)"', re.search(
        r"def build_action.*?\n(?=\nclass )", Path(mod.__file__).read_text(), re.S).group())) | set(mod.CONFIRM)
    assert sent and sent <= accepted
    titles = _cases(PANEL, "titulo")
    assert sent <= titles, sent - titles
    # ejecutar() hace las suyas y pasa las prueba-* a pruebas.sh, que tiene que conocerlas
    assert "prueba-*)" in PANEL
    pruebas = (TPL / "pruebas.sh").read_text()
    known = {x for lab in re.findall(r"^  ([a-z|-]+)\) ", pruebas[pruebas.rindex("cmd=${1:-}"):], re.M)
             for x in lab.split("|")}
    run = _cases(PANEL, "ejecutar") | {f"prueba-{x}" for x in known}
    assert sent <= run, sent - run


def test_every_command_the_module_runs_exists_in_panel_sh():
    src = Path(mod.__file__).read_text()
    used = set(re.findall(r'self\.sh\("([a-z-]+)"', src)) | set(re.findall(r'"(cron-[a-z]+)"', src))
    tail = PANEL[PANEL.rindex("cmd=${1:-}"):]
    known = {x for lab in re.findall(r"([a-z|-]+)\)", tail) for x in lab.split("|")}
    assert used and used <= known, used - known


def test_the_crons_the_panel_knows_are_the_templates():
    tab = (TPL / "ejemplos/crontab").read_text()
    for cid, (needle, *_rest) in mod.CRONS.items():
        assert (TPL / needle).is_file(), needle
        assert needle in tab and needle.replace(".", r"\.") in PANEL, cid


# ------------------------------------------------------------------ de verdad, sin red
FAKES = {
    "ssh": "exit 255",                              # la VM no contesta
    "curl": "exit 7",                               # ni Cloudflare ni nada
    "docker": "exit 1",
    "restic": "exit 1",
    "crontab": 'if [ "$1" = -l ]; then cat "$HOME/crontab"; elif [ "$1" = - ]; then cat > "$HOME/crontab"; fi',
}


@pytest.fixture
def box(tmp_path):
    """Un HOME con las plantillas instaladas como dice el README, la config de ejemplo y un proyecto."""
    home, bin_, fake = tmp_path / "home", tmp_path / "home/bin/clientes", tmp_path / "fake"
    shutil.copytree(TPL, bin_)
    fake.mkdir()
    for name, body in FAKES.items():
        (fake / name).write_text(f"#!/bin/bash\n{body}\n")
        (fake / name).chmod(0o755)
    conf = (TPL / "clientes.conf.example").read_text()
    conf = conf.replace('BACKUP_DIR="/srv/copias/clientes-vm"', f'BACKUP_DIR="{tmp_path}/copias/vm"')
    conf = conf.replace('RESTIC_REPO="/srv/copias/restic-clientes"', f'RESTIC_REPO="{tmp_path}/copias/restic"')
    (bin_ / "clientes.conf").write_text(conf)
    (bin_ / "proyectos.conf").write_text(
        (TPL / "proyectos.conf.example").read_text()
        + "tienda      | usuario/tienda           | docker | 8081   | si    | /login | tienda.example.com www.tienda.example.com\n"
        + "folleto     | usuario/folleto          | web    | 8082   | no    | /      | folleto.example.org\n")
    shutil.copy(TPL / "ejemplos/servicio-docker.yml", bin_ / "servicios/tienda.yml")
    (bin_ / "servicios/folleto.yml").write_text("  folleto:\n    image: nginx:1.29-alpine\n    container_name: folleto\n"
                                                '    ports: ["@BIND@:8082:80"]\n')
    (home / ".config").mkdir(parents=True)
    (home / ".config/cf-token").write_text("token-de-prueba\n")
    shutil.copy(TPL / "ejemplos/crontab", home / "crontab")
    env = {"HOME": str(home), "PATH": f"{fake}:{os.environ['PATH']}", "LANG": "C.UTF-8"}
    return bin_, env


def sh(box, code, check=True):
    bin_, env = box
    r = subprocess.run(["bash", "-c", code], cwd=bin_, env=env, capture_output=True, text=True, timeout=60)
    if check:
        assert r.returncode == 0, r.stderr + r.stdout
    return r


def test_comun_reads_the_config_and_the_projects(box):
    out = sh(box, 'source ./comun.sh; echo "$VM_SSH|$VM_DIR|$CASA_LAN_IP|${PROYECTOS[*]}|$(con_datos)|'
                  '$(zona_de tienda.example.com)|$(url_check tienda)|$(dueno_dominio folleto.example.org)|'
                  '$(dueno_puerto 8081)|$NPM_API"').stdout.strip()
    assert out == ("ubuntu@203.0.113.10|/srv/apps|10.0.0.2|tienda folleto|tienda|example.com|"
                   "tienda.example.com/login|producción folleto|producción tienda|http://127.0.0.1:81/api")


def test_generated_compose_and_nginx(box):
    vm = sh(box, "source ./comun.sh; generar_compose vm").stdout
    casa = sh(box, "source ./comun.sh; generar_compose casa").stdout
    assert "container_name: proxy" in vm and '"127.0.0.1:8081:8080"' in vm and '"127.0.0.1:8082:80"' in vm
    assert "proxy:" not in casa and '"0.0.0.0:8081:8080"' in casa
    nginx = sh(box, "source ./comun.sh; generar_nginx_vm").stdout
    assert "server_name tienda.example.com www.tienda.example.com;" in nginx
    assert "ssl_certificate     /etc/nginx/certs/example.org.pem;" in nginx
    assert "proxy_pass http://127.0.0.1:8081;" in nginx


@pytest.mark.parametrize("broken, error", [
    ("rm clientes.conf", "Falta "),
    ("sed -i 's/^VM_IP=.*/VM_IP=\"\"/' clientes.conf", "clientes.conf: falta VM_IP"),
    ("rm $HOME/.config/cf-token", "Falta el token de Cloudflare"),
])
def test_comun_stops_with_a_clear_message(box, broken, error):
    r = sh(box, f"{broken}; ./panel.sh crons", check=False)
    assert r.returncode != 0 and error in r.stderr


def test_panel_sh_crons_pause_resume_and_time(box):
    def crons():
        return {c["id"]: c for c in parse_crons(sh(box, "./panel.sh crons").stdout)["crons"]}
    c = crons()
    assert all(x["present"] and not x["paused"] for x in c.values())
    assert c["noche"]["time"] == "02:00"
    assert sh(box, "./panel.sh cron-pausar vigilancia").stdout.splitlines()[0] == "hecho"
    assert crons()["vigilancia"]["paused"] and not crons()["ddns"]["paused"]
    assert sh(box, "./panel.sh cron-reanudar vigilancia").stdout.splitlines()[0] == "hecho"
    sh(box, "./panel.sh cron-hora 03:30")
    c = crons()
    assert not c["vigilancia"]["paused"] and c["noche"]["time"] == "03:30"
    assert "Hora no válida" in sh(box, "./panel.sh cron-hora 25:00", check=False).stdout


def test_panel_sh_estado_without_network(box):
    """Sin VM ni Cloudflare el panel tiene que seguir entendiendo lo que imprime el script."""
    e = parse_estado(sh(box, "./panel.sh estado").stdout)
    assert [p["name"] for p in e["projects"]] == ["tienda", "folleto"]
    assert e["mode"] == "desconocido" and not e["vm"]["ok"] and e["level"] == "bad"
    assert e["projects"][0]["domains"] == ["tienda.example.com", "www.tienda.example.com"]


def test_panel_sh_jobs(box):
    assert parse_job(sh(box, "./panel.sh trabajo").stdout) is None
    assert sh(box, "./panel.sh lanzar inventada", check=False).stdout.startswith("error|")
    assert sh(box, "./panel.sh lanzar reiniciar noexiste").stdout.strip() == "started|Reiniciar noexiste"
    r = sh(box, "for i in $(seq 50); do ./panel.sh trabajo | grep -q '^@done' && break; sleep 0.2; done; "
                "./panel.sh trabajo").stdout
    job = parse_job(r)
    assert job["status"] == "failed" and job["name"] == "Reiniciar noexiste"
    assert "No existe 'noexiste'" in "\n".join(job["lines"])


FINGIDO = """
vm() { cat >/dev/null; echo "vm" >> "$HOME/hecho"; }
dc_vm() { echo "vm $*" >> "$HOME/hecho"; }
dc_casa() { echo "casa $*" >> "$HOME/hecho"; }
sincronizar_config() { :; }; subir_codigo() { :; }
check_en() { [[ $2 == "${ROTO:-}" ]] && { echo 502; return 1; }; echo 200; }
flag_off() { [[ -n ${SIN_CF:-} ]] || touch "$HOME/sin-marca"; }
flag_get() { [[ -z ${SIN_CF:-} ]] || return 1; [[ -f $HOME/sin-marca ]] || echo on; }
dns_set_a() { [[ $1 == "${DNS_ROTO:-}" ]] && return 1; echo "dns $1 $3" >> "$HOME/hecho"; }
"""


@pytest.mark.parametrize("falla", ["ROTO=folleto", "SIN_CF=1"])
def test_back_to_the_vm_is_all_or_nothing(box, falla):
    """Si falla uno, los que ya se habían parado vuelven a arrancar en casa y no se toca el DNS."""
    bin_, _ = box
    with open(bin_ / "comun.sh", "a") as f:
        f.write(FINGIDO)
    r = sh(box, f'source ./comun.sh; mkdir -p "$CASA_DIR/data/tienda"; touch "$EN_CASA_FILE"; {falla} ./a-la-vm.sh; echo "rc $?"; ls "$EN_CASA_FILE"; cat $HOME/hecho')
    assert "rc 1" in r.stdout and "siguen en casa" in r.stdout and "en-casa" in r.stdout
    hecho = r.stdout.splitlines()
    assert hecho.index("casa stop -t 20 tienda") < hecho.index("casa start tienda")
    assert not any(x.startswith("dns ") for x in hecho) and "casa stop" not in hecho


def test_back_to_the_vm(box):
    bin_, _ = box
    with open(bin_ / "comun.sh", "a") as f:
        f.write(FINGIDO)
    r = sh(box, 'source ./comun.sh; mkdir -p "$CASA_DIR/data/tienda"; touch "$EN_CASA_FILE"; ./a-la-vm.sh; echo "rc $?"; [[ -f $EN_CASA_FILE ]] || echo fuera; cat $HOME/hecho')
    assert "rc 0" in r.stdout and "fuera" in r.stdout and "dns tienda.example.com 203.0.113.10" in r.stdout and "casa start" not in r.stdout
    r = sh(box, 'DNS_ROTO=folleto.example.org ./a-la-vm.sh; echo "rc $?"')
    assert "rc 1" in r.stdout and "no se pudo cambiar el DNS de folleto.example.org" in r.stdout
