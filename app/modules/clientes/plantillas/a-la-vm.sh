#!/usr/bin/env bash
# Pasa los clientes de casa a la VM (vuelta tras un fallo de la VM). Se ejecuta A MANO.
# Para cada proyecto: (si tiene datos) para en casa -> copia datos a la VM -> arranca en la VM -> comprueba -> DNS a la VM.
# Si un proyecto no arranca bien en la VM, se vuelve a arrancar en casa y el script se detiene (sin perder datos).
set -euo pipefail
source "$(dirname "$0")/comun.sh"
mant_on; trap mant_off EXIT

log "=== Pasando clientes a la VM ==="
vm "docker ps -q >/dev/null" || { log "ERROR: no se puede entrar en la VM"; exit 1; }

# Configuración y código de main al día en la VM
sincronizar_config
for n in "${PROYECTOS[@]}"; do subir_codigo "$n"; done
dc_vm "build -q" >/dev/null 2>&1 || { avisar "❌ a-la-vm: no se pudo construir en la VM; los clientes siguen en casa"; exit 1; }
dc_vm "up -d proxy" >/dev/null 2>&1

for n in "${PROYECTOS[@]}"; do
  if [[ ${P_DATOS[$n]} == si ]]; then
    log "$n: parando en casa y copiando sus datos a la VM"
    dc_casa stop -t 20 "$n" >/dev/null 2>&1 || true
    # data/<n> y carpetas extra del mismo proyecto (p. ej. <nombre>-backups)
    dirs=$(cd "$CASA_DIR/data" && ls -d "$n" "$n"-* 2>/dev/null | tr "\n" " " || true)
    if ! ( cd "$CASA_DIR/data" && tar c $dirs ) | vm "set -e; cd $VM_DIR; docker compose stop $n >/dev/null 2>&1 || true
           cd data; for d in $dirs; do sudo rm -rf \$d; done; sudo tar x; for d in $dirs; do sudo chown -R $DATA_OWNER \$d; done"; then
      dc_casa start "$n" >/dev/null
      avisar "❌ a-la-vm: no se pudieron copiar los datos de $n; sigue en casa. Los clientes siguen en casa."; exit 1
    fi
  fi
  dc_vm "up -d --no-build $n" >/dev/null 2>&1
  if ! code=$(check_en vm "$n"); then
    [[ ${P_DATOS[$n]} == si ]] && dc_casa start "$n" >/dev/null
    avisar "❌ a-la-vm: $n no arranca bien en la VM (HTTP $code); sigue en casa. Los clientes siguen en casa."
    exit 1
  fi
  dns_proyecto "$n" "$VM_IP"
  log "$n: servido desde la VM"
done

clients_to "$VM_IP"   # repaso de todos
flag_off
rm -f "$EN_CASA_FILE" "$STATE_DIR/fallos" "$STATE_DIR/parcial"
dc_casa stop >/dev/null 2>&1 || true
log "Proyectos de casa parados"

dc_vm "ps --format '{{.Name}} {{.Status}}'" | tee -a "$LOG"
avisar "☁️ Clientes servidos desde la VM"
