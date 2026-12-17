#!/usr/bin/env bash
# Pasa los clientes de la VM a casa con la última copia descargada.
# Lo lanza vigilar-vm.sh tras 15 min con la VM caída, o a mano.
# Uso: a-casa.sh [--forzar]   (--forzar: aunque ya conste que están en casa; SOBRESCRIBE los datos de casa con la copia)
set -euo pipefail
source "$(dirname "$0")/comun.sh"

if [[ ${1:-} != --forzar ]] && en_casa; then
  log "a-casa: los clientes ya están en casa; no se hace nada (usa --forzar si de verdad quieres restaurar la copia)"; exit 0
fi

log "=== Pasando clientes a CASA ==="
[[ -f $BACKUP_DIR/FECHA ]] || { avisar "ERROR: no hay copia en $BACKUP_DIR; no se puede pasar a casa"; exit 1; }
IP=$(home_ip) || { avisar "ERROR: casa sin internet, no se pasa a casa"; exit 1; }
FECHA=$(cat "$BACKUP_DIR/FECHA")

# Datos: los de la última copia (toda la carpeta data, incluidas carpetas extra como <nombre>-backups)
dc_casa stop >/dev/null 2>&1 || true
log "Restaurando datos de la copia del $FECHA"
rsync -a --delete "$BACKUP_DIR/data/" "$CASA_DIR/data/"

dc_casa up -d --no-build
sleep 3
for n in "${PROYECTOS[@]}"; do
  code=$(check_en casa "$n") || log "AVISO: $n no responde en casa (HTTP $code)"
done

# Marca local primero: desde aquí nada vuelve a restaurar la copia encima de los datos de casa
date '+%F %T' > "$EN_CASA_FILE"
flag_on                 # cf-ddns.sh mantiene ahora los dominios de clientes con la IP de casa
clients_to "$IP"
avisar "🏠 La VM no responde: clientes servidos desde CASA (datos del $FECHA). Para volver: $CL_DIR/a-la-vm.sh"
