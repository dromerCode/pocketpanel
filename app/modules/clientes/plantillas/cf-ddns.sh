#!/usr/bin/env bash
# DDNS con Cloudflare. Cron cada 5 minutos.
# - Siempre: los registros de HOME_RECORDS (clientes.conf; nube gris) con la IP de casa.
# - Pruebas (proyectos en desarrollo en casa): nube naranja con la IP de casa.
# - Dominios de clientes: SOLO si están servidos desde casa (TXT $FLAG_NAME = "on").
#   Normalmente apuntan a la VM y este script no los toca.
# Uso: cf-ddns.sh | cf-ddns.sh --status
set -euo pipefail
source "$(dirname "$0")/comun.sh"

touch "$STATE_DIR/latido-ddns"
IP=$(home_ip) || { log "cf-ddns: no se pudo obtener la IP pública"; exit 1; }
if en_casa; then FLAG=on; else FLAG=no; fi

if [[ ${1:-} == --status ]]; then
  echo "IP de casa: $IP   clientes en casa (failover): $FLAG"
  for e in "${HOME_RECORDS[@]}" "${CLIENT_RECORDS[@]}" "${PRUEBA_RECORDS[@]}"; do IFS='|' read -r name zone <<<"$e"
    cf "$CF_API/zones/$(zone_id $zone)/dns_records?name=$name" | py '
for r in d["result"]:
    if r["type"] in ("A","CNAME"): print("  %-24s %-5s %-16s %s" % (r["name"], r["type"], r["content"], "naranja" if r["proxied"] else "gris"))'
  done; exit 0
fi

for e in "${HOME_RECORDS[@]}"; do IFS='|' read -r name zone <<<"$e"
  zid=$(zone_id "$zone")
  rec=$(cf "$CF_API/zones/$zid/dns_records?type=A&name=$name" | py 'r=d["result"]; print("%s %s" % (r[0]["id"], r[0]["content"]) if r else "")')
  if [[ -n $rec && ${rec#* } != "$IP" ]]; then
    cf -X PATCH --data "{\"content\":\"$IP\"}" "$CF_API/zones/$zid/dns_records/${rec%% *}" >/dev/null
    log "cf-ddns: $name ${rec#* } -> $IP"
  fi
done

# Pruebas (proyectos en desarrollo en casa): nube naranja con la IP de casa
for e in "${PRUEBA_RECORDS[@]}"; do dns_set_a "${e%|*}" "${e#*|}" "$IP" || true; done

[[ $FLAG == on ]] && clients_to "$IP"
exit 0
