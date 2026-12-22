#!/usr/bin/env bash
# Devuelve los datos de UN proyecto a como estaban en una copia del historial (restic).
# Antes guarda una copia de cómo están ahora, así que restaurar también se puede deshacer.
# Solo se cambia data/<nombre>; las carpetas extra (p. ej. <nombre>-backups) no se tocan.
# Uso: restaurar.sh <nombre> <id de la copia>      (los id salen de: restaurar.sh --lista)
set -euo pipefail
source "$(dirname "$0")/comun.sh"
export RESTIC_REPOSITORY="$RESTIC_REPO" RESTIC_PASSWORD_FILE="$RESTIC_PASS"

if [[ ${1:-} == --lista ]]; then restic snapshots --compact; exit 0; fi
n=${1:-}; snap=${2:-}
[[ -n $n && -n $snap ]] || { echo "Uso: $0 <nombre> <id de la copia>   |   $0 --lista"; exit 1; }
existe_proyecto "$n" || { echo "'$n' no está en proyectos.conf"; exit 1; }
[[ ${P_DATOS[$n]} == si ]] || { echo "'$n' no tiene datos que restaurar (datos=no)"; exit 1; }
[[ $snap =~ ^[0-9a-f]{8,64}$ ]] || { echo "Id de copia no válido: $snap"; exit 1; }

# Dónde están los datos dentro de esa copia (las copias 'vm' y 'casa' guardan carpetas distintas)
info=$(restic snapshots --json "$snap" | python3 -c '
import sys, json
d = json.load(sys.stdin)
if len(d) != 1: sys.exit(1)
print(d[0]["time"][:19].replace("T", " "), "|", d[0]["paths"][0], "|", ",".join(d[0].get("tags") or []))') \
  || { echo "No existe la copia $snap"; exit 1; }
cuando=$(echo "${info%%|*}" | xargs); resto=${info#*|}; raiz=$(echo "${resto%%|*}" | xargs); tags=$(echo "${resto#*|}" | xargs)
[[ $tags == *casa* ]] && origen="$raiz/$n" || origen="$raiz/data/$n"
cuando_local=$(date -d "$cuando UTC" '+%F %H:%M')

sitio=vm; en_casa && sitio=casa
log "=== Restaurando $n a la copia $snap ($cuando_local), servido desde $sitio ==="

TMP=$(mktemp -d "$STATE_DIR/restaurar.XXXXXX")
trap 'rm -rf "$TMP"; mant_off' EXIT
restic restore "$snap" --target "$TMP" --include "$origen" >/dev/null
src="$TMP$origen"
[[ -d $src && -n $(ls -A "$src") ]] || { log "ERROR: la copia $snap no tiene datos de $n; no se cambia nada"; exit 1; }

# Copia de cómo están ahora (también hace de marca de mantenimiento para la vigilancia)
mant_on
"$(dirname "$0")/copia-vm.sh" || { log "ERROR: no se pudo guardar el estado actual; no se restaura nada"; exit 1; }
mant_on

if [[ $sitio == vm ]]; then
  dc_vm "stop -t 20 $n" >/dev/null 2>&1 || true
  ( cd "$(dirname "$src")" && tar c "$n" ) | vm "set -e; cd $VM_DIR/data; sudo rm -rf $n; sudo tar x; sudo chown -R $DATA_OWNER $n"
  dc_vm "up -d --no-build $n" >/dev/null 2>&1
else
  dc_casa stop -t 20 "$n" >/dev/null 2>&1 || true
  rsync -a --delete "$src/" "$CASA_DIR/data/$n/"
  dc_casa up -d --no-build "$n" >/dev/null 2>&1
fi

if code=$(check_en "$sitio" "$n"); then
  avisar "⏪ $n: datos restaurados a la copia del $cuando_local (responde HTTP $code)"
else
  avisar "⚠️ $n: datos restaurados a la copia del $cuando_local, pero NO responde (HTTP $code). El estado anterior está en la copia más reciente del historial."
  exit 1
fi
