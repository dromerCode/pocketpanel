# Plantillas de los scripts de clientes

El módulo **Clientes** de PocketPanel no hace el trabajo por sí mismo: llama por SSH a `panel.sh` en el servidor y
muestra lo que imprime. Esta carpeta contiene `panel.sh` y el resto de scripts que hay detrás, en versión genérica,
para montar el mismo sistema en otro servidor y tener la lógica versionada.

Aquí no hay ninguna configuración real. Lo propio de cada instalación (IPs, dominios, carpetas, proyectos) va en
archivos que tú creas a partir de los `.example`, y los secretos van en archivos aparte que nunca entran en git.

## Cómo funciona

- **Producción: una VM** con Docker que sirve las webs de clientes detrás de su propio nginx (`proxy`). Los dominios
  pasan por Cloudflare (nube naranja), que hace el DNS y el SSL; entre Cloudflare y la VM se usan certificados de
  origen de Cloudflare.
- **Casa: este servidor**, de relevo. Cada noche descarga los datos de la VM, guarda el historial con restic y
  publica en la VM lo nuevo de la rama `main` de cada proyecto; si una versión falla, vuelve sola a la anterior.
- **Relevo:** cada 5 minutos se comprueba la VM. Si no responde durante 15 minutos, los clientes pasan a casa con la
  última copia (detrás de Nginx Proxy Manager) y el DNS apunta a la IP de casa. La vuelta a la VM es a mano
  (`a-la-vm.sh` o el panel).
- **Pruebas («En desarrollo»):** una rama de cualquier proyecto servida desde casa en su propio subdominio, con los
  datos vacíos o con una copia de producción sin suscripciones push (no puede avisar a los clientes de verdad).
- **Avisos** al móvil con [ntfy](https://ntfy.sh) si se configura un tema.

## Qué hace cada archivo

| Archivo | Qué hace | Quién lo lanza |
|---|---|---|
| `comun.sh` | Carga `clientes.conf`, `proyectos.conf` y `pruebas.conf`, y define las funciones comunes: SSH a la VM, Cloudflare (DNS, marca de relevo, certificados de origen), comprobaciones HTTP, generación del compose y del nginx de la VM, sincronización de la configuración | Todos (`source`) |
| `panel.sh` | Lo que usa el panel: lee el estado (VM, casa, copias, DNS, versiones, sucesos, crons, logs) y lanza las acciones, una cada vez, sueltas del panel | El módulo Clientes |
| `copia-vm.sh` | Copia de cada noche: para un momento los proyectos con datos, descarga `data/`, compose, proxy, servicios y env de la VM, y lo guarda en restic. No sustituye una copia buena por una vacía | cron, cada noche |
| `actualizar.sh` | Despliegue: publica en la VM lo nuevo de `main` (todos los proyectos o uno). Si no compila o no responde, vuelve a la versión anterior (código, imagen y datos) y avisa. Deja la misma versión preparada en casa | cron, tras la copia; el panel («Desplegar») |
| `vigilar-vm.sh` | Comprueba la VM. Si no responde 3 veces seguidas, llama a `a-casa.sh`. Si solo falla algún proyecto, intenta levantarlo y avisa (no pasa a casa por eso) | cron, cada 5 min |
| `a-casa.sh` | Pasa los clientes a casa con la última copia: datos, contenedores, marca de relevo y DNS a la IP de casa | `vigilar-vm.sh`, el panel, a mano |
| `a-la-vm.sh` | Vuelta a la VM, proyecto a proyecto: lleva los datos de casa, arranca, comprueba y cambia el DNS. Si uno falla, se queda en casa | El panel, a mano |
| `cf-ddns.sh` | DDNS: mantiene en Cloudflare la IP de casa en `HOME_RECORDS` (registros que ya existen) y en las pruebas; durante un relevo, también en los dominios de clientes | cron, cada 5 min |
| `nuevo-proyecto.sh` | Alta de un proyecto que ya está en `proyectos.conf`: clona, crea `servicios/<nombre>.yml` si falta, certificados de origen (VM y casa), despliega, DNS y proxy de casa en NPM | El panel («Proyecto nuevo»), a mano |
| `editar-proyecto.sh` | Cambia el puerto, la ruta de comprobación o los dominios. Ajusta el `.env` si cambia el dominio principal, y lo deshace todo si el proyecto deja de responder | El panel («Editar») |
| `quitar-proyecto.sh` | Baja de un proyecto: lo para y lo quita (VM y casa), borra su DNS y su proxy de NPM, y archiva su servicio. Los datos no se borran: se apartan | El panel («Quitar») |
| `restaurar.sh` | Devuelve los datos de un proyecto a una copia del historial. Antes hace una copia del estado actual, así que también se puede deshacer | El panel («Restaurar») |
| `pruebas.sh` | Proyectos en desarrollo: crear, encender, apagar, actualizar a otra rama, cambiar datos o dominios y quitar | El panel («En desarrollo») |
| `npm-proxy.py` | Deja los proxies de Nginx Proxy Manager de un proyecto como dice la configuración (crea, actualiza o borra), con el certificado de origen de cada zona | Los scripts de altas, ediciones, bajas y pruebas |
| `limpiar-datos.py` | Quita de una copia de datos las suscripciones push y las claves de avisos (SQLite y JSON), para que una prueba no pueda avisar a nadie | `pruebas.sh` |
| `proxy/` | nginx de la VM: IP real del visitante solo desde Cloudflare, ajustes comunes, cabeceras del proxy. `comun.sh` añade `20-proyectos.conf` | Se sube a la VM |
| `servicios/_web.nginx.conf` | nginx de los proyectos de tipo `web` (estáticos) que no traen su propio `servicios/<nombre>.nginx.conf` | Se monta en esos contenedores |
| `ejemplos/` | Un `servicios/<nombre>.yml` de ejemplo (con y sin base de datos) y el crontab | Para copiar |
| `*.example` | `clientes.conf`, `proyectos.conf` y `pruebas.conf` sin valores reales | Para copiar |

## Qué necesitas

**En casa** (el servidor donde corre PocketPanel; el panel entra en él por SSH):

- Docker con compose, bash, git, rsync, curl, openssl, python3, `ss`, restic y cron.
- Nginx Proxy Manager, con su API en `NPM_API` (por defecto `http://127.0.0.1:81/api`). Solo se usa en los relevos
  y en las pruebas.
- Acceso SSH sin contraseña a la VM (`ssh $VM_USER@$VM_IP`, con `BatchMode`).
- En el router, los puertos 80 y 443 hacia Nginx Proxy Manager, para que los relevos y las pruebas se vean desde
  fuera.

**En la VM:**

- Docker con compose; el usuario de `VM_USER` en el grupo `docker`, con `sudo` sin contraseña (los scripts usan
  `sudo tar`, `rm`, `chown`, `install` y, si se activa, `iptables -S`).
- El puerto 443 abierto (mejor solo a los rangos de Cloudflare). El nginx `proxy` usa la red del host.
- La carpeta `VM_DIR` se crea sola en la primera sincronización. Los scripts no preparan la VM en sí (Docker,
  cortafuegos, usuario): eso se hace una vez, a mano o con tus propias herramientas.

**En Cloudflare:**

- Las zonas (dominios) de tus clientes y la zona de la marca de relevo (`FLAG_ZONE`) en tu cuenta.
- Un token de API con permiso para editar el DNS y los certificados SSL de esas zonas, guardado en `CF_TOKEN_FILE`.
- SSL en modo «Full (strict)»: la VM y casa presentan certificados de origen de Cloudflare.

## Instalación

Las rutas de ejemplo usan `~/bin/clientes`, la que el módulo propone por defecto. `<pocketpanel>` es la carpeta
donde tienes el repositorio del panel.

1. **Copia las plantillas** a una carpeta de scripts:

   ```sh
   mkdir -p ~/bin/clientes
   cp -r <pocketpanel>/app/modules/clientes/plantillas/. ~/bin/clientes/
   cd ~/bin/clientes
   cp clientes.conf.example clientes.conf
   cp proyectos.conf.example proyectos.conf
   ```

2. **Rellena `clientes.conf`.** Cada variable está explicada en el propio archivo. Son obligatorias `VM_IP`,
   `CASA_LAN_IP`, `FLAG_ZONE`, `FLAG_NAME`, `BACKUP_DIR` y `RESTIC_REPO`; el resto tiene un valor por defecto.

3. **Guarda los secretos**, cada uno en su archivo y solo legible por ti:

   ```sh
   mkdir -p ~/.config/clientes/env ~/.local/state/clientes
   install -m 600 /dev/null ~/.config/cf-token                 # token de Cloudflare (una línea)
   install -m 600 /dev/null ~/.config/restic-clientes-pass     # contraseña del historial de copias
   install -m 600 /dev/null ~/.config/ntfy-topic               # opcional: tema de ntfy para los avisos
   nano ~/.config/cf-token                                     # …y lo mismo con los otros dos
   ```

   Las credenciales de Nginx Proxy Manager van en `~/.config/npm-cred` (correo y contraseña, una por línea). Lo más
   cómodo es conectarlo desde el panel (Clientes › En desarrollo), que comprueba que NPM las acepta antes de
   guardarlas. El panel y los demás módulos leen ese mismo archivo, así que no se cambia de sitio.

   Las variables de cada proyecto van en `$ENV_SRC/<nombre>.env` (por defecto `~/.config/clientes/env`). Se suben
   a la VM con permisos 600 y nunca entran en git.

4. **Añade tus proyectos**, desde el panel (Clientes › Proyecto nuevo) o a mano: escribe su línea en
   `proyectos.conf` (las columnas están explicadas en el propio archivo) y ejecuta
   `~/bin/clientes/nuevo-proyecto.sh <nombre>`. Si el proyecto necesita algo especial (otro Dockerfile, una base de
   datos, más límites), crea antes `servicios/<nombre>.yml` partiendo de `ejemplos/`.

   Reglas que los scripts dan por hechas:
   - El servicio y su `container_name` se llaman como el proyecto.
   - La imagen es `clientes-<nombre>:local`.
   - El puerto es `"@BIND@:<puerto>:<interno>"`.
   - Los datos van en `./data/<nombre>` o `./data/<nombre>-algo`.

5. **Programa las tareas** (`crontab -e`) con las líneas de `ejemplos/crontab`. El panel las reconoce por el nombre
   del script y puede pausarlas, reanudarlas y cambiar la hora de la de cada noche.

6. **Activa el módulo Clientes en el panel.** En «Script del panel», pon la ruta de `panel.sh` (por defecto
   `~/bin/clientes/panel.sh`). En «Dominio de las pruebas», pon la zona bajo la que quieras los subdominios de
   prueba (opcional).

Para comprobarlo a mano: `~/bin/clientes/panel.sh estado` y `~/bin/clientes/cf-ddns.sh --status`.

## Actualizar las plantillas

Los scripts se copian, no se enlazan. Para traer una versión nueva tras actualizar el panel, copia solo los scripts.
La configuración no se pisa, porque el repositorio solo trae los `.example`:

```sh
cd <pocketpanel>/app/modules/clientes/plantillas
cp *.sh *.py ~/bin/clientes/
```

Si has cambiado `proxy/` o `servicios/_web.nginx.conf`, compáralos antes de copiarlos.

## Lo que no está aquí, a propósito

- **Tu configuración y tus secretos:** `clientes.conf`, `proyectos.conf`, `pruebas.conf`, `servicios/<nombre>.yml`
  de tus proyectos, los `.env`, los tokens, las contraseñas y los certificados de origen.
- **Redirecciones o ajustes de nginx propios de un cliente:** van como archivos `proxy/15-<algo>.conf` en tu copia.
- **La preparación de la VM** (Docker, cortafuegos, usuario y `sudo`) y la instalación de Nginx Proxy Manager.

## Para quien toque los scripts

- **El módulo lee lo que imprime `panel.sh`.** Las secciones `@@nombre` con líneas `a|b|c` las interpreta
  `app/modules/clientes/clientes.py`, y las acciones que pide la app (`build_action`) tienen que existir en
  `titulo()` y en `ejecutar()` de `panel.sh`. Los tests del panel (`tests/test_clientes_plantillas.py`) comprueban
  que siguen de acuerdo y que aquí no entra ningún dato personal.
- **Los scripts que hacen cambios dejan una marca de mantenimiento** (`mant_on`/`mant_off`) para que la vigilancia
  no cuente fallos mientras tanto.
- **Todo lo que llega del panel se vuelve a comprobar en los scripts** (nombres, puertos, rutas, dominios), aunque
  el panel ya lo haya validado.
