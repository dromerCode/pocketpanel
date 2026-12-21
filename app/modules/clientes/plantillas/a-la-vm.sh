#!/usr/bin/env bash
# Pasa los clientes de casa a la VM (vuelta tras un fallo de la VM). Se ejecuta A MANO.
# 1. Para cada proyecto: (si tiene datos) para en casa -> copia datos a la VM -> arranca en la VM -> comprueba.
# 2. Con todos bien en la VM: quita la marca de relevo y pasa el DNS.
# Hasta el paso 2 nadie entra en la VM: si algo falla, se arranca otra vez en casa todo lo parado y no se pierde nada.
set -euo pipefail
source "$(dirname "$0")/comun.sh"
mant_on; trap mant_off EXIT

parados=()   # los que se han parado en casa
seguir_en_casa() {  # por qué
  local m; for m in "${parados[@]}"; do dc_casa start "$m" >/dev/null 2>&1 || log "AVISO: $m no arranca en casa"; done
  avisar "❌ a-la-vm: $1. Los clientes siguen en casa."; exit 1
}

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
    parados+=("$n")
    dc_casa stop -t 20 "$n" >/dev/null 2>&1 || true
    # data/<n> y carpetas extra del mismo proyecto (p. ej. <nombre>-backups)
    dirs=$(cd "$CASA_DIR/data" && ls -d "$n" "$n"-* 2>/dev/null | tr "\n" " " || true)
    if ! ( cd "$CASA_DIR/data" && tar c $dirs ) | vm "set -e; cd $VM_DIR; docker compose stop $n >/dev/null 2>&1 || true
           cd data; for d in $dirs; do sudo rm -rf \$d; done; sudo tar x; for d in $dirs; do sudo chown -R $DATA_OWNER \$d; done"; then
      seguir_en_casa "no se pudieron copiar los datos de $n"
    fi
  fi
  dc_vm "up -d --no-build $n" >/dev/null 2>&1 || true
  code=$(check_en vm "$n") || seguir_en_casa "$n no arranca bien en la VM (HTTP $code)"
  log "$n: listo en la VM"
done

# La marca, antes que el DNS: con ella puesta, cf-ddns.sh devolvería los dominios a casa, donde ya están parados
flag_off || true
queda=$(flag_get) || seguir_en_casa "Cloudflare no responde"
[[ $queda != on ]] || seguir_en_casa "no se pudo quitar la marca de relevo en Cloudflare"
rm -f "$EN_CASA_FILE" "$STATE_DIR/fallos" "$STATE_DIR/parcial"
sin_dns=()
for n in "${PROYECTOS[@]}"; do
  for d in ${P_DOM[$n]}; do dns_set_a "$d" "$(zona_de "$d")" "$VM_IP" || sin_dns+=("$d"); done
done
if (( ${#sin_dns[@]} )); then
  avisar "❌ a-la-vm: los clientes ya están en la VM, pero no se pudo cambiar el DNS de ${sin_dns[*]}. Usa «Corregir el DNS» en el panel."
  exit 1
fi
dc_casa stop >/dev/null 2>&1 || true
log "Proyectos de casa parados"

dc_vm "ps --format '{{.Name}} {{.Status}}'" | tee -a "$LOG"
avisar "☁️ Clientes servidos desde la VM"
