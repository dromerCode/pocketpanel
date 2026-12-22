#!/usr/bin/env bash
# Da de baja un proyecto: lo para y lo quita de la VM y de casa, borra sus registros DNS,
# quita su línea de proyectos.conf y archiva su servicio. Los DATOS NO se borran: se apartan.
# Uso: quitar-proyecto.sh <nombre>
set -euo pipefail
source "$(dirname "$0")/comun.sh"

n=${1:-}; [[ -n $n ]] || { echo "Uso: $0 <nombre>"; exit 1; }
existe_proyecto "$n" || { echo "'$n' no está en proyectos.conf"; exit 1; }
en_casa && { echo "Los clientes están en casa (relevo). Vuelve primero a la VM con a-la-vm.sh"; exit 1; }

echo "Se va a quitar '$n' (${P_DOM[$n]}). Sus datos se apartan, no se borran."
ok=${CONFIRMA:-}   # el panel web lo pasa ya confirmado
[[ -n $ok ]] || read -rp "Escribe el nombre del proyecto para confirmar: " ok
[[ $ok == "$n" ]] || { echo "Cancelado"; exit 1; }
mant_on; trap mant_off EXIT
fecha=$(date +%F); dominios=${P_DOM[$n]}

log "=== Quitando $n ==="
dc_vm "rm -sf $n" >/dev/null 2>&1 || true
dc_casa rm -sf "$n" >/dev/null 2>&1 || true

# Datos y código apartados (no se borran)
vm "cd $VM_DIR && for d in data/$n data/$n-*; do [ -e \$d ] && sudo mv \$d \$d.quitado-$fecha; done; rm -rf proyectos/$n proyectos/.$n.anterior; true"
for d in "$CASA_DIR/data/$n" "$CASA_DIR"/data/"$n"-*; do [[ -e $d ]] && mv "$d" "$d.quitado-$fecha"; done
rm -rf "${CASA_DIR:?}/proyectos/${n:?}"

# DNS
for d in ${P_DOM[$n]}; do
  zid=$(zone_id "$(zona_de "$d")")
  for id in $(cf "$CF_API/zones/$zid/dns_records?type=A&name=$d" | py 'print(" ".join(r["id"] for r in d["result"]))'); do
    cf -X DELETE "$CF_API/zones/$zid/dns_records/$id" >/dev/null && log "DNS $d borrado"
  done
done

# Configuración
mkdir -p "$SERVICIOS_SRC/.quitados"
[[ -f $SERVICIOS_SRC/$n.yml ]] && mv "$SERVICIOS_SRC/$n.yml" "$SERVICIOS_SRC/.quitados/$n.yml.$fecha"
sed -i "/^${n}[[:space:]]*|/d" "$CONF"
rm -f "$STATE_DIR/desplegado-$n" "$STATE_DIR/fallido-$n"
source "$(dirname "$0")/comun.sh"     # recargar proyectos.conf sin el proyecto
sincronizar_config
dc_vm "up -d --no-build --remove-orphans" >/dev/null 2>&1

avisar "🗑️ Proyecto $n quitado ($dominios)"
echo "Hecho. Datos apartados como data/$n.quitado-$fecha (VM y casa)."
if [[ -s $NPM_CRED ]]; then
  python3 "$CL_DIR/npm-proxy.py" "$n" 0 "$CASA_LAN_IP" "$ORIGIN_CERTS" --antes "$dominios" || echo "No se pudo quitar su proxy de Nginx Proxy Manager; bórralo allí a mano."
else
  echo "Si tenía proxy en Nginx Proxy Manager de casa, bórralo allí a mano."
fi
