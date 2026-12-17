#!/usr/bin/env bash
# Cron cada 5 min: comprueba la VM.
# - VM entera caída (sin SSH o ningún proyecto responde) 3 veces seguidas (15 min) -> pasa los clientes a casa.
# - Solo algún proyecto caído -> intenta levantarlo en la VM y avisa (no se pasa a casa por un solo proyecto:
#   eso devolvería TODOS los datos a la copia de anoche).
set -uo pipefail
source "$(dirname "$0")/comun.sh"
FAILS="$STATE_DIR/fallos"
PARCIAL="$STATE_DIR/parcial"
touch "$STATE_DIR/latido-vigilancia"

en_casa; case $? in 0|2) exit 0 ;; esac                  # ya en casa, o Cloudflare no responde: no hacer nada
en_mant && exit 0                                         # copia o despliegue en curso
home_ip >/dev/null || exit 0                              # sin internet en casa: no se puede saber nada

URLS=(); for n in "${PROYECTOS[@]}"; do URLS+=("$(url_check "$n")"); done
res=$(vm "for u in ${URLS[*]}; do h=\${u%%/*}
           curl -sk -o /dev/null -A 'Mozilla/5.0 vigilancia' --max-time 10 -w '%{http_code} ' --resolve \$h:443:127.0.0.1 https://\$u; done" 2>/dev/null)
read -ra codes <<<"$res"
ok=0; malos=()
for i in "${!PROYECTOS[@]}"; do
  if [[ ${codes[$i]:-000} =~ ^(200|30[12])$ ]]; then ok=$((ok+1)); else malos+=("${PROYECTOS[$i]}=${codes[$i]:-000}"); fi
done
n=$(cat "$FAILS" 2>/dev/null || echo 0)

if (( ok == ${#PROYECTOS[@]} )); then
  (( n > 0 )) && log "VM recuperada tras $n fallo(s)"
  [[ -f $PARCIAL ]] && { avisar "✅ VM: todos los proyectos responden de nuevo"; rm -f "$PARCIAL"; }
  echo 0 > "$FAILS"; exit 0
fi

if (( ok > 0 )); then
  # La VM está viva pero algún proyecto no responde: intentar levantarlo, avisar una sola vez
  echo 0 > "$FAILS"
  log "VM: proyectos sin responder: ${malos[*]}; intentando levantarlos"
  dc_vm "up -d --no-build" >/dev/null 2>&1 || true
  [[ -f $PARCIAL ]] || avisar "⚠️ VM: no responden ${malos[*]}. Intentando levantarlos; NO se pasa a casa por esto."
  touch "$PARCIAL"; exit 0
fi

n=$((n+1)); echo $n > "$FAILS"
log "VM no responde ($n/3): '${res:-sin conexión}'"
(( n == 1 )) && avisar "La VM no responde (${res:-sin conexión}). Si sigue así 15 min, se pasa a casa."
if (( n >= 3 )); then
  echo 0 > "$FAILS"
  "$(dirname "$0")/a-casa.sh"
fi
