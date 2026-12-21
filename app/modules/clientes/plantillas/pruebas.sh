#!/usr/bin/env bash
# Proyectos en desarrollo: una rama de un proyecto (de producción o nuevo) servida desde casa en su subdominio.
# Lo normal es usarlo desde el panel (Clientes › En desarrollo); esto es lo que hay debajo.
#
# Uso: pruebas.sh estado | ramas <usuario/repo> | logs <nombre> [líneas] | npm-cred (correo y clave por stdin)
#      pruebas.sh crear <nombre> <repo> <tipo> <puerto> <rama> <dominio> <datos si|no> <ruta> <vacios|copia>
#      pruebas.sh encender|apagar|quitar <nombre>
#      pruebas.sh actualizar <nombre> [rama]
#      pruebas.sh datos <nombre> vacios|copia
#      pruebas.sh editar <nombre> <dominio> <ruta>
#      pruebas.sh dominios <nombre> [dominio...]   (dominios EXTRA de la prueba, ademas del principal; sin dominios los quita)
#
# Cada prueba: código en $PRUEBAS_DIR/proyectos/<n> (clon de la rama), datos propios en $PRUEBAS_DIR/data/<n>,
# variables en $ENV_P_SRC/<n>.env, contenedor «<n>-prueba» del compose «pruebas», DNS (nube
# naranja) con la IP de casa y proxy en Nginx Proxy Manager. Si es de un proyecto de producción, usa su
# servicios/<n>.yml (mismo Dockerfile, límites y carpetas) con otro puerto y otro contenedor.
# Datos: vacíos, o una copia de la última copia de producción sin suscripciones push ni claves de avisos.
set -uo pipefail
source "$(dirname "$0")/comun.sh"
UA='Mozilla/5.0 comprobacion'
mkdir -p "$PRUEBAS_DIR"/{proyectos,data,env,servicios} "$ENV_P_SRC"; chmod 700 "$ENV_P_SRC"

dc_p() { ( cd "$PRUEBAS_DIR" && docker compose "$@" ); }
recargar() { source "$CL_DIR/comun.sh"; }
falla() { echo "$*"; exit 1; }

# ------------------------------------------------------------------ configuración
yml_prueba() {  # nombre
  local n=$1 p=${PB_PUERTO[$1]} yml="$SERVICIOS_SRC/$1.yml" dir="$PRUEBAS_DIR/proyectos/$1" interno conf
  if [[ -f $yml ]]; then   # proyecto de producción: su mismo servicio con otro puerto, contenedor e imagen
    sed -E -e "s/@BIND@:[0-9]+:/0.0.0.0:$p:/" \
           -e "s/^(\s*container_name:\s*)(\S+)/\1\2-prueba/" \
           -e "s/^(\s*image:\s*)clientes-/\1pruebas-/" "$yml"
  elif [[ ${PB_TIPO[$n]} == docker ]]; then
    interno=$(grep -iEo '^EXPOSE[[:space:]]+[0-9]+' "$dir/Dockerfile" 2>/dev/null | awk '{print $2}' | head -1)
    cat <<EOF
  $n:
    build: ./proyectos/$n
    image: pruebas-$n:local
    container_name: $n-prueba
    restart: unless-stopped
    ports: ["0.0.0.0:$p:${interno:-8080}"]
    env_file: ./env/$n.env
    security_opt: [no-new-privileges:true]
    mem_limit: 256m
    cpus: 0.5
    logging: {driver: json-file, options: {max-size: 10m, max-file: "3"}}
EOF
    [[ ${PB_DATOS[$n]} == si ]] && printf '    volumes:\n      - ./data/%s:/data\n' "$n"
  else
    conf=_web.nginx.conf; [[ -f $SERVICIOS_SRC/$n.nginx.conf ]] && conf=$n.nginx.conf
    cat <<EOF
  $n:
    image: nginx:1.29-alpine
    container_name: $n-prueba
    restart: unless-stopped
    ports: ["0.0.0.0:$p:80"]
    mem_limit: 64m
    logging: {driver: json-file, options: {max-size: 10m, max-file: "3"}}
    volumes:
      - ./proyectos/$n:/usr/share/nginx/html:ro
      - ./servicios/$conf:/etc/nginx/conf.d/default.conf:ro
EOF
  fi
}

sincronizar_pruebas() {
  local n tmp; tmp=$(mktemp)
  { echo "# GENERADO por los scripts de clientes (pruebas.sh) a partir de pruebas.conf. No editar aquí."
    echo "name: pruebas"
    if (( ${#PRUEBAS[@]} )); then echo "services:"; for n in "${PRUEBAS[@]}"; do yml_prueba "$n"; done
    else echo "services: {}"; fi
  } > "$tmp"
  rsync -a --delete "$SERVICIOS_SRC/" "$PRUEBAS_DIR/servicios/"
  rsync -a --delete --chmod=D700,F600 "$ENV_P_SRC/" "$PRUEBAS_DIR/env/"
  mv "$tmp" "$PRUEBAS_DIR/docker-compose.yml"
  dc_p config -q
}

carpetas_datos() {  # nombre: las carpetas ./data/... que monta su servicio
  yml_prueba "$1" | sed -nE 's#^\s*-\s*\./data/([^:]+):.*#\1#p'
}

# La prueba responde a través del proxy de casa (como la ve un visitante, sin pasar por Cloudflare); hasta ~60 s
check_prueba() {  # nombre
  local d=${PB_DOM[$1]} c=000 i
  for i in $(seq 12); do
    c=$(curl -sk -o /dev/null -A "$UA" --max-time 8 -w '%{http_code}' --resolve "$d:443:127.0.0.1" "https://$d${PB_RUTA[$1]}") || true
    [[ $c =~ ^(200|30[12])$ ]] && break; sleep 5
  done
  echo "$c"; [[ $c =~ ^(200|30[12])$ ]]
}

conf_quitar() { sed -i "/^$1[[:space:]]*|/d" "$PRUEBAS_CONF"; }
conf_poner() {  # nombre repo tipo puerto rama dominio datos ruta [extras] (sustituye la línea si existe)
  [[ -f $PRUEBAS_CONF ]] || cat > "$PRUEBAS_CONF" <<'EOF'
# Proyectos en desarrollo (servidos desde casa). Lo mantiene pruebas.sh (panel › Clientes › En desarrollo).
# nombre    | repo                     | tipo   | puerto | rama            | dominio                     | datos | ruta | extras (opcional)
EOF
  conf_quitar "$1"
  printf '%-11s | %-24s | %-6s | %-6s | %-15s | %-27s | %-5s | %s' "${@:1:8}" >> "$PRUEBAS_CONF"
  [[ -n ${9:-} ]] && printf ' | %s' "$9" >> "$PRUEBAS_CONF"
  echo >> "$PRUEBAS_CONF"
}

dns_borrar() {  # dominio
  local zid id; zid=$(zone_id "$(zona_de "$1")") || return 0
  for id in $(cf "$CF_API/zones/$zid/dns_records?type=A&name=$1" | py 'print(" ".join(r["id"] for r in d["result"]))'); do
    cf -X DELETE "$CF_API/zones/$zid/dns_records/$id" >/dev/null && log "DNS $1 borrado"
  done
}

npm() {  # nombre puerto [--antes "dom"] [dominio]
  python3 "$CL_DIR/npm-proxy.py" "$1" "$2" "$CASA_LAN_IP" "$ORIGIN_CERTS" "${@:3}"
}

# Variables del .env que apuntan a uno de estos dominios -> https://<nuevo>
env_dominio() {  # archivo nuevo viejos...
  [[ -f $1 ]] || return 0
  python3 - "$@" <<'PY'
import re, sys
f, nuevo, viejos = sys.argv[1], sys.argv[2], set(sys.argv[3:])
out, cambios = [], []
for l in open(f):
    m = re.match(r'^(\s*[A-Za-z_][A-Za-z0-9_]*\s*=\s*["\']?)https?://([^/"\'\s:]+)(.*)$', l, re.S)
    if m and m.group(2) in viejos and m.group(2) != nuevo:
        cambios.append(l.split("=")[0].strip())
        l = m.group(1) + "https://" + nuevo + m.group(3)
    out.append(l)
open(f, "w").writelines(out)
if cambios:
    print("  .env: " + ", ".join(cambios) + " -> https://" + nuevo)
PY
}

preparar_datos() {  # nombre vacios|copia
  local n=$1 c d="$PRUEBAS_DIR/data"
  for c in $(carpetas_datos "$n"); do
    [[ -e $d/$c ]] && { rm -rf "${d:?}/.$c.anterior"; mv "$d/$c" "$d/.$c.anterior"; }
    mkdir -p "$d/$c"
  done
  if [[ $2 == copia ]]; then
    [[ -d $BACKUP_DIR/data/$n ]] || { echo "No hay copia de producción de $n"; return 1; }
    echo "== Copiando los datos de producción (copia del $(cat "$BACKUP_DIR/FECHA" 2>/dev/null || echo '?'))"
    rsync -a "$BACKUP_DIR/data/$n/" "$d/$n/"
    echo "== Quitando suscripciones push y claves de avisos"
    python3 "$CL_DIR/limpiar-datos.py" "$d/$n" || return 1
    echo "copia de producción del $(cat "$BACKUP_DIR/FECHA" 2>/dev/null || echo '?')" > "$d/.$n.origen"
  else
    echo "vacíos desde el $(date '+%F %H:%M')" > "$d/.$n.origen"
  fi
}

validar_dominio() {  # dominio [nombre de la prueba que ya lo tiene]
  local d=$1 du z zid hay
  [[ $d =~ ^([a-z0-9-]+\.)+[a-z]{2,}$ ]] || falla "Dominio no válido: $d"
  if du=$(dueno_dominio "$d") && [[ $du != "prueba ${2:-}" ]]; then
    case $du in
      producción*) falla "$d lo usa ${du#* } en producción. Elige otro subdominio (p. ej. ${d%%.*}-test.$(zona_de "$d"))." ;;
      *) falla "$d ya lo usa: $du" ;;
    esac
  fi
  z=$(zona_de "$d"); zid=$(zone_id "$z" 2>/dev/null) || falla "El dominio $z no está en tu cuenta de Cloudflare."
  [[ -n ${2:-} ]] && return 0
  hay=$(cf "$CF_API/zones/$zid/dns_records?name=$d" | py 'print(" ".join(r["type"] for r in d["result"] if r["type"] in ("A","AAAA","CNAME")))')
  [[ -z $hay ]] || falla "$d ya tiene un registro DNS ($hay) en Cloudflare. Bórralo allí antes si de verdad es para esta prueba."
}

necesita_npm() {
  [[ -s $NPM_CRED ]] || falla "Falta conectar Nginx Proxy Manager: guarda su correo y su contraseña (una por línea) en $NPM_CRED
  (en este servidor:  nano ~/.config/npm-cred  y luego  chmod 600 ~/.config/npm-cred), o conéctalo desde el panel"
}

# ------------------------------------------------------------------ lectura
estado() {
  echo "@@npm"; [[ -s $NPM_CRED ]] && echo si || echo no
  echo "@@copia"; cat "$BACKUP_DIR/FECHA" 2>/dev/null; echo
  echo "@@produccion"; local n; for n in "${PROYECTOS[@]}"; do echo "$n|${P_REPO[$n]}|${P_TIPO[$n]}|${P_DATOS[$n]}|${P_RUTA[$n]}|${P_PUERTO[$n]}"; done
  echo "@@pruebas"
  local tmp; tmp=$(mktemp -d)
  docker ps -a --filter label=com.docker.compose.project=pruebas --format '{{.Names}}|{{.State}}|{{.Status}}' > "$tmp/docker" 2>/dev/null
  for n in "${PRUEBAS[@]}"; do
    ( c=$(grep "^$n-prueba|" "$tmp/docker" | cut -d'|' -f2)
      [[ $c == running ]] && h=$(curl -sk -o /dev/null -A "$UA" --max-time 6 -w '%{http_code}' --resolve "${PB_DOM[$n]}:443:127.0.0.1" "https://${PB_DOM[$n]}${PB_RUTA[$n]}" 2>/dev/null) || h=""
      echo "$h" > "$tmp/http-$n"
      r=$(timeout 10 git ls-remote "$GIT_URL/${PB_REPO[$n]}.git" "refs/heads/${PB_RAMA[$n]}" 2>/dev/null | cut -c1-7)
      echo "${r:-?}" > "$tmp/remoto-$n" ) &
  done; wait
  for n in "${PRUEBAS[@]}"; do
    local dir="$PRUEBAS_DIR/proyectos/$n" info st
    info=$(git -C "$dir" log -1 --format='%h|%ct|%s' 2>/dev/null || echo "||")
    st=$(grep "^$n-prueba|" "$tmp/docker" | cut -d'|' -f2,3); st=${st:-|}
    echo "$n|${PB_REPO[$n]}|${PB_TIPO[$n]}|${PB_PUERTO[$n]}|${PB_RAMA[$n]}|${PB_DOM[$n]}|${PB_DATOS[$n]}|${PB_RUTA[$n]}|$st|$(cat "$tmp/http-$n")|$(cat "$tmp/remoto-$n")|$(existe_proyecto "$n" && echo si || echo no)|$(head -1 "$PRUEBAS_DIR/data/.$n.origen" 2>/dev/null)|$info"
  done
  rm -rf "$tmp"
}

ramas() {  # usuario/repo
  [[ ${1:-} =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || falla "Repositorio no válido"
  timeout 20 git ls-remote --heads "$GIT_URL/$1.git" 2>/dev/null | sed 's#.*refs/heads/##' | sort \
    || falla "No se pudo leer $GIT_URL/$1"
}

logs() {
  existe_prueba "${1:-}" || falla "No existe la prueba '${1:-}'"
  local k=${2:-200}; [[ $k =~ ^[0-9]+$ ]] && (( k <= 2000 )) || k=200
  docker logs --tail "$k" -t "$1-prueba" 2>&1 || echo "(el contenedor no existe todavía)"
}

# Credenciales de Nginx Proxy Manager desde el panel: correo y contraseña por la entrada estándar (una línea cada
# uno, nunca en la línea de órdenes). Solo se guardan si NPM las acepta.
npm_cred() {
  local correo clave
  IFS= read -r correo; IFS= read -r clave
  [[ -n $correo && -n $clave ]] || falla "Faltan el correo o la contraseña"
  NPM_CORREO=$correo NPM_CLAVE=$clave python3 - <<'PY2' || exit 1
import json, os, sys, urllib.error, urllib.request
body = json.dumps({"identity": os.environ["NPM_CORREO"], "secret": os.environ["NPM_CLAVE"]}).encode()
try:
    urllib.request.urlopen(urllib.request.Request(os.environ["NPM_API"] + "/tokens", data=body,
                                                  headers={"Content-Type": "application/json"}), timeout=10).read()
except urllib.error.HTTPError as e:
    print("Nginx Proxy Manager no acepta ese correo y contraseña" if e.code in (400, 401, 403)
          else f"Nginx Proxy Manager responde HTTP {e.code}")
    sys.exit(1)
except OSError as e:
    print(f"No se puede hablar con Nginx Proxy Manager ({os.environ['NPM_API']}): {e}")
    sys.exit(1)
PY2
  ( umask 077; printf '%s\n%s\n' "$correo" "$clave" > "$NPM_CRED.tmp" ) && chmod 600 "$NPM_CRED.tmp" && mv "$NPM_CRED.tmp" "$NPM_CRED" \
    || falla "No se pudo guardar $NPM_CRED"
  log "Panel: Nginx Proxy Manager conectado ($NPM_CRED)"
  echo ok
}

# ------------------------------------------------------------------ acciones
crear() {  # nombre repo tipo puerto rama dominio datos ruta modo
  local n=$1 repo=$2 tipo=$3 puerto=$4 rama=$5 dom=$6 datos=$7 ruta=$8 modo=${9:-vacios}
  [[ $n =~ ^[a-z][a-z0-9-]{1,30}$ && $n != proxy ]] || falla "Nombre no válido (minúsculas, números y guiones)"
  existe_prueba "$n" && falla "Ya hay una prueba de $n"
  if existe_proyecto "$n"; then repo=${P_REPO[$n]}; tipo=${P_TIPO[$n]}; datos=${P_DATOS[$n]}; fi
  [[ $repo =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || falla "Repositorio no válido (usuario/repo)"
  [[ $tipo == docker || $tipo == web ]] || falla "Tipo no válido"
  [[ $datos == si || $datos == no ]] || falla "Datos debe ser si o no"
  [[ $ruta =~ ^/[A-Za-z0-9/_.-]*$ ]] || falla "Ruta no válida"
  [[ $rama =~ ^[A-Za-z0-9._/-]+$ ]] || falla "Rama no válida"
  [[ $modo == vacios || $modo == copia ]] || falla "Datos iniciales: vacios o copia"
  [[ $modo == copia && ! -d $BACKUP_DIR/data/$n ]] && falla "No hay datos de producción de $n que copiar"
  [[ $puerto =~ ^[0-9]+$ ]] && (( puerto >= 1024 && puerto <= 65535 )) || falla "Puerto no válido"
  local du; du=$(dueno_puerto "$puerto") && falla "El puerto $puerto ya lo usa $du"
  ss -ltn | grep -q ":$puerto " && falla "El puerto $puerto ya está ocupado en este servidor"
  validar_dominio "$dom"
  necesita_npm
  timeout 20 git ls-remote --exit-code --heads "$GIT_URL/$repo.git" "$rama" >/dev/null 2>&1 \
    || falla "No encuentro la rama «$rama» en $GIT_URL/$repo"

  log "=== Prueba nueva: $n ($repo, rama $rama) en $dom, puerto $puerto, datos $modo ==="
  local env="$ENV_P_SRC/$n.env" env_nuevo=no dir="$PRUEBAS_DIR/proyectos/$n"
  deshacer() {
    echo; echo "== Ha fallado: se deshace"
    dc_p rm -sf "$n" >/dev/null 2>&1; docker image rm "pruebas-$n:local" >/dev/null 2>&1
    [[ -s $NPM_CRED ]] && npm "$n" "$puerto" --antes "$dom" >/dev/null 2>&1
    dns_borrar "$dom"
    conf_quitar "$n"; recargar; sincronizar_pruebas >/dev/null 2>&1
    rm -rf "${dir:?}"; [[ $env_nuevo == si ]] && rm -f "$env"
    log "Prueba $n: alta fallida y deshecha"
    exit 1
  }

  echo "== Clonando $repo (rama $rama)"
  rm -rf "${dir:?}"
  git clone -q --branch "$rama" "$GIT_URL/$repo.git" "$dir" || deshacer
  if [[ ! -f $env ]]; then
    env_nuevo=si
    if [[ -f $ENV_SRC/$n.env ]]; then
      echo "== Variables: copia de las de producción, con las direcciones cambiadas a $dom"
      ( umask 077; cp "$ENV_SRC/$n.env" "$env" ); env_dominio "$env" "$dom" ${P_DOM[$n]}
    elif [[ $tipo == docker ]]; then ( umask 077; : > "$env" ); fi
  fi
  [[ $tipo == docker && ! -f $SERVICIOS_SRC/$n.yml && ! -f $dir/Dockerfile ]] && { echo "No hay Dockerfile en la raíz de la rama $rama."; deshacer; }

  conf_poner "$n" "$repo" "$tipo" "$puerto" "$rama" "$dom" "$datos" "$ruta"; recargar
  sincronizar_pruebas || deshacer
  echo "== Datos ($modo)"
  preparar_datos "$n" "$modo" || deshacer

  local z; z=$(zona_de "$dom")
  if [[ ! -s $ORIGIN_CERTS/$z.pem ]]; then cert_origen "$z" casa && echo "  certificado de origen creado para $z" || deshacer; fi
  echo "== Construyendo y arrancando (puede tardar unos minutos)"
  dc_p up -d --build "$n" || deshacer
  echo "== DNS y proxy de casa"
  local ip; ip=$(home_ip) || { echo "No se pudo saber la IP de casa"; deshacer; }
  dns_set_a "$dom" "$z" "$ip" || deshacer
  npm "$n" "$puerto" "$dom" || deshacer
  echo "== Comprobando https://$dom$ruta"
  local code; code=$(check_prueba "$n") || { echo "No responde (HTTP $code). Mira sus logs; la prueba se queda creada para que puedas revisarla."; log "Prueba $n creada pero no responde (HTTP $code)"; exit 1; }
  log "Prueba $n en marcha: https://$dom ($rama)"
  echo; echo "Lista: https://$dom$ruta"
}

encender() {
  existe_prueba "$1" || falla "No existe la prueba '$1'"
  sincronizar_pruebas || exit 1
  log "Prueba $1: encendida"
  dc_p up -d "$1" || exit 1
  local code; code=$(check_prueba "$1") && echo "Responde (HTTP $code): https://${PB_DOM[$1]}${PB_RUTA[$1]}" || falla "No responde (HTTP $code); mira sus logs"
}

apagar() {
  existe_prueba "$1" || falla "No existe la prueba '$1'"
  dc_p stop "$1" && log "Prueba $1: apagada" && echo "Apagada. Sus datos se quedan como estaban."
}

actualizar() {  # nombre [rama]
  local n=$1 rama=${2:-${PB_RAMA[$1]:-}} dir="$PRUEBAS_DIR/proyectos/$1"
  existe_prueba "$n" || falla "No existe la prueba '$n'"
  [[ $rama =~ ^[A-Za-z0-9._/-]+$ ]] || falla "Rama no válida"
  echo "== Bajando la rama $rama de ${PB_REPO[$n]}"
  git -C "$dir" fetch -q origin "+refs/heads/$rama:refs/remotes/origin/$rama" || falla "No encuentro la rama «$rama» en GitHub"
  local antes; antes=$(git -C "$dir" rev-parse --short HEAD 2>/dev/null)
  git -C "$dir" checkout -q -B "$rama" "origin/$rama" && git -C "$dir" reset -q --hard "origin/$rama" && git -C "$dir" clean -qfdx || exit 1
  if [[ $rama != "${PB_RAMA[$n]}" ]]; then
    conf_poner "$n" "${PB_REPO[$n]}" "${PB_TIPO[$n]}" "${PB_PUERTO[$n]}" "$rama" "${PB_DOM[$n]}" "${PB_DATOS[$n]}" "${PB_RUTA[$n]}" "${PB_EXTRA[$n]:-}"; recargar
  fi
  echo "  $antes -> $(git -C "$dir" log -1 --format='%h %s')"
  sincronizar_pruebas || exit 1
  echo "== Construyendo y arrancando"
  dc_p up -d --build "$n" || exit 1
  log "Prueba $n actualizada: rama $rama, $(git -C "$dir" rev-parse --short HEAD)"
  local code; code=$(check_prueba "$n") && echo "Responde (HTTP $code): https://${PB_DOM[$n]}${PB_RUTA[$n]}" || falla "No responde (HTTP $code); mira sus logs"
}

datos() {  # nombre vacios|copia
  local n=$1 modo=${2:-}
  existe_prueba "$n" || falla "No existe la prueba '$n'"
  [[ $modo == vacios || $modo == copia ]] || falla "vacios o copia"
  [[ ${PB_DATOS[$n]} == si || -n $(carpetas_datos "$n") ]] || falla "Esta prueba no guarda datos"
  local estaba; estaba=$(docker inspect -f '{{.State.Running}}' "$n-prueba" 2>/dev/null)
  dc_p stop "$n" >/dev/null 2>&1
  preparar_datos "$n" "$modo" || exit 1
  log "Prueba $n: datos cambiados ($modo)"
  echo "Los de antes quedan en $PRUEBAS_DIR/data/.$n.anterior (solo el último cambio)."
  if [[ $estaba == true ]]; then
    dc_p up -d "$n" || exit 1
    local code; code=$(check_prueba "$n") && echo "Responde (HTTP $code)" || falla "No responde (HTTP $code); mira sus logs"
  fi
}

editar() {  # nombre dominio ruta
  local n=$1 dom=${2:-} ruta=${3:-}
  existe_prueba "$n" || falla "No existe la prueba '$n'"
  [[ $ruta =~ ^/[A-Za-z0-9/_.-]*$ ]] || falla "Ruta no válida"
  local viejo=${PB_DOM[$n]}
  [[ $dom == "$viejo" && $ruta == "${PB_RUTA[$n]}" ]] && { echo "No hay nada que cambiar."; return 0; }
  if [[ $dom != "$viejo" ]]; then
    validar_dominio "$dom"; necesita_npm
    local z; z=$(zona_de "$dom")
    [[ -s $ORIGIN_CERTS/$z.pem ]] || cert_origen "$z" casa || exit 1
    local ip; ip=$(home_ip) || falla "No se pudo saber la IP de casa"
    dns_set_a "$dom" "$z" "$ip" || exit 1
    npm "$n" "${PB_PUERTO[$n]}" --antes "$viejo" "$dom" ${PB_EXTRA[$n]:-} || exit 1
    dns_borrar "$viejo"
  fi
  local cambio; cambio=$(env_dominio "$ENV_P_SRC/$n.env" "$dom" "$viejo"); [[ -n $cambio ]] && echo "$cambio"
  conf_poner "$n" "${PB_REPO[$n]}" "${PB_TIPO[$n]}" "${PB_PUERTO[$n]}" "${PB_RAMA[$n]}" "$dom" "${PB_DATOS[$n]}" "$ruta" "${PB_EXTRA[$n]:-}"; recargar
  sincronizar_pruebas || exit 1
  [[ -n $cambio && $(docker inspect -f '{{.State.Running}}' "$n-prueba" 2>/dev/null) == true ]] && dc_p up -d --force-recreate "$n"
  log "Prueba $n editada: $dom, ruta $ruta"
  echo "Hecho: https://$dom$ruta"
}

# Dominios extra de una prueba (por ejemplo un subdominio por negocio de una app multi-negocio). Deja la lista EXACTAMENTE
# como se pide: crea DNS y proxy de los nuevos y quita los que ya no esten. No reconstruye ni reinicia el contenedor.
dominios() {  # nombre [dominio...]
  local n=${1:-}; shift || true
  existe_prueba "$n" || falla "No existe la prueba '$n'"
  local nuevos=() d x
  for d in "$@"; do
    [[ $d == "${PB_DOM[$n]}" ]] && falla "$d ya es el dominio principal de la prueba"
    [[ " ${nuevos[*]:-} " == *" $d "* ]] && continue
    [[ " ${PB_EXTRA[$n]:-} " == *" $d "* ]] || validar_dominio "$d"   # los que ya tiene no se revalidan (ya tienen su DNS)
    nuevos+=("$d")
  done
  necesita_npm
  local ip; ip=$(home_ip) || falla "No se pudo saber la IP de casa"
  for d in "${nuevos[@]}"; do
    local z; z=$(zona_de "$d")
    [[ -s $ORIGIN_CERTS/$z.pem ]] || cert_origen "$z" casa || exit 1
    dns_set_a "$d" "$z" "$ip" || exit 1
  done
  npm "$n" "${PB_PUERTO[$n]}" --antes "${PB_DOM[$n]} ${PB_EXTRA[$n]:-}" "${PB_DOM[$n]}" "${nuevos[@]}" || exit 1
  for x in ${PB_EXTRA[$n]:-}; do [[ " ${nuevos[*]:-} " == *" $x "* ]] || dns_borrar "$x"; done
  conf_poner "$n" "${PB_REPO[$n]}" "${PB_TIPO[$n]}" "${PB_PUERTO[$n]}" "${PB_RAMA[$n]}" "${PB_DOM[$n]}" "${PB_DATOS[$n]}" "${PB_RUTA[$n]}" "${nuevos[*]:-}"; recargar
  log "Prueba $n: dominios extra = ${nuevos[*]:-ninguno}"
  echo "Hecho. Dominios de la prueba: ${PB_DOM[$n]} ${nuevos[*]:-}"
}

quitar() {
  local n=$1
  existe_prueba "$n" || falla "No existe la prueba '$n'"
  log "=== Quitando la prueba $n (${PB_DOM[$n]} ${PB_EXTRA[$n]:-}) ==="
  dc_p rm -sf "$n"; docker image rm "pruebas-$n:local" >/dev/null 2>&1
  if [[ -s $NPM_CRED ]]; then npm "$n" "${PB_PUERTO[$n]}" --antes "${PB_DOM[$n]} ${PB_EXTRA[$n]:-}" || echo "AVISO: no se pudo quitar el proxy de NPM; bórralo a mano"
  else echo "AVISO: sin $NPM_CRED: borra a mano el proxy de ${PB_DOM[$n]} en Nginx Proxy Manager"; fi
  local d; for d in ${PB_DOM[$n]} ${PB_EXTRA[$n]:-}; do dns_borrar "$d"; done
  local c; for c in $(carpetas_datos "$n"); do rm -rf "${PRUEBAS_DIR:?}/data/${c:?}" "$PRUEBAS_DIR/data/.$c.anterior"; done
  rm -f "$PRUEBAS_DIR/data/.$n.origen"; rm -rf "${PRUEBAS_DIR:?}/proyectos/${n:?}"
  conf_quitar "$n"; recargar; sincronizar_pruebas
  log "Prueba $n quitada"
  echo "Quitada. Sus variables siguen en $ENV_P_SRC/$n.env por si la vuelves a crear."
}

cmd=${1:-}; shift || true
case $cmd in
  estado|ramas|logs|crear|encender|apagar|actualizar|datos|editar|dominios|quitar) "$cmd" "$@" ;;
  npm-cred) npm_cred ;;
  *) sed -n '2,11p' "$0"; exit 1 ;;
esac
