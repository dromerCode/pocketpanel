# Despliegue de Dominios y Webs

Lista para una futura publicación autorizada. Los comandos presuponen el directorio
de la instalación y el servicio `pocketpanel` de `docker-compose.yml`.

## 1. Revisar antes de fusionar

- [ ] Comparar la rama candidata completa con la principal actual mediante
  `git diff --stat <principal>...<candidata>` y revisar el diff completo.
  La propuesta incluye Dominios (API, vista y comprobaciones), el cliente NPM
  compartido con Archivos y Clientes, Conexiones, las fichas del panel, Webs
  en Estado, configuración, documentación y pruebas.
- [ ] Resolver y registrar las tres decisiones abiertas antes de aprobar la versión.
  Opciones y recomendación en [decisiones-dominios.md](decisiones-dominios.md).
  - ¿Cómo se migran las webs de `sites` y sus avisos push? La rama retira ese módulo.
    Al arrancar, si existe configuración antigua y falta `data/webs.json`, intenta
    importar las URL y ajustes. Esto ocurre incluso con Dominios desactivado.
  - ¿Puede renovar certificados una clave de agente con escritura en Dominios?
    Actualmente sí.
  - ¿Debe bastar la coincidencia del puerto de destino para proteger un host?
    Actualmente basta, además de la protección por nombres de `PANEL_ALLOWED_HOSTS`.
- [ ] Leer [cambios-modulos.md](cambios-modulos.md): qué módulos desaparecen o cambian de sitio y qué configuración
  queda sin uso. Mirar en `config.yml` de qué versión se parte y anotarlo: cambia lo que hay que revisar y cómo se vuelve atrás.
- [ ] Quitar de `sites` las webs que ya no existan. Si no, se copian a Webs y avisan de caída tras cada arranque.
- [ ] Incorporar las decisiones y probar la integración en un entorno aislado con
  datos ficticios. Ejecutar `python -m pytest -q -rs` con Node, Playwright, Chromium
  y SQLite disponibles. Revisar omisiones y fallos antes de fusionar.
- [ ] Fusionar únicamente la revisión aprobada. Registrar el commit resultante y
  volver a verificarlo antes de llevarlo a la instalación.

## 2. Preparar y actualizar

- [ ] Confirmar un acceso independiente del proxy. Anotar el commit anterior y
  el identificador de imagen con `docker inspect --format '{{.Image}}' pocketpanel`.
  Etiquetar esa imagen con `docker image tag <id-anterior> pocketpanel:antes-dominios`.
  Conservarla hasta cerrar la revisión.
- [ ] Acordar una ventana sin cambios. Obtener una copia consistente y privada de
  la configuración y los volúmenes persistentes del panel, y una copia independiente
  de la base de datos y los certificados de NPM. Comprobar que se pueden restaurar.
  Comprobar que incluye `config.yml`, `actions.yml`, `.env` y toda la carpeta `data/`, con `secrets.json` y
  `layout.json`: el primer arranque convierte `config.yml` y cambia claves de sitio dentro de `secrets.json`.
  No adjuntar secretos, copias ni registros sin depurar al repositorio.
- [ ] Con el código del commit aprobado y la configuración local conservada, ejecutar
  `docker compose config --quiet` y después `docker compose build pocketpanel`.
- [ ] Ensayar la conversión con copias, sin red y sin tocar la instalación. Cualquier orden que cargue la configuración
  con la imagen nueva la convierte: no usar aquí `docker compose run`, que monta los archivos de verdad.

  ```sh
  (umask 077; mkdir ../ensayo-panel && cp -a config.yml data ../ensayo-panel/)
  docker run --rm --network none --user "$(id -u):$(id -g)" \
    -v "$PWD/../ensayo-panel/config.yml:/config/config.yml" -v "$PWD/../ensayo-panel/data:/data" \
    pocketpanel:local python -c '
  from app.config import settings as s
  from app.webs import load_webs, migrate_sites
  migrate_sites(s.data_dir, s.legacy_sites)
  w = load_webs(s.data_dir)
  print("Módulos:", *s.modules)
  print("Conectado:", *[k for k, v in s.connections.items() if v.get("url")])
  print("Buscar imágenes:", s.updates_at, "- webs:", len(w["extra"]), "- cada", w["interval"], "min - certificado:", w["cert_warn_days"], "días")'
  ```

  Comparar lo que imprime con la configuración actual. Un aviso (`WARNING`) dice qué no se ha podido convertir.
  Borrar `../ensayo-panel` al terminar: contiene claves.
- [ ] Si el ensayo cuadra, ejecutar `docker compose up -d --no-deps --no-build --force-recreate pocketpanel`.
  Si falla un paso, detener la actualización y comprobar qué versión sigue activa.

## 3. Verificar tras el arranque

- [ ] Revisar `docker compose ps pocketpanel` y los registros recientes en privado.
  Confirmar el inicio de sesión por la ruta habitual y por el acceso independiente.
- [ ] Comprobar Webs antes de activar Dominios. Comparar URL, intervalos, umbral
  de caducidad y avisos con lo aprobado. Revisar omisiones o duplicados.
- [ ] Si se partía de la versión antigua, probar qBittorrent, Sonarr, Radarr y ntfy en Ajustes generales → Conexiones,
  y revisar en Ajustes generales la hora de buscar imágenes y los avisos. Confirmar que las fichas que estaban a la
  vista siguen en Estado y que `config.yml.bak-conexiones` está en `data/`.
- [ ] Con la cuenta de NPM conectada, quitar con ✎ las webs extra que ya salgan de NPM.
- [ ] Activar Dominios desde Módulos si corresponde. Comprobar la cuenta en
  Ajustes generales → Conexiones. Confirmar que Archivos y Clientes siguen funcionando.
  Cambiar la dirección de NPM requiere volver a escribir la contraseña.
- [ ] Comparar los hosts, alias, certificados y usos con NPM. Revisar los controles
  protegidos y los permisos de agentes. Probar una comprobación individual y
  «Comprobar todos» con destinos conocidos. Confirmar que omite los apagados.
- [ ] Verificar a 390 px y con teclado. Reservar creación, edición, activación,
  borrado y renovación para el entorno de pruebas con recursos desechables.

### Conectar NPM sin avisos falsos

Al guardar la cuenta de NPM, Webs vigila todos sus dominios activos (los comodines no) y avisa tras dos fallos seguidos.

| Qué da el dominio | Qué hace Webs |
|---|---|
| 404 en la raíz, 401 o 403 | Cuenta como «responde» y enseña el código. Con ✎ → «Contar 401, 403 y 404 como caída» pasa a avisar, para todas las webs |
| Otro 4xx, 5xx, sin conexión o más de 10 s | Avisa. Si es lo normal en esa web, se silencia con 🔔 |
| Certificado con pocos días o caducado | Avisa una vez al día, aunque la web responda. También se silencia con 🔔 |

- [ ] Tras conectar la cuenta, pulsar ⟳ **una sola vez** y silenciar las webs en rojo que se esperen así: la segunda
  comprobación ya avisa. Un dominio que el panel no pueda resolver o alcanzar desde el servidor sale en rojo aunque
  funcione desde fuera.
- [ ] El silencio va con la dirección completa. Si un dominio de NPM pasa de `http` a `https` al ponerle certificado,
  cuenta como otra web: hay que silenciarla de nuevo.

## 4. Revertir si falla el acceso, la integridad o los permisos

- [ ] Suspender los cambios y detener el servicio con `docker compose stop pocketpanel`.
  Conservar el estado actual por separado para poder recuperar cambios posteriores.
- [ ] Recuperar el código y la configuración de la versión anterior. Comparar los
  datos persistentes con la copia previa y restaurar solo lo necesario con el panel
  detenido. Revisar especialmente `config.yml` y `data/webs.json`.
  Si se partía de la versión antigua, hay que restaurar `config.yml` y `data/secrets.json`: con el `config.yml`
  convertido no arranca, y sin el `secrets.json` anterior pierde las claves de las descargas. A falta de copia,
  `data/config.yml.bak-conexiones` es el `config.yml` anterior (no usar `.bak-telegram`) y las claves se escriben de nuevo.
  Si se partía de la reciente y se guardó algo en Dominios, quitar `modules.dominios` de `config.yml`.
- [ ] Ejecutar `docker image tag pocketpanel:antes-dominios pocketpanel:local` y
  `docker compose up -d --no-deps --no-build --force-recreate pocketpanel`.
  Verificar que el identificador coincide con el anterior.
- [ ] La reversión del panel deja intactos los cambios hechos en NPM.
  Reconciliar los hosts y certificados afectados con la copia independiente antes
  de reabrir el acceso. Volver a comprobar inicio de sesión, rutas, webs y avisos.
