#!/usr/bin/env bash
# Cada noche, después de la copia: publica en la VM lo que haya nuevo en la rama main de GitHub (proyectos.conf).
# Si una versión nueva no se puede construir o no responde, vuelve sola a la anterior (código y datos) y avisa.
# También deja la misma versión preparada en casa (sin arrancar) para un posible relevo.
# Uso: actualizar.sh            -> todos los proyectos
#      actualizar.sh <nombre>   -> solo uno (también sirve para forzar un reintento)
set -uo pipefail
source "$(dirname "$0")/comun.sh"
if [[ -n ${1:-} ]]; then
  existe_proyecto "$1" || { echo "No existe '$1' en proyectos.conf"; exit 1; }
  FORZAR=1   # con un proyecto concreto se reintenta aunque ese commit fallara antes
fi

en_casa; case $? in
  0) log "Actualizar: los clientes están en casa; no se despliega"; exit 0 ;;
  2) log "Actualizar: Cloudflare no responde; no se despliega"; exit 1 ;;
esac
mant_on; trap mant_off EXIT

copia_reciente() {  # la copia de la VM tiene menos de 30 min (si no, se hace una antes de tocar datos)
  local f="$BACKUP_DIR/FECHA"
  [[ -f $f ]] && (( $(date +%s) - $(date -d "$(cat "$f")" +%s) < 1800 ))
}

sincronizar_config || { avisar "❌ Actualizar: la configuración generada no es válida (proyectos.conf / servicios); no se despliega"; exit 1; }

desplegar() {  # nombre
  local n=$1 dir="$CASA_DIR/proyectos/$1" repo=${P_REPO[$1]}
  [[ -d $dir/.git ]] || git clone -q "$GIT_URL/$repo.git" "$dir" || { avisar "❌ $n: no se pudo clonar $repo"; return 1; }
  git -C "$dir" fetch -q origin main && git -C "$dir" reset -q --hard origin/main && git -C "$dir" clean -qfdx \
    || { avisar "❌ $n: no se pudo descargar $repo de GitHub"; return 1; }

  local nuevo hecho fallido msg
  nuevo=$(git -C "$dir" rev-parse --short HEAD)
  hecho=$(cat "$STATE_DIR/desplegado-$n" 2>/dev/null || true)
  fallido=$(cat "$STATE_DIR/fallido-$n" 2>/dev/null || true)
  [[ $nuevo == "$hecho" ]] && return 0
  if [[ $nuevo == "$fallido" && ${FORZAR:-} != 1 ]]; then log "$n: $nuevo ya falló antes; se espera a un commit nuevo"; return 0; fi
  msg=$(git -C "$dir" log -1 --format=%s)
  log "$n: desplegando $nuevo ($msg), antes ${hecho:-?}"

  if [[ ${P_DATOS[$n]} == si ]]; then
    copia_reciente || "$(dirname "$0")/copia-vm.sh" || { avisar "❌ $n: no se pudo hacer la copia previa; no se despliega"; return 1; }
  fi

  # Guardar la versión actual (código e imagen) para poder volver atrás
  local img="clientes-$n:local"   # nombre de imagen de los proyectos docker (ver servicios/<nombre>.yml)
  vm "cd $VM_DIR/proyectos && rm -rf .$n.anterior && { [ -d $n ] && cp -a $n .$n.anterior || true; }"
  [[ ${P_TIPO[$n]} == docker ]] && vm "docker image inspect $img >/dev/null 2>&1 && docker tag $img $img-anterior || true"
  subir_codigo "$n"

  if [[ ${P_TIPO[$n]} == docker ]] && ! dc_vm "build -q $n" >>"$LOG" 2>&1; then
    # la construcción ha fallado: la versión anterior sigue funcionando; se deja también el código como estaba
    vm "cd $VM_DIR/proyectos && [ -d .$n.anterior ] && rm -rf $n && mv .$n.anterior $n || true"
    echo "$nuevo" > "$STATE_DIR/fallido-$n"
    avisar "❌ $n: el commit $nuevo ($msg) NO compila; sigue la versión ${hecho:-anterior} (detalles en el log)"
    return 1
  fi
  dc_vm "up -d --no-build $n" >/dev/null 2>&1

  local code
  if ! code=$(check_en vm "$n"); then
    log "$n: $nuevo NO responde (HTTP $code); volviendo a la versión anterior"
    dc_vm "stop $n" >/dev/null 2>&1
    vm "cd $VM_DIR/proyectos && [ -d .$n.anterior ] && rm -rf $n && mv .$n.anterior $n || true"
    [[ ${P_TIPO[$n]} == docker ]] && vm "docker image inspect $img-anterior >/dev/null 2>&1 && docker tag $img-anterior $img || true"
    if [[ ${P_DATOS[$n]} == si ]]; then
      # los datos de antes del despliegue, por si la versión nueva ya los había convertido
      local dirs; dirs=$(cd "$BACKUP_DIR/data" && ls -d "$n" "$n"-* 2>/dev/null | tr "\n" " " || true)
      ( cd "$BACKUP_DIR/data" && tar c $dirs ) | vm "cd $VM_DIR/data && for d in $dirs; do sudo rm -rf \$d; done && sudo tar x && for d in $dirs; do sudo chown -R $DATA_OWNER \$d; done"
    fi
    dc_vm "up -d --no-build $n" >/dev/null 2>&1
    echo "$nuevo" > "$STATE_DIR/fallido-$n"
    local tras; tras=$(check_en vm "$n") || true
    avisar "❌ $n: el commit $nuevo ($msg) falló (HTTP $code). Se ha vuelto a la versión anterior (${hecho:-?}); ahora responde HTTP $tras"
    return 1
  fi

  # Misma versión preparada en casa, sin arrancar (el código de casa ya es esta copia de main)
  if [[ ${P_TIPO[$n]} == docker ]]; then
    { dc_casa build -q "$n" && dc_casa up --no-start "$n"; } >>"$LOG" 2>&1 \
      || avisar "⚠️ $n: desplegado en la VM, pero no se pudo preparar la versión de casa (detalles en el log)"
  else
    dc_casa up --no-start "$n" >>"$LOG" 2>&1 || true
  fi
  echo "$nuevo" > "$STATE_DIR/desplegado-$n"; rm -f "$STATE_DIR/fallido-$n"
  avisar "✅ $n: desplegado $nuevo ($msg)"
}

errores=0
for n in "${PROYECTOS[@]}"; do
  [[ -n ${1:-} && $1 != "$n" ]] && continue
  desplegar "$n" || errores=$((errores+1))
done
# Limpieza: imágenes sin usar y caché de compilación de más de una semana
vm "docker image prune -f; docker builder prune -f --filter until=168h" >/dev/null 2>&1
docker image prune -f >/dev/null 2>&1; docker builder prune -f --filter until=168h >/dev/null 2>&1
[[ -z ${1:-} ]] && echo "$errores" > "$STATE_DIR/latido-despliegue"
exit $errores
