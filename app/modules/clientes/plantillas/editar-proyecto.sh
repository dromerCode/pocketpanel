#!/usr/bin/env bash
# Cambia el puerto, la ruta de comprobación o los dominios de un proyecto ya dado de alta.
# Uso: editar-proyecto.sh <nombre> <puerto> <ruta> "<dominios separados por espacios>"
# (pon los valores que quieres que queden; lo que no cambie, igual que está en proyectos.conf)
#
# Hace: reescribe la línea de proyectos.conf, cambia el puerto en servicios/<nombre>.yml, crea certificados para
# zonas nuevas, regenera la configuración (VM y casa), recrea el contenedor si cambió el puerto, crea el DNS de los
# dominios nuevos, borra el de los quitados y ajusta el proxy de casa (Nginx Proxy Manager).
# Si cambia el dominio principal (el primero), las variables del .env del proyecto que apuntaban a un dominio viejo
# (p. ej. URL_PUBLICA=https://viejo.example.com) pasan al principal nuevo, y se recrea el contenedor para que las lea.
# Si el proyecto deja de responder con el cambio, se deshace todo.
set -euo pipefail
source "$(dirname "$0")/comun.sh"

n=${1:-}; puerto=${2:-}; ruta=${3:-}; doms=$(echo "${4:-}" | xargs)
[[ -n $n && -n $puerto && -n $ruta && -n $doms ]] || { echo "Uso: $0 <nombre> <puerto> <ruta> \"<dominios>\""; exit 1; }
existe_proyecto "$n" || { echo "'$n' no está en proyectos.conf"; exit 1; }
en_casa && { echo "Los clientes están en casa (relevo). Vuelve primero a la VM."; exit 1; }
[[ $puerto =~ ^[0-9]+$ ]] && (( puerto >= 1024 && puerto <= 65535 )) || { echo "Puerto no válido: $puerto"; exit 1; }
[[ $ruta =~ ^/[A-Za-z0-9/_.-]*$ ]] || { echo "Ruta no válida: $ruta"; exit 1; }
for d in $doms; do [[ $d =~ ^([a-z0-9-]+\.)+[a-z]{2,}$ ]] || { echo "Dominio no válido: $d"; exit 1; }; done

p_antes=${P_PUERTO[$n]}; r_antes=${P_RUTA[$n]}; d_antes=${P_DOM[$n]}
if [[ $puerto == "$p_antes" && $ruta == "$r_antes" && $doms == "$d_antes" ]]; then echo "No hay nada que cambiar."; exit 0; fi

en_lista() { local x; for x in $2; do [[ $x == "$1" ]] && return 0; done; return 1; }
nuevos=""; quitados=""
for d in $doms; do en_lista "$d" "$d_antes" || nuevos+=" $d"; done
for d in $d_antes; do en_lista "$d" "$doms" || quitados+=" $d"; done

if [[ $puerto != "$p_antes" ]]; then
  for m in "${PROYECTOS[@]}"; do [[ $m != "$n" && ${P_PUERTO[$m]} == "$puerto" ]] && { echo "El puerto $puerto ya lo usa $m"; exit 1; }; done
  for m in "${PRUEBAS[@]}"; do [[ ${PB_PUERTO[$m]} == "$puerto" ]] && { echo "El puerto $puerto ya lo usa la prueba de $m"; exit 1; }; done
  ss -ltn | grep -q ":$puerto " && { echo "El puerto $puerto ya está ocupado en este servidor"; exit 1; }
  vm "ss -ltn | grep -q ':$puerto '" && { echo "El puerto $puerto ya está ocupado en la VM"; exit 1; }
  grep -q "@BIND@:$p_antes:" "$SERVICIOS_SRC/$n.yml" || { echo "No encuentro el puerto $p_antes en servicios/$n.yml; cámbialo a mano"; exit 1; }
fi
for d in $nuevos; do
  for m in "${PROYECTOS[@]}"; do en_lista "$d" "${P_DOM[$m]}" && { echo "El dominio $d ya es de $m"; exit 1; }; done
  for m in "${PRUEBAS[@]}"; do en_lista "$d" "${PB_DOM[$m]} ${PB_EXTRA[$m]:-}" && { echo "El dominio $d lo usa la prueba de $m. Cámbiale el dominio a la prueba antes."; exit 1; }; done
  z=$(zona_de "$d"); zid=$(zone_id "$z" 2>/dev/null) || { echo "El dominio $z no está en tu cuenta de Cloudflare. Añádelo allí primero."; exit 1; }
  hay=$(cf "$CF_API/zones/$zid/dns_records?name=$d" | py 'print(" ".join(r["type"] for r in d["result"] if r["type"] in ("A","AAAA","CNAME")))')
  [[ -z $hay ]] || { echo "$d ya tiene un registro DNS ($hay) en Cloudflare. Bórralo allí antes si de verdad es para este proyecto."; exit 1; }
done

mant_on; trap mant_off EXIT
log "=== Editando $n: puerto $p_antes->$puerto, ruta $r_antes->$ruta, dominios [$d_antes] -> [$doms] ==="
cp "$CONF" "$STATE_DIR/proyectos.conf.antes"; cp "$SERVICIOS_SRC/$n.yml" "$STATE_DIR/$n.yml.antes"
envf="$ENV_SRC/$n.env"
[[ -f $envf ]] && cp -p "$envf" "$STATE_DIR/$n.env.antes"

# Variables del .env cuyo valor es https://<dominio viejo del proyecto>[/...] -> https://<dominio principal nuevo>[/...]
env_cambiado=$(
  [[ -f $envf && ${doms%% *} != "${d_antes%% *}" ]] || exit 0
  python3 - "$envf" "${doms%% *}" $d_antes <<'PY2'
import re, sys
f, principal, viejos = sys.argv[1], sys.argv[2], set(sys.argv[3:])
out, cambios = [], []
for l in open(f):
    m = re.match(r'^(\s*[A-Za-z_][A-Za-z0-9_]*\s*=\s*["\']?https?://)([^/"\'\s:]+)(.*)$', l, re.S)
    if m and m.group(2) in viejos and m.group(2) != principal:
        cambios.append(l.split("=")[0].strip())
        l = m.group(1) + principal + m.group(3)
    out.append(l)
if cambios:
    open(f, "w").writelines(out)
    print(" ".join(cambios))
PY2
)
[[ -n $env_cambiado ]] && log "$n: .env actualizado al dominio ${doms%% *}: $env_cambiado"

escribir() {  # puerto ruta dominios
  python3 - "$CONF" "$n" "$1" "$2" "$3" <<'PY'
import sys
conf, n, puerto, ruta, doms = sys.argv[1:]
out = []
for l in open(conf):
    c = [x.strip() for x in l.split("|")]
    if len(c) == 7 and c[0] == n:
        l = "%-11s | %-24s | %-6s | %-6s | %-5s | %-6s | %s\n" % (c[0], c[1], c[2], puerto, c[4], ruta, doms)
    out.append(l)
open(conf, "w").writelines(out)
PY
}
deshacer() {
  log "$n: deshaciendo el cambio"
  cp "$STATE_DIR/proyectos.conf.antes" "$CONF"; cp "$STATE_DIR/$n.yml.antes" "$SERVICIOS_SRC/$n.yml"
  [[ -f $STATE_DIR/$n.env.antes ]] && cp -p "$STATE_DIR/$n.env.antes" "$envf"
  source "$(dirname "$0")/comun.sh"
  sincronizar_config || true
  dc_vm "up -d --no-build --force-recreate $n" >/dev/null 2>&1 || true
}

escribir "$puerto" "$ruta" "$doms"
[[ $puerto != "$p_antes" ]] && sed -i "s/@BIND@:$p_antes:/@BIND@:$puerto:/" "$SERVICIOS_SRC/$n.yml"
source "$(dirname "$0")/comun.sh"

for z in $(for d in $nuevos; do zona_de "$d"; done | sort -u); do
  vm "test -s $VM_DIR/proxy/certs/$z.pem" || { cert_origen "$z" vm && log "Certificado creado en la VM para $z"; } || { deshacer; exit 1; }
  [[ -s $ORIGIN_CERTS/$z.pem ]] || { cert_origen "$z" casa && log "Certificado creado en casa para $z"; } || { deshacer; exit 1; }
done

sincronizar_config || { deshacer; avisar "❌ $n: el cambio da una configuración no válida; se ha deshecho"; exit 1; }
if [[ $puerto != "$p_antes" || -n $env_cambiado ]]; then
  dc_vm "up -d --no-build --force-recreate $n" >/dev/null 2>&1 || true
  dc_casa up --no-start --force-recreate "$n" >/dev/null 2>&1 || true
fi
if ! code=$(check_en vm "$n"); then
  deshacer
  avisar "❌ $n: con el cambio no responde (HTTP $code); se ha deshecho"
  exit 1
fi

for d in $nuevos; do dns_set_a "$d" "$(zona_de "$d")" "$VM_IP"; done
for d in $quitados; do
  zid=$(zone_id "$(zona_de "$d")")
  for id in $(cf "$CF_API/zones/$zid/dns_records?type=A&name=$d" | py 'print(" ".join(r["id"] for r in d["result"]))'); do
    cf -X DELETE "$CF_API/zones/$zid/dns_records/$id" >/dev/null && log "DNS $d borrado"
  done
done

if [[ $puerto != "$p_antes" || -n $nuevos || -n $quitados ]]; then
  if [[ -s $NPM_CRED ]]; then
    python3 "$CL_DIR/npm-proxy.py" "$n" "$puerto" "$CASA_LAN_IP" "$ORIGIN_CERTS" --antes "$d_antes" $doms \
      || echo "AVISO: no se pudo ajustar Nginx Proxy Manager; revísalo a mano (solo afecta a los relevos a casa)."
  else
    echo "AVISO: no hay ~/.config/npm-cred: ajusta a mano el proxy de $n en Nginx Proxy Manager"
    echo "       ($doms -> http://$CASA_LAN_IP:$puerto). Solo afecta a los relevos a casa."
  fi
fi
rm -f "$STATE_DIR/proyectos.conf.antes" "$STATE_DIR/$n.yml.antes" "$STATE_DIR/$n.env.antes"
avisar "✏️ $n editado: puerto $puerto, ruta $ruta, dominios $doms${env_cambiado:+ (.env: $env_cambiado -> ${doms%% *})}"
