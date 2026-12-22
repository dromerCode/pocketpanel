#!/usr/bin/env bash
# Da de alta un proyecto nuevo que ya está escrito en proyectos.conf.
# Uso: nuevo-proyecto.sh <nombre>
#
# Hace: clona el repo, crea servicios/<nombre>.yml (si no existe) a partir de una plantilla, certificados de origen
# de Cloudflare para dominios nuevos (VM y casa), lo despliega en la VM, crea el DNS y, si hay credenciales de
# Nginx Proxy Manager en ~/.config/npm-cred (correo y contraseña, una por línea), el proxy de casa para los relevos.
set -euo pipefail
source "$(dirname "$0")/comun.sh"

n=${1:-}; [[ -n $n ]] || { echo "Uso: $0 <nombre>   (primero añade su línea a proyectos.conf)"; exit 1; }
existe_proyecto "$n" || { echo "'$n' no está en proyectos.conf"; exit 1; }
tipo=${P_TIPO[$n]}; puerto=${P_PUERTO[$n]}; repo=${P_REPO[$n]}
[[ $tipo == docker || $tipo == web ]] || { echo "tipo debe ser docker o web"; exit 1; }
[[ ${P_DATOS[$n]} == si || ${P_DATOS[$n]} == no ]] || { echo "datos debe ser si o no"; exit 1; }
for m in "${PROYECTOS[@]}"; do [[ $m != "$n" && ${P_PUERTO[$m]} == "$puerto" ]] && { echo "El puerto $puerto ya lo usa $m"; exit 1; }; done
ss -ltn | grep -q ":$puerto " && { echo "El puerto $puerto ya está ocupado en este servidor (ss -ltn)"; exit 1; }

echo "== Comprobando dominios en Cloudflare"
for d in ${P_DOM[$n]}; do
  z=$(zona_de "$d")
  zone_id "$z" >/dev/null 2>&1 || { echo "El dominio $z no está en tu cuenta de Cloudflare. Añádelo allí primero (Add a domain) y cambia sus nameservers."; exit 1; }
  echo "  $d (zona $z) ok"
done

echo "== Clonando $repo"
dir="$CASA_DIR/proyectos/$n"
[[ -d $dir/.git ]] || git clone -q "$GIT_URL/$repo.git" "$dir"
git -C "$dir" fetch -q origin main && git -C "$dir" reset -q --hard origin/main

yml="$SERVICIOS_SRC/$n.yml"
if [[ ! -f $yml ]]; then
  echo "== Creando servicios/$n.yml (plantilla; revísalo si el proyecto necesita algo especial)"
  if [[ $tipo == docker ]]; then
    [[ -f $dir/Dockerfile ]] || { echo "No hay Dockerfile en la raíz del repo. Crea servicios/$n.yml a mano (mira ejemplos/servicio-docker.yml)."; exit 1; }
    interno=$(grep -iEo '^EXPOSE[[:space:]]+[0-9]+' "$dir/Dockerfile" | awk '{print $2}' | head -1); interno=${interno:-8080}
    touch "$ENV_SRC/$n.env"; chmod 600 "$ENV_SRC/$n.env"
    {
      echo "  $n:"
      echo "    build: ./proyectos/$n"
      echo "    image: clientes-$n:local"
      echo "    container_name: $n"
      echo "    restart: unless-stopped"
      echo "    ports: [\"@BIND@:$puerto:$interno\"]"
      echo "    env_file: ./env/$n.env"
      echo "    security_opt: [no-new-privileges:true]"
      echo "    mem_limit: 256m"
      echo "    cpus: 0.5"
      echo "    logging: {driver: json-file, options: {max-size: 10m, max-file: \"3\"}}"
      if [[ ${P_DATOS[$n]} == si ]]; then
        echo "    volumes:"
        echo "      - ./data/$n:/data"
      fi
    } > "$yml"
    echo "  Puerto interno del contenedor: $interno (del EXPOSE del Dockerfile). Variables: $ENV_SRC/$n.env"
  else
    conf=_web.nginx.conf; [[ -f $SERVICIOS_SRC/$n.nginx.conf ]] && conf=$n.nginx.conf
    cat > "$yml" <<EOF
  $n:
    image: nginx:1.29-alpine
    container_name: $n
    restart: unless-stopped
    ports: ["@BIND@:$puerto:80"]
    mem_limit: 64m
    logging: {driver: json-file, options: {max-size: 10m, max-file: "3"}}
    volumes:
      - ./proyectos/$n:/usr/share/nginx/html:ro
      - ./servicios/$conf:/etc/nginx/conf.d/default.conf:ro
EOF
  fi
fi

echo "== Certificados"
for z in $(for d in ${P_DOM[$n]}; do zona_de "$d"; done | sort -u); do
  if vm "test -s $VM_DIR/proxy/certs/$z.pem"; then echo "  VM: $z ya tiene certificado"; else cert_origen "$z" vm; echo "  VM: certificado creado para $z"; fi
  if [[ -s $ORIGIN_CERTS/$z.pem ]]; then echo "  casa: $z ya tiene certificado"; else cert_origen "$z" casa; echo "  casa: certificado creado para $z"; fi
done

echo "== Configuración y carpetas"
sincronizar_config
if [[ ${P_DATOS[$n]} == si ]]; then
  vm "sudo install -d -o ${DATA_OWNER%%:*} -g ${DATA_OWNER#*:} $VM_DIR/data/$n"
  mkdir -p "$CASA_DIR/data/$n"
fi

echo "== Desplegando en la VM (puede tardar unos minutos si hay que compilar)"
rm -f "$STATE_DIR/desplegado-$n" "$STATE_DIR/fallido-$n"
if ! "$(dirname "$0")/actualizar.sh" "$n"; then
  echo "El despliegue ha fallado; mira: tail -50 $LOG"; exit 1
fi

echo "== DNS -> VM"
dns_proyecto "$n" "$VM_IP"

echo "== Proxy de casa (Nginx Proxy Manager) para los relevos"
if [[ -s $NPM_CRED ]]; then
  python3 "$CL_DIR/npm-proxy.py" "$n" "$puerto" "$CASA_LAN_IP" "$ORIGIN_CERTS" ${P_DOM[$n]}
else
  echo "  No hay ~/.config/npm-cred. Créalo en NPM a mano (o guarda las credenciales y vuelve a ejecutar este script):"
  echo "   - Proxy host: ${P_DOM[$n]} -> http://$CASA_LAN_IP:$puerto, websockets y Force SSL"
  echo "   - SSL: certificado personalizado de $ORIGIN_CERTS/<zona>.pem/.key"
  echo "   - Advanced: real_ip_header CF-Connecting-IP;"
fi

avisar "✅ Proyecto nuevo $n en marcha: ${P_DOM[$n]}"
echo "Listo. Se publica solo cada noche desde main, se copia y se vigila como los demás."
