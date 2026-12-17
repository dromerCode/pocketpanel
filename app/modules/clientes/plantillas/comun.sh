# shellcheck shell=bash
# Configuración y funciones comunes de los scripts de clientes (se carga con "source").
# Principal: una VM que sirve las webs. Respaldo: este servidor («casa»), que las sirve si la VM cae.
# Los proyectos se definen en proyectos.conf; cada uno tiene su servicio en servicios/<nombre>.yml.
# Lo propio de cada instalación (IPs, dominios, carpetas, dónde están los secretos) va en clientes.conf
# (copia clientes.conf.example); los secretos van en sus propios archivos, nunca en estos scripts.
#
# Misma estructura en las dos máquinas (BASE):
#   docker-compose.yml   generado (en la VM incluye además el proxy)
#   proyectos/<nombre>/  código (copia limpia de main)
#   data/<nombre>/       datos de los proyectos con datos=si
#   servicios/           copia de servicios/ (junto a estos scripts)
#   env/<nombre>.env     variables (no van en git), copia de $ENV_SRC

CL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF="$CL_DIR/proyectos.conf"
SERVICIOS_SRC="$CL_DIR/servicios"

# ---------------------------------------------------------------- clientes.conf
CLIENTES_CONF="${CLIENTES_CONF:-$CL_DIR/clientes.conf}"
if [[ ! -f $CLIENTES_CONF ]]; then
  echo "Falta $CLIENTES_CONF: copia clientes.conf.example y rellénalo (ver README.md)" >&2; exit 1
fi
# shellcheck source=clientes.conf.example
source "$CLIENTES_CONF"
for _v in VM_IP CASA_LAN_IP FLAG_ZONE FLAG_NAME BACKUP_DIR RESTIC_REPO; do
  [[ -n ${!_v:-} ]] || { echo "clientes.conf: falta $_v" >&2; exit 1; }
done
unset _v
VM_USER="${VM_USER:-ubuntu}"
VM_DIR="${VM_DIR:-/srv/apps}"
VM_SSH="$VM_USER@$VM_IP"
CASA_DIR="${CASA_DIR:-$HOME/.local/share/clientes}"          # BASE en casa
ENV_SRC="${ENV_SRC:-$HOME/.config/clientes/env}"
ORIGIN_CERTS="${ORIGIN_CERTS:-$HOME/.config/clientes/origin-npm}"   # certificados de origen de casa (para NPM)
RESTIC_PASS="${RESTIC_PASS:-$HOME/.config/restic-clientes-pass}"
RESTIC_KEEP="${RESTIC_KEEP:---keep-daily 7 --keep-weekly 8 --keep-monthly 12}"
STATE_DIR="${STATE_DIR:-$HOME/.local/state/clientes}"
LOG="$STATE_DIR/clientes.log"
NTFY_FILE="${NTFY_FILE:-$HOME/.config/ntfy-topic}"            # tema de ntfy para avisos al móvil (opcional)
NTFY_URL="${NTFY_URL:-https://ntfy.sh}"
AVISO_TITULO="${AVISO_TITULO:-Servidor clientes}"
CF_TOKEN_FILE="${CF_TOKEN_FILE:-$HOME/.config/cf-token}"
GIT_URL="${GIT_URL:-https://github.com}"                     # repos: $GIT_URL/<usuario>/<repo>.git
DATA_OWNER="${DATA_OWNER:-1000:1000}"                        # dueño de data/<nombre> en la VM (usuario:grupo)
VIGILAR_IPS_CLOUDFLARE="${VIGILAR_IPS_CLOUDFLARE:-no}"
# Nginx Proxy Manager de casa. Las credenciales van en ~/.config/npm-cred (correo y contraseña, una por línea):
# el panel lee y escribe ese mismo archivo, así que no se cambia de sitio.
NPM_CRED="$HOME/.config/npm-cred"
NPM_API="${NPM_API:-http://127.0.0.1:81/api}"
export NPM_CRED NPM_API
declare -p HOME_RECORDS >/dev/null 2>&1 || HOME_RECORDS=()     # "nombre|zona" que apuntan siempre a casa

mkdir -p "$STATE_DIR"
[[ -s $CF_TOKEN_FILE ]] || { echo "Falta el token de Cloudflare en $CF_TOKEN_FILE" >&2; exit 1; }
CF_TOKEN=$(tr -d ' \n\r' < "$CF_TOKEN_FILE")
CF_API="https://api.cloudflare.com/client/v4"

# ---------------------------------------------------------------- proyectos.conf
unset PROYECTOS P_REPO P_TIPO P_PUERTO P_DATOS P_RUTA P_DOM
declare -ga PROYECTOS=()
declare -gA P_REPO P_TIPO P_PUERTO P_DATOS P_RUTA P_DOM
while IFS='|' read -r _c1 _c2 _c3 _c4 _c5 _c6 _c7; do
  _c1=$(echo "$_c1" | xargs); [[ -z $_c1 || $_c1 == \#* ]] && continue
  PROYECTOS+=("$_c1")
  P_REPO[$_c1]=$(echo "$_c2" | xargs); P_TIPO[$_c1]=$(echo "$_c3" | xargs); P_PUERTO[$_c1]=$(echo "$_c4" | xargs)
  P_DATOS[$_c1]=$(echo "$_c5" | xargs); P_RUTA[$_c1]=$(echo "$_c6" | xargs); P_DOM[$_c1]=$(echo "$_c7" | xargs)
done < "$CONF"
unset _c1 _c2 _c3 _c4 _c5 _c6 _c7

zona_de() { local IFS=.; read -ra p <<<"$1"; echo "${p[-2]}.${p[-1]}"; }   # tienda.example.com -> example.com
dominio_principal() { echo "${P_DOM[$1]%% *}"; }
url_check() { echo "$(dominio_principal "$1")${P_RUTA[$1]}"; }
con_datos() { local n; for n in "${PROYECTOS[@]}"; do [[ ${P_DATOS[$n]} == si ]] && echo "$n"; done; return 0; }
existe_proyecto() { [[ -n ${P_TIPO[$1]:-} ]]; }

# "nombre|zona" de todos los dominios de clientes
CLIENT_RECORDS=()
for _n in "${PROYECTOS[@]}"; do for _d in ${P_DOM[$_n]}; do CLIENT_RECORDS+=("$_d|$(zona_de "$_d")"); done; done
ZONAS=$(for _r in "${CLIENT_RECORDS[@]}"; do echo "${_r#*|}"; done | sort -u)
# HOME_RECORDS (clientes.conf): registros que apuntan siempre a casa (nube gris); los mantiene cf-ddns.sh

# ---------------------------------------------------------------- pruebas.conf (proyectos en desarrollo, en casa)
# Una rama de un proyecto (de producción o nuevo) servida desde casa en su subdominio. Las gestiona pruebas.sh.
PRUEBAS_CONF="$CL_DIR/pruebas.conf"
PRUEBAS_DIR="${PRUEBAS_DIR:-$HOME/.local/share/clientes-pruebas}"   # BASE de las pruebas (compose «pruebas», código y datos)
ENV_P_SRC="${ENV_P_SRC:-$HOME/.config/clientes/env-pruebas}"      # variables de cada prueba (no van en git)
unset PRUEBAS PB_REPO PB_TIPO PB_PUERTO PB_RAMA PB_DOM PB_DATOS PB_RUTA PB_EXTRA
declare -ga PRUEBAS=()
# PB_EXTRA: dominios adicionales de la prueba (columna 9 de pruebas.conf, opcional), p. ej. un subdominio por negocio
declare -gA PB_REPO PB_TIPO PB_PUERTO PB_RAMA PB_DOM PB_DATOS PB_RUTA PB_EXTRA
if [[ -f $PRUEBAS_CONF ]]; then
  while IFS='|' read -r _c1 _c2 _c3 _c4 _c5 _c6 _c7 _c8 _c9; do
    _c1=$(echo "$_c1" | xargs); [[ -z $_c1 || $_c1 == \#* ]] && continue
    PRUEBAS+=("$_c1")
    PB_REPO[$_c1]=$(echo "$_c2" | xargs); PB_TIPO[$_c1]=$(echo "$_c3" | xargs); PB_PUERTO[$_c1]=$(echo "$_c4" | xargs)
    PB_RAMA[$_c1]=$(echo "$_c5" | xargs); PB_DOM[$_c1]=$(echo "$_c6" | xargs); PB_DATOS[$_c1]=$(echo "$_c7" | xargs)
    PB_RUTA[$_c1]=$(echo "$_c8" | xargs); PB_EXTRA[$_c1]=$(echo "${_c9:-}" | xargs)
  done < "$PRUEBAS_CONF"
  unset _c1 _c2 _c3 _c4 _c5 _c6 _c7 _c8 _c9
fi
existe_prueba() { [[ -n ${PB_TIPO[$1]:-} ]]; }
# Subdominios de las pruebas: nube naranja con la IP de casa (los mantiene cf-ddns.sh)
PRUEBA_RECORDS=()
for _n in "${PRUEBAS[@]}"; do for _d in ${PB_DOM[$_n]} ${PB_EXTRA[$_n]:-}; do PRUEBA_RECORDS+=("$_d|$(zona_de "$_d")"); done; done
unset _n _d
# ¿De quién es este dominio? Imprime «producción <n>», «prueba <n>» o «casa»; falla si es libre
dueno_dominio() {
  local m x e
  for m in "${PROYECTOS[@]}"; do for x in ${P_DOM[$m]}; do [[ $x == "$1" ]] && { echo "producción $m"; return 0; }; done; done
  for m in "${PRUEBAS[@]}"; do for x in ${PB_DOM[$m]} ${PB_EXTRA[$m]:-}; do [[ $x == "$1" ]] && { echo "prueba $m"; return 0; }; done; done
  for e in "${HOME_RECORDS[@]}"; do [[ ${e%|*} == "$1" ]] && { echo "casa"; return 0; }; done
  return 1
}
# ¿Quién usa este puerto (en proyectos.conf o pruebas.conf)?
dueno_puerto() {
  local m
  for m in "${PROYECTOS[@]}"; do [[ ${P_PUERTO[$m]} == "$1" ]] && { echo "producción $m"; return 0; }; done
  for m in "${PRUEBAS[@]}"; do [[ ${PB_PUERTO[$m]} == "$1" ]] && { echo "prueba $m"; return 0; }; done
  return 1
}

# ---------------------------------------------------------------- utilidades
log() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }

avisar() {
  log "AVISO: $*"
  if [[ -s $NTFY_FILE ]]; then
    curl -s --max-time 10 -H "Title: $AVISO_TITULO" -d "$*" "$NTFY_URL/$(tr -d ' \n' < "$NTFY_FILE")" >/dev/null || true
  fi
}

vm() { ssh -o ConnectTimeout=15 -o BatchMode=yes "$VM_SSH" "$@"; }
dc_vm()   { vm "cd $VM_DIR && docker compose $*"; }
dc_casa() { ( cd "$CASA_DIR" && docker compose "$@" ); }

home_ip() {
  local ip
  ip=$(curl -s4 --max-time 10 https://1.1.1.1/cdn-cgi/trace | sed -n 's/^ip=//p')
  [[ $ip =~ ^[0-9]+(\.[0-9]+){3}$ ]] || ip=$(curl -s4 --max-time 10 https://api.ipify.org)
  [[ $ip =~ ^[0-9]+(\.[0-9]+){3}$ ]] && echo "$ip"
}

# Comprueba un proyecto en la VM o en casa; espera hasta ~30 s. Imprime el código HTTP.
check_en() {  # vm|casa nombre
  local url; url=$(url_check "$2"); local host=${url%%/*} c=000 i
  for i in 1 2 3 4 5 6; do
    if [[ $1 == vm ]]; then
      c=$(vm "curl -sk -o /dev/null -A 'Mozilla/5.0 comprobacion' --max-time 10 -w '%{http_code}' --resolve $host:443:127.0.0.1 https://$url" 2>/dev/null || echo 000)
    else
      c=$(curl -sk -o /dev/null -A 'Mozilla/5.0 comprobacion' --max-time 10 -w '%{http_code}' --resolve "$host:443:127.0.0.1" "https://$url" || echo 000)
    fi
    [[ $c =~ ^(200|30[12])$ ]] && break; sleep 5
  done
  echo "$c"; [[ $c =~ ^(200|30[12])$ ]]
}

# ---------------------------------------------------------------- Cloudflare
cf() { curl -sS --max-time 20 -H "Authorization: Bearer $CF_TOKEN" -H "Content-Type: application/json" "$@"; }
# Parsea JSON de stdin en la variable d y ejecuta el fragmento $1 (usa d y sys).
# Si la respuesta viene vacía o no es JSON (timeout/corte de red al llamar a
# Cloudflare), sale con código 3 sin traceback: el cron reintenta al siguiente ciclo.
py() {
  python3 -c 'import sys, json
raw = sys.stdin.read()
try:
    d = json.loads(raw)
except Exception:
    raise SystemExit(3)
exec(sys.argv[1])' "$1"
}

declare -gA _ZID
zone_id() {
  [[ -n ${_ZID[$1]:-} ]] || _ZID[$1]=$(cf "$CF_API/zones?name=$1" | py 'print(d["result"][0]["id"])')
  echo "${_ZID[$1]}"
}

# Pone un registro A (proxied) apuntando a una IP; lo crea si no existe
dns_set_a() {  # nombre zona ip
  local zid rec
  zid=$(zone_id "$2")
  rec=$(cf "$CF_API/zones/$zid/dns_records?type=A&name=$1" | py 'r=d["result"]; print("%s %s" % (r[0]["id"], r[0]["content"]) if r else "")')
  if [[ -z $rec ]]; then
    cf -X POST --data "{\"type\":\"A\",\"name\":\"$1\",\"content\":\"$3\",\"proxied\":true,\"ttl\":1}" "$CF_API/zones/$zid/dns_records" | py 'sys.exit(0 if d["success"] else 1)'
    log "DNS $1: creado -> $3"
  elif [[ ${rec#* } != "$3" ]]; then
    cf -X PATCH --data "{\"content\":\"$3\",\"proxied\":true}" "$CF_API/zones/$zid/dns_records/${rec%% *}" | py 'sys.exit(0 if d["success"] else 1)'
    log "DNS $1: ${rec#* } -> $3"
  fi
}
dns_proyecto() {  # nombre ip
  local d; for d in ${P_DOM[$1]}; do dns_set_a "$d" "$(zona_de "$d")" "$2"; done
}
clients_to() {  # ip
  local e; for e in "${CLIENT_RECORDS[@]}"; do dns_set_a "${e%|*}" "${e#*|}" "$1"; done
}

# Devuelve "on" si existe la marca; falla (código 1) si no se puede consultar Cloudflare
flag_get() {
  cf "$CF_API/zones/$(zone_id $FLAG_ZONE)/dns_records?type=TXT&name=$FLAG_NAME" \
    | py 'sys.exit(1) if not d.get("success") else None; r=d["result"]; print(r[0]["content"].strip("\"") if r else "")'
}
flag_on() {
  [[ $(flag_get) == on ]] && return
  cf -X POST --data "{\"type\":\"TXT\",\"name\":\"$FLAG_NAME\",\"content\":\"\\\"on\\\"\",\"ttl\":60,\"comment\":\"clientes servidos desde casa\"}" \
     "$CF_API/zones/$(zone_id $FLAG_ZONE)/dns_records" | py 'sys.exit(0 if d["success"] else 1)'
  log "Marca $FLAG_NAME = on"
}
flag_off() {
  local zid; zid=$(zone_id $FLAG_ZONE)
  cf "$CF_API/zones/$zid/dns_records?type=TXT&name=$FLAG_NAME" | py 'print("\n".join(r["id"] for r in d["result"]))' |
    while read -r id; do if [[ -n $id ]]; then cf -X DELETE "$CF_API/zones/$zid/dns_records/$id" >/dev/null; log "Marca $FLAG_NAME borrada"; fi; done
}

# ¿Están los clientes servidos desde casa? Marca local (fiable aunque Cloudflare no responda) o marca en Cloudflare.
# Código 0 = sí, 1 = no, 2 = no se sabe (Cloudflare no responde y no hay marca local)
EN_CASA_FILE="$STATE_DIR/en-casa"
en_casa() {
  [[ -f $EN_CASA_FILE ]] && return 0
  local f; f=$(flag_get) || return 2
  [[ $f == on ]]
}

# Mantenimiento (copia/despliegue/traslado en curso): la vigilancia no cuenta fallos mientras dure
MANT_FILE="$STATE_DIR/mantenimiento"
mant_on() {   # si ya lo tiene otro script vivo (p. ej. actualizar.sh que llama a copia-vm.sh), se respeta
  if [[ -f $MANT_FILE ]]; then local p; p=$(awk '{print $1}' "$MANT_FILE"); kill -0 "$p" 2>/dev/null && return 0; fi
  echo "$$ $(date +%s) $(basename "$0")" > "$MANT_FILE"
}
mant_off() { [[ -f $MANT_FILE && $(awk '{print $1}' "$MANT_FILE") == "$$" ]] && rm -f "$MANT_FILE"; return 0; }
en_mant() {  # activo y de menos de 2 h (por si un script murió sin limpiarlo)
  [[ -f $MANT_FILE ]] || return 1
  local t; t=$(awk '{print $2}' "$MANT_FILE"); (( $(date +%s) - ${t:-0} < 7200 ))
}

# Certificado de origen de Cloudflare (15 años). La clave se genera donde se va a usar y no sale de allí.
cert_origen() {  # zona  dónde(vm|casa)
  local z=$1 csr body
  if [[ $2 == vm ]]; then
    csr=$(vm "cd $VM_DIR/proxy/certs && openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj '/CN=$z' -keyout $z.key.new -out - 2>/dev/null && chmod 600 $z.key.new")
  else
    local D="$ORIGIN_CERTS"; mkdir -p "$D"
    csr=$( umask 077; openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj "/CN=$z" -keyout "$D/$z.key" -out - 2>/dev/null )
  fi
  body=$(python3 -c 'import json,sys; print(json.dumps({"hostnames":[sys.argv[1],"*."+sys.argv[1]],"requested_validity":5475,"request_type":"origin-ecc","csr":sys.argv[2]}))' "$z" "$csr")
  cf -X POST --data "$body" "$CF_API/certificates" | py 'assert d["success"], d["errors"]; print(d["result"]["certificate"])' > "$STATE_DIR/.cert.tmp"
  if [[ $2 == vm ]]; then
    vm "cd $VM_DIR/proxy/certs && cat > $z.pem && mv $z.key.new $z.key" < "$STATE_DIR/.cert.tmp"
  else
    mv "$STATE_DIR/.cert.tmp" "$ORIGIN_CERTS/$z.pem"
  fi
  rm -f "$STATE_DIR/.cert.tmp"
}

# ---------------------------------------------------------------- generación de configuración
# docker-compose.yml de una máquina (vm|casa)
generar_compose() {
  local sitio=$1 bind n
  [[ $sitio == vm ]] && bind=127.0.0.1 || bind=0.0.0.0
  echo "# GENERADO por los scripts de clientes (comun.sh) a partir de proyectos.conf y servicios/*.yml. No editar aquí."
  echo "name: clientes"
  echo "services:"
  if [[ $sitio == vm ]]; then
    cat <<'EOF'
  proxy:
    image: nginx:1.29-alpine
    container_name: proxy
    restart: unless-stopped
    network_mode: host
    volumes:
      - ./proxy/conf.d:/etc/nginx/conf.d:ro
      - ./proxy/certs:/etc/nginx/certs:ro
    logging: {driver: json-file, options: {max-size: 10m, max-file: "3"}}
EOF
  fi
  for n in "${PROYECTOS[@]}"; do
    [[ -f $SERVICIOS_SRC/$n.yml ]] || { echo "Falta servicios/$n.yml" >&2; return 1; }
    sed "s/@BIND@/$bind/g" "$SERVICIOS_SRC/$n.yml"
  done
}

# nginx del proxy de la VM: un bloque por proyecto y zona (cada zona usa su certificado de origen)
generar_nginx_vm() {
  local n d z nombres
  echo "# GENERADO por los scripts de clientes (comun.sh) a partir de proyectos.conf. No editar aquí."
  for n in "${PROYECTOS[@]}"; do
    for z in $(for d in ${P_DOM[$n]}; do zona_de "$d"; done | sort -u); do
      nombres=""; for d in ${P_DOM[$n]}; do [[ $(zona_de "$d") == "$z" ]] && nombres+=" $d"; done
      cat <<EOF

# $n
server {
    listen 443 ssl;
    http2 on;
    server_name$nombres;
    ssl_certificate     /etc/nginx/certs/$z.pem;
    ssl_certificate_key /etc/nginx/certs/$z.key;
    add_header Strict-Transport-Security "max-age=31536000" always;
    location / { proxy_pass http://127.0.0.1:${P_PUERTO[$n]}; include conf.d/proxy_params.inc; }
}
EOF
    done
  done
}

# Sube a la VM servicios, env, compose y nginx; regenera el compose de casa. No arranca ni para nada.
sincronizar_config() {
  local tmp; tmp=$(mktemp -d)
  if ! generar_compose vm > "$tmp/docker-compose.yml" || ! generar_nginx_vm > "$tmp/20-proyectos.conf"; then rm -rf "$tmp"; return 1; fi
  vm "mkdir -p $VM_DIR/proyectos $VM_DIR/data $VM_DIR/servicios $VM_DIR/env $VM_DIR/proxy/conf.d"
  rsync -a --delete "$SERVICIOS_SRC/" "$VM_SSH:$VM_DIR/servicios/"
  rsync -a --delete --chmod=D700,F600 "$ENV_SRC/" "$VM_SSH:$VM_DIR/env/"
  rsync -a "$tmp/docker-compose.yml" "$VM_SSH:$VM_DIR/docker-compose.yml"
  rsync -a "$CL_DIR/proxy/" "$VM_SSH:$VM_DIR/proxy/conf.d/"
  rsync -a "$tmp/20-proyectos.conf" "$VM_SSH:$VM_DIR/proxy/conf.d/20-proyectos.conf"
  vm "cd $VM_DIR && docker compose config -q" || { rm -rf "$tmp"; return 1; }
  # el proxy recarga su configuración si está en marcha y es válida
  vm "docker exec proxy nginx -t -q >/dev/null 2>&1 && docker exec proxy nginx -s reload >/dev/null 2>&1; true"
  mkdir -p "$CASA_DIR"/{proyectos,data}
  rsync -a --delete "$SERVICIOS_SRC/" "$CASA_DIR/servicios/"
  rsync -a --delete --chmod=D700,F600 "$ENV_SRC/" "$CASA_DIR/env/"
  generar_compose casa > "$CASA_DIR/docker-compose.yml"
  rm -rf "$tmp"
  dc_casa config -q
}

# Sube el código de un proyecto (copia limpia de main en casa) a la VM
subir_codigo() {  # nombre
  rsync -az --delete --exclude .git --exclude node_modules --exclude dist --exclude .env \
        "$CASA_DIR/proyectos/$1/" "$VM_SSH:$VM_DIR/proyectos/$1/"
}
