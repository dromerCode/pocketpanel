#!/usr/bin/env bash
# Cron cada noche: descarga los datos de la VM a casa y guarda el historial con restic.
# Si los clientes están en casa (relevo), guarda en su lugar los datos de casa.
set -euo pipefail
source "$(dirname "$0")/comun.sh"
trap 'avisar "❌ ERROR en la copia nocturna (ver $LOG)"' ERR
mant_on; trap 'mant_off' EXIT

export RESTIC_REPOSITORY="$RESTIC_REPO" RESTIC_PASSWORD_FILE="$RESTIC_PASS"
restic cat config >/dev/null 2>&1 || restic init >/dev/null
historial() {  # carpeta etiqueta
  restic backup -q --tag "$2" "$1"
  restic forget -q --tag "$2" $RESTIC_KEEP --prune
}

if en_casa; then
  # Relevo activo: los datos buenos están en casa
  log "Copia: clientes en casa; guardando los datos de casa"
  historial "$CASA_DIR/data" casa
  log "Copia (casa): OK"; exit 0
fi

CON_DATOS=$(con_datos | tr '\n' ' ')
log "Copia: descargando datos de la VM"
rm -rf "$BACKUP_DIR.new"; mkdir -p "$BACKUP_DIR.new"
# Para unos segundos los proyectos con datos para que queden coherentes; pase lo que pase, se vuelven a arrancar
vm "cd $VM_DIR; trap 'docker compose start $CON_DATOS >/dev/null 2>&1' EXIT
    docker compose stop $CON_DATOS >/dev/null 2>&1
    sudo tar c data docker-compose.yml proxy servicios env" | tar x -C "$BACKUP_DIR.new"

# No sustituir una copia buena por una vacía o rota (p. ej. si la VM se ha recreado sin datos)
faltan=()
# (un proyecto nuevo puede tener la carpeta vacía; solo es un fallo si en la copia anterior había datos)
for n in $CON_DATOS; do
  if [[ -n $(ls -A "$BACKUP_DIR/data/$n" 2>/dev/null) && -z $(ls -A "$BACKUP_DIR.new/data/$n" 2>/dev/null) ]]; then faltan+=("data/$n"); fi
done
for z in $ZONAS; do [[ -s $BACKUP_DIR.new/proxy/certs/$z.key ]] || faltan+=("proxy/certs/$z.key"); done
[[ -s $BACKUP_DIR.new/docker-compose.yml ]] || faltan+=(docker-compose.yml)
if (( ${#faltan[@]} )); then
  avisar "❌ Copia: faltan ${faltan[*]} en la VM; se conserva la copia anterior ($(cat "$BACKUP_DIR/FECHA" 2>/dev/null))"
  rm -rf "$BACKUP_DIR.new"; exit 1
fi

date '+%F %T' > "$BACKUP_DIR.new/FECHA"
rm -rf "$BACKUP_DIR.old"; [[ -d $BACKUP_DIR ]] && mv "$BACKUP_DIR" "$BACKUP_DIR.old"
mv "$BACKUP_DIR.new" "$BACKUP_DIR"; rm -rf "$BACKUP_DIR.old"
historial "$BACKUP_DIR" vm
log "Copia: OK ($(du -sh "$BACKUP_DIR" | cut -f1))"

# Si Cloudflare cambia sus rangos de IP, el cortafuegos de la VM bloquearía parte de las visitas
# (solo si la VM solo admite a Cloudflare con reglas de iptables comentadas «cloudflare»: VIGILAR_IPS_CLOUDFLARE=si)
[[ $VIGILAR_IPS_CLOUDFLARE == si ]] || exit 0
cf_ips=$(curl -s --max-time 10 https://www.cloudflare.com/ips-v4 | tr -d '\r' | grep -E '^[0-9]' | sort)
vm_ips=$(vm "sudo iptables -S INPUT | grep cloudflare | awk '{print \$4}'" 2>/dev/null | sort)
if [[ -n $cf_ips && $cf_ips != "$vm_ips" ]]; then
  avisar "⚠️ Cloudflare ha cambiado sus rangos de IP; hay que actualizar el cortafuegos y nginx de la VM"
fi
