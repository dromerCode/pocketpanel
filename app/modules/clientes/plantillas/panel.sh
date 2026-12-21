#!/usr/bin/env bash
# Lo que usa el panel web (PocketPanel, módulo «clientes»): leer el estado y lanzar las acciones.
# También sirve a mano:  panel.sh estado | dns | copias | versiones | sucesos | crons | logs <proyecto>
#
# Lectura: imprime secciones «@@nombre» con líneas sencillas (o JSON tal cual de restic/Cloudflare).
# Acciones: «panel.sh lanzar <acción> [args]» arranca la acción suelta del panel (sigue aunque el panel se reinicie),
# una cada vez, y escribe en $PANEL_DIR/trabajo.log; «panel.sh trabajo» dice cómo va.
set -uo pipefail
source "$(dirname "$0")/comun.sh"
YO="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
PANEL_DIR="$STATE_DIR/panel"; mkdir -p "$PANEL_DIR"
T_LOG="$PANEL_DIR/trabajo.log"; T_PID="$PANEL_DIR/trabajo.pid"; T_NOMBRE="$PANEL_DIR/trabajo.nombre"
UA='Mozilla/5.0 comprobacion'
export RESTIC_REPOSITORY="$RESTIC_REPO" RESTIC_PASSWORD_FILE="$RESTIC_PASS"

vmr() { ssh -o ConnectTimeout=8 -o BatchMode=yes "$VM_SSH" "$@"; }   # lectura: espera menos que vm()
cfr() { curl -sS --max-time 8 -H "Authorization: Bearer $CF_TOKEN" "$@" 2>/dev/null; }
sitio() { [[ -f $EN_CASA_FILE ]] && echo casa || echo vm; }
corriendo() { [[ -s $T_PID ]] && kill -0 "$(cat "$T_PID")" 2>/dev/null; }
mt() { stat -c %Y "$1" 2>/dev/null || echo 0; }

# ------------------------------------------------------------------ lectura
estado() {
  echo "@@modo"
  if [[ -f $EN_CASA_FILE ]]; then echo "casa|$(cat "$EN_CASA_FILE")"
  else
    f=$(cfr "$CF_API/zones/$(zone_id $FLAG_ZONE 2>/dev/null)/dns_records?type=TXT&name=$FLAG_NAME" \
        | py 'sys.exit(1) if not d.get("success") else None; r=d["result"]; print(r[0]["content"].strip("\"") if r else "")' 2>/dev/null) \
      && { [[ $f == on ]] && echo "casa|" || echo "vm|"; } || echo "desconocido|"
  fi
  echo "@@vigilancia"
  echo "fallos|$(cat "$STATE_DIR/fallos" 2>/dev/null || echo 0)"
  echo "parcial|$([[ -f $STATE_DIR/parcial ]] && echo si || echo no)"
  en_mant && echo "mantenimiento|$(awk '{print $3}' "$MANT_FILE")|$(awk '{print $2}' "$MANT_FILE")"
  echo "ahora|$(date +%s)"
  echo "ips|$VM_IP|$CASA_LAN_IP"
  echo "@@proyectos"
  local n dir info
  for n in "${PROYECTOS[@]}"; do
    dir="$CASA_DIR/proyectos/$n"; hecho=$(cat "$STATE_DIR/desplegado-$n" 2>/dev/null || true)
    info=""; [[ -n $hecho ]] && info=$(git -C "$dir" log -1 --format='%ct|%s' "$hecho" 2>/dev/null || true)
    echo "$n|${P_REPO[$n]}|${P_TIPO[$n]}|${P_PUERTO[$n]}|${P_DATOS[$n]}|${P_RUTA[$n]}|${P_DOM[$n]}|$hecho|$(cat "$STATE_DIR/fallido-$n" 2>/dev/null || true)|$(mt "$STATE_DIR/desplegado-$n")|${info:-|}"
  done
  echo "@@copia"
  echo "fecha|$(cat "$BACKUP_DIR/FECHA" 2>/dev/null || true)"
  echo "@@trabajo"
  if corriendo; then echo "running|$(cat "$T_NOMBRE" 2>/dev/null)"; else echo "idle|$(cat "$T_NOMBRE" 2>/dev/null)|$(tail -n 1 "$T_LOG" 2>/dev/null | sed -n 's/^@rc //p')"; fi

  # Casa y VM a la vez (lo lento es la red)
  local tmp; tmp=$(mktemp -d)
  ( docker ps -a --filter label=com.docker.compose.project=clientes --format '{{.Names}}|{{.State}}|{{.Status}}' > "$tmp/casa" 2>/dev/null ) &
  ( for n in "${PROYECTOS[@]}"; do
      ( u=$(url_check "$n"); echo "$n|$(curl -s -o /dev/null -A "$UA" --max-time 8 -w '%{http_code}|%{time_total}' "https://$u" 2>/dev/null || true)" ) &
    done; wait ) > "$tmp/publico" &
  local lista=""; for n in "${PROYECTOS[@]}"; do lista+="$n=$(url_check "$n") "; done
  ( vmr "echo @@vm-sys; cat /proc/uptime /proc/loadavg; nproc; grep -E '^(MemTotal|MemAvailable):' /proc/meminfo; df -P -B1 / | tail -1
         echo @@vm-docker; docker ps -a --format '{{.Names}}|{{.State}}|{{.Status}}'
         echo @@vm-http
         for p in $lista; do ( n=\${p%%=*}; u=\${p#*=}; h=\${u%%/*}
           echo \"\$n|\$(curl -sk -o /dev/null -A '$UA' --max-time 6 -w '%{http_code}' --resolve \$h:443:127.0.0.1 https://\$u)\" ) & done; wait" \
      > "$tmp/vm" 2>/dev/null || echo "@@vm-error" >> "$tmp/vm" ) &
  wait
  echo "@@casa-docker"; cat "$tmp/casa"
  echo "@@publico"; cat "$tmp/publico"
  cat "$tmp/vm"
  rm -rf "$tmp"
}

dns() {
  echo "@@modo"; echo "$(sitio)"
  echo "@@ip-casa"; home_ip || true
  echo "@@ip-vm"; echo "$VM_IP"
  echo "@@casa"; local e; for e in "${HOME_RECORDS[@]}"; do echo "${e%|*}"; done
  echo "@@clientes"; local n d; for n in "${PROYECTOS[@]}"; do for d in ${P_DOM[$n]}; do echo "$d|$n"; done; done
  echo "@@pruebas"; for n in "${PRUEBAS[@]}"; do echo "${PB_DOM[$n]}|$n"; done
  local z zid
  for z in $(for e in "${HOME_RECORDS[@]}" "${CLIENT_RECORDS[@]}" "${PRUEBA_RECORDS[@]}"; do echo "${e#*|}"; done | sort -u); do
    zid=$(zone_id "$z" 2>/dev/null) || { echo "@@error"; echo "$z"; continue; }
    echo "@@zona"; echo "$z"
    echo "@@registros"; cfr "$CF_API/zones/$zid/dns_records?per_page=500"; echo
    echo "@@ns"; cfr "$CF_API/zones/$zid" | py 'r=d["result"]; print("%s|%s" % (r["status"], " ".join(r["name_servers"])))' 2>/dev/null
  done
}

copias() {
  echo "@@fecha"; cat "$BACKUP_DIR/FECHA" 2>/dev/null
  echo "@@tam"; du -sb "$BACKUP_DIR" 2>/dev/null | cut -f1; du -sb "$RESTIC_REPO" 2>/dev/null | cut -f1
  echo "@@disco"; df -P -B1 "$RESTIC_REPO" | tail -1
  echo "@@datos"; ( cd "$BACKUP_DIR/data" 2>/dev/null && du -sb -- * 2>/dev/null | awk '{print $2"|"$1}' )
  echo "@@condatos"; con_datos
  echo "@@comprobado"; mt "$PANEL_DIR/copias-comprobadas"
  echo "@@snapshots"; restic snapshots --json 2>/dev/null; echo
}

versiones() {
  local n
  for n in "${PROYECTOS[@]}"; do
    ( r=$(timeout 15 git ls-remote "$GIT_URL/${P_REPO[$n]}.git" refs/heads/main 2>/dev/null | cut -c1-7); echo "$n|${r:-?}" ) &
  done; wait
}

sucesos() { tail -n "${1:-300}" "$LOG"; }

crons() {
  echo "@@crons"; crontab -l 2>/dev/null | grep -E 'cf-ddns\.sh|vigilar-vm\.sh|copia-vm\.sh'
  echo "@@latidos"
  echo "ddns|$(mt "$STATE_DIR/latido-ddns")"
  echo "vigilancia|$(mt "$STATE_DIR/latido-vigilancia")"
  echo "copia|$(date -d "$(cat "$BACKUP_DIR/FECHA" 2>/dev/null)" +%s 2>/dev/null || echo 0)"
  echo "despliegue|$(mt "$STATE_DIR/latido-despliegue")|$(cat "$STATE_DIR/latido-despliegue" 2>/dev/null || true)"
  echo "errores|$(mt "$STATE_DIR/cron.err")|$(stat -c %s "$STATE_DIR/cron.err" 2>/dev/null || echo 0)"
  echo "ahora|$(date +%s)"
}

logs() {  # proyecto|proxy  líneas
  local n=${1:-} k=${2:-200}
  [[ $n == proxy ]] || existe_proyecto "$n" || { echo "No existe '$n'"; exit 1; }
  [[ $k =~ ^[0-9]+$ ]] && (( k <= 2000 )) || k=200
  if [[ $(sitio) == casa && $n != proxy ]]; then docker logs --tail "$k" -t "$n" 2>&1
  else vmr "docker logs --tail $k -t $n 2>&1" || echo "(no se pudo entrar en la VM)"; fi
}

# ------------------------------------------------------------------ crons
PAUSA='#PAUSADO# '
cron_patron() { case $1 in ddns) echo 'cf-ddns\.sh' ;; vigilancia) echo 'vigilar-vm\.sh' ;; noche) echo 'copia-vm\.sh' ;; *) return 1 ;; esac; }
cron_cambiar() {  # expresión sed
  local antes despues
  antes=$(crontab -l 2>/dev/null) && [[ -n $antes ]] || { echo "No se pudo leer el crontab"; return 1; }
  despues=$(printf '%s\n' "$antes" | sed -E "$1")
  [[ $(printf '%s\n' "$despues" | wc -l) == $(printf '%s\n' "$antes" | wc -l) ]] || { echo "Cambio de crontab inesperado; no se toca"; return 1; }
  [[ $despues == "$antes" ]] && { echo "sin cambios"; return 0; }
  printf '%s\n' "$antes" > "$PANEL_DIR/crontab.anterior"
  printf '%s\n' "$despues" | crontab - && echo "hecho"
}
cron_pausar()   { local p; p=$(cron_patron "${1:-}") || { echo "Tarea desconocida"; return 1; }; cron_cambiar "/^[^#].*$p/ s/^/$PAUSA/" && log "Panel: tarea programada '$1' PAUSADA"; }
cron_reanudar() { local p; p=$(cron_patron "${1:-}") || { echo "Tarea desconocida"; return 1; }; cron_cambiar "/^$PAUSA.*$p/ s/^$PAUSA//" && log "Panel: tarea programada '$1' reanudada"; }
cron_hora() {  # HH:MM de la copia + despliegue de cada noche
  [[ ${1:-} =~ ^([01][0-9]|2[0-3]):([0-5][0-9])$ ]] || { echo "Hora no válida (HH:MM)"; return 1; }
  local h=$((10#${BASH_REMATCH[1]})) m=$((10#${BASH_REMATCH[2]}))
  cron_cambiar "/copia-vm\.sh/ s/^(($PAUSA)?)[0-9]+ +[0-9]+ /\1$m $h /" && log "Panel: copia y despliegue de cada noche a las $1"
}

# ------------------------------------------------------------------ acciones
titulo() {
  case $1 in
    copiar) echo "Copia de seguridad" ;;            desplegar) echo "Desplegar ${2:-todos los proyectos}" ;;
    comprobar-copias) echo "Comprobar las copias" ;; reiniciar) echo "Reiniciar $2" ;;
    levantar) echo "Levantar los proyectos" ;;       a-casa) echo "Pasar los clientes a casa" ;;
    a-la-vm) echo "Volver a la VM" ;;                nuevo) echo "Proyecto nuevo: $2" ;;
    quitar) echo "Quitar $2" ;;                      editar) echo "Editar $2" ;;
    restaurar) echo "Restaurar $2" ;;                dns-corregir) echo "Corregir el DNS" ;;
    prueba-crear) echo "Prueba nueva: $2" ;;         prueba-encender) echo "Encender la prueba de $2" ;;
    prueba-apagar) echo "Apagar la prueba de $2" ;;  prueba-actualizar) echo "Actualizar la prueba de $2" ;;
    prueba-datos) echo "Datos de la prueba de $2" ;; prueba-editar) echo "Editar la prueba de $2" ;;
    prueba-quitar) echo "Quitar la prueba de $2" ;;
    *) return 1 ;;
  esac
}

lanzar() {
  local t; t=$(titulo "$@") || { echo "error|acción desconocida"; return 1; }
  if corriendo; then echo "busy|$(cat "$T_NOMBRE" 2>/dev/null)"; return 0; fi
  echo "$t" > "$T_NOMBRE"
  setsid nohup "$YO" ejecutar "$@" </dev/null >"$T_LOG" 2>&1 &
  echo $! > "$T_PID"; echo "started|$t"
}

trabajo() {
  [[ -e $T_LOG ]] || { echo "@none"; return 0; }
  if corriendo; then echo "@running|$(cat "$T_NOMBRE")"; else echo "@done|$(cat "$T_NOMBRE" 2>/dev/null)"; fi
  tail -n 400 "$T_LOG"
}

nombre_valido() {
  [[ $1 =~ ^[a-z][a-z0-9-]{1,30}$ ]] || { echo "Nombre no válido (minúsculas, números y guiones; empieza por letra)"; return 1; }
  [[ $1 != proxy && $1 != *.quitado* ]] || { echo "Ese nombre está reservado"; return 1; }
  local m; for m in "${PROYECTOS[@]}"; do
    [[ $m == "$1" ]] && { echo "Ya existe un proyecto '$1'"; return 1; }
    # las carpetas de datos <nombre>-* se tratan como del proyecto <nombre>: los nombres no pueden pisarse
    [[ $1 == "$m"-* || $m == "$1"-* ]] && { echo "El nombre choca con '$m' (uno empieza por el otro más un guion)"; return 1; }
  done; return 0
}

nuevo() {  # nombre repo tipo puerto datos ruta "dominios"
  local n=$1 repo=$2 tipo=$3 puerto=$4 datos=$5 ruta=$6 doms x; doms=$(echo "$7" | xargs)
  en_casa && { echo "Los clientes están en casa (relevo). Vuelve primero a la VM."; return 1; }
  nombre_valido "$n" || return 1
  [[ $repo =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || { echo "Repositorio no válido (usuario/repo)"; return 1; }
  [[ $tipo == docker || $tipo == web ]] || { echo "Tipo no válido"; return 1; }
  [[ $datos == si || $datos == no ]] || { echo "Datos debe ser si o no"; return 1; }
  [[ $puerto =~ ^[0-9]+$ ]] && (( puerto >= 1024 && puerto <= 65535 )) || { echo "Puerto no válido"; return 1; }
  x=$(dueno_puerto "$puerto") && { echo "El puerto $puerto ya lo usa: $x"; return 1; }
  [[ $ruta =~ ^/[A-Za-z0-9/_.-]*$ ]] || { echo "Ruta no válida"; return 1; }
  [[ -n $doms ]] || { echo "Falta al menos un dominio"; return 1; }
  local d m z zid hay
  for d in $doms; do
    [[ $d =~ ^([a-z0-9-]+\.)+[a-z]{2,}$ ]] || { echo "Dominio no válido: $d"; return 1; }
    x=$(dueno_dominio "$d") && { echo "El dominio $d ya lo usa: $x"; return 1; }
    z=$(zona_de "$d"); zid=$(zone_id "$z" 2>/dev/null) || { echo "El dominio $z no está en tu cuenta de Cloudflare. Añádelo allí primero (Add a domain) y cambia sus nameservers."; return 1; }
    hay=$(cf "$CF_API/zones/$zid/dns_records?name=$d" | py 'print(" ".join(r["type"] for r in d["result"] if r["type"] in ("A","AAAA","CNAME")))')
    [[ -z $hay ]] || { echo "$d ya tiene un registro DNS ($hay) en Cloudflare. Bórralo allí antes si de verdad es para este proyecto."; return 1; }
  done
  timeout 20 git ls-remote "$GIT_URL/$repo.git" refs/heads/main 2>/dev/null | grep -q . \
    || { echo "No encuentro la rama main de $GIT_URL/$repo (¿existe?, ¿es privado y este servidor no tiene acceso?)"; return 1; }

  local yml_nuevo=no; [[ -f $SERVICIOS_SRC/$n.yml ]] || yml_nuevo=si
  cp "$CONF" "$PANEL_DIR/proyectos.conf.anterior"
  printf '%-11s | %-24s | %-6s | %-6s | %-5s | %-6s | %s\n' "$n" "$repo" "$tipo" "$puerto" "$datos" "$ruta" "$doms" >> "$CONF"
  log "Panel: alta de $n ($repo, $tipo, puerto $puerto, datos $datos, $doms)"
  if "$CL_DIR/nuevo-proyecto.sh" "$n"; then return 0; fi

  if [[ -f $STATE_DIR/desplegado-$n ]]; then
    echo; echo "El proyecto está desplegado en la VM, pero algún paso posterior (DNS o proxy de casa) ha fallado."
    echo "Abre «Editar» en el proyecto y guarda, o repite: $CL_DIR/nuevo-proyecto.sh $n"
    return 1
  fi
  echo; echo "== El alta ha fallado antes de publicar nada: se deshace"
  sed -i "/^${n}[[:space:]]*|/d" "$CONF"
  if [[ $yml_nuevo == si && -f $SERVICIOS_SRC/$n.yml ]]; then mkdir -p "$SERVICIOS_SRC/.quitados"; mv "$SERVICIOS_SRC/$n.yml" "$SERVICIOS_SRC/.quitados/$n.yml.fallido-$(date +%F-%H%M)"; fi
  vm "cd $VM_DIR && docker compose rm -sf $n >/dev/null 2>&1; rm -rf proyectos/$n proyectos/.$n.anterior; true" || true
  ( cd "$CASA_DIR" && docker compose rm -sf "$n" >/dev/null 2>&1 ) || true
  rm -rf "${CASA_DIR:?}/proyectos/${n:?}"; rm -f "$STATE_DIR/fallido-$n"
  ( source "$CL_DIR/comun.sh"; sincronizar_config && dc_vm "up -d --no-build --remove-orphans" >/dev/null 2>&1 ) || echo "AVISO: no se pudo regenerar la configuración"
  log "Panel: alta de $n fallida y deshecha"
  return 1
}

dns_corregir() {
  local ip
  if [[ $(sitio) == casa ]]; then ip=$(home_ip) || { echo "No se pudo saber la IP de casa"; return 1; }; else ip=$VM_IP; fi
  echo "Poniendo los dominios de clientes en $ip (nube naranja)"
  clients_to "$ip" && echo "Hecho."
}

reiniciar() {
  local n=$1; [[ $n == proxy ]] || existe_proyecto "$n" || { echo "No existe '$n'"; return 1; }
  log "Panel: reiniciando $n ($(sitio))"
  if [[ $(sitio) == casa ]]; then dc_casa restart "$n"; else dc_vm "restart $n"; fi || return 1
  [[ $n == proxy ]] && return 0
  local code; code=$(check_en "$(sitio)" "$n") && echo "$n responde (HTTP $code)" || { echo "$n NO responde (HTTP $code)"; return 1; }
}

ejecutar() {
  local a=$1; shift; local rc=0
  echo "== $(titulo "$a" "$@") · $(date '+%F %T')"; echo
  case $a in
    copiar)           "$CL_DIR/copia-vm.sh" ;;
    desplegar)        "$CL_DIR/actualizar.sh" "$@" ;;
    comprobar-copias) restic check && touch "$PANEL_DIR/copias-comprobadas" ;;
    reiniciar)        reiniciar "$1" ;;
    levantar)         dc_vm "up -d --no-build" && dc_vm "ps --format '{{.Name}} {{.Status}}'" ;;
    a-casa)           "$CL_DIR/a-casa.sh" ;;
    a-la-vm)          "$CL_DIR/a-la-vm.sh" ;;
    nuevo)            nuevo "$@" ;;
    quitar)           CONFIRMA="$1" "$CL_DIR/quitar-proyecto.sh" "$1" ;;
    editar)           "$CL_DIR/editar-proyecto.sh" "$@" ;;
    restaurar)        "$CL_DIR/restaurar.sh" "$@" ;;
    dns-corregir)     dns_corregir ;;
    prueba-*)         "$CL_DIR/pruebas.sh" "${a#prueba-}" "$@" ;;
    *) echo "acción desconocida: $a"; false ;;
  esac || rc=$?
  echo; echo "@rc $rc"
}

cmd=${1:-}; shift || true
case $cmd in
  estado|dns|copias|versiones|sucesos|crons|logs|trabajo|lanzar|ejecutar) "$cmd" "$@" ;;
  pruebas) "$CL_DIR/pruebas.sh" estado ;; ramas) "$CL_DIR/pruebas.sh" ramas "$@" ;; logs-prueba) "$CL_DIR/pruebas.sh" logs "$@" ;; npm-cred) "$CL_DIR/pruebas.sh" npm-cred ;;
  cron-pausar) cron_pausar "$@" ;; cron-reanudar) cron_reanudar "$@" ;; cron-hora) cron_hora "$@" ;;
  *) sed -n '2,7p' "$0"; exit 1 ;;
esac
