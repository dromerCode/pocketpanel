# Qué cambia en los módulos al desplegar

Compara la rama con las dos versiones publicadas que pueden estar en marcha. Sale de leer el código, de
`config.example.yml` y de un ensayo con una configuración inventada; no de mirar ninguna instalación.

**Lo primero, saber de cuál se parte.** Si `config.yml` tiene `modules.downloads`, `ntfy`, `packages`, `updates` o
`actions`, es la **antigua** (hasta el 12 de diciembre) y cuenta todo lo de abajo. Si ya tiene `connections:` y no esos
módulos, es la **reciente** (21 de diciembre) y solo cuentan las filas marcadas con ●.

## Resumen

- No se pierde ninguna función: solo `sites` desaparece, y la sustituye la ficha Webs.
- Cinco módulos pasan a ser partes fijas del panel. Su configuración se convierte sola en el primer arranque.
- Copias, RAID, Archivos, Servidores, Terminal, Asistente, Jellyfin, Clientes y Cobros siguen siendo módulos, con las
  mismas opciones.
- **El mayor riesgo está en volver atrás**: la versión antigua no arranca con el `config.yml` ya convertido.

## Qué desaparece y qué se recoloca

| Hoy | Después | Qué pasa con su configuración | Qué cambia al usarlo | Riesgo |
|---|---|---|---|---|
| ● `sites` (Webs y certificados) | Ficha **Webs**, siempre activa; se ajusta con ✎ | URL, intervalo y días de aviso se copian una vez a `data/webs.json`. `modules.sites` se queda en `config.yml`, pero ya no hace nada | Ya no se puede apagar. Con cuenta de NPM vigila también todos sus dominios activos. `/api/sites` deja de existir | **Medio**: avisos nuevos (decisión 1) |
| `downloads` (Descargas) | Ficha fija. Direcciones y claves en **Ajustes generales → Conexiones** | Se mueven direcciones, claves y avisos. El interruptor de avisos se divide en dos: descargas, y Sonarr o Radarr | La lista se abre en una ventana sobre Estado. Los enlaces a `#downloads` siguen valiendo | **Bajo** al subir, **alto** al volver atrás: las claves cambian de sitio en `data/secrets.json` |
| `updates` (Actualizaciones) | Parte fija de Servicios. La hora, en **Ajustes generales** | `check_at` pasa a `updates_at`. Si estaba apagado, queda sin hora y no busca solo | Los botones de buscar y actualizar salen siempre, aunque el módulo estuviera apagado | **Bajo** |
| `ntfy` | Ficha fija. Servidor y token en **Conexiones** | Se mueven el servidor y el aviso; los temas y mensajes no se tocan | Con la ficha oculta y sin avisos deja de consultar. ntfy.sh guarda los mensajes 12 h: los anteriores se pierden | **Bajo** |
| `packages` (Paquetes) | Ficha fija | No tenía opciones | Sin `apt`, la ficha no aparece. Ya no hay botón para comprobar los permisos de `sudo` | **Bajo** |
| `actions` (Acciones rápidas) | Ficha fija | `actions.yml` no se toca | Si estaba activo sigue a la vista, salvo que `config.yml` no lo nombrara: entonces hay que añadir la ficha con ✎ | **Bajo** |

Lo que estaba apagado queda oculto. La excepción es un módulo que se apagó después de haber organizado Estado: su hueco
puede seguir guardado como visible y volvería a salir. Se quita con ✎.

## Qué sigue siendo módulo

| Módulo | Cambio | Riesgo |
|---|---|---|
| `backups` (Copias) | Mismo sitio, opciones, hora y destino. Actualizar un contenedor sigue haciendo antes una copia si está activo. Una clave de agente no puede lanzarlas ni restaurarlas | **Ninguno** en el uso normal |
| `raid`, `terminal`, `asistente`, `jellyfin`, `servidores`, `clientes`, `cobros` | Mismas opciones. Solo se limita lo que puede hacer una clave de agente | **Ninguno** en el uso normal |
| `files` (Archivos) | Opción nueva `agent_root` (`~/agentes`): lo único que ve ahí una clave de agente | **Ninguno** sin claves de agente |
| `stocks` (Bolsa) | El chat y el token de Telegram pasan a **Conexiones** | **Bajo**, y solo si se usaba Telegram |
| ● `dominios`; `medios` (Indexador) | Nuevos, apagados | **Ninguno** hasta activarlos |

## Qué puede quedar huérfano

| Qué | Qué hacer | Riesgo si no se hace |
|---|---|---|
| ● `modules.sites` en `config.yml` | Nada, o borrarlo al dar por buena la versión. Antes no: hace falta para volver atrás | Confusión: editarlo ya no tiene efecto |
| ● Webs de `sites` que también están en NPM | Con la cuenta de NPM conectada, quitarlas de las extra con ✎ | Si la dirección no es idéntica (`http` y `https`, o con ruta), se vigila y avisa dos veces. Al apagar el dominio en NPM, la extra sigue y avisa de caída |
| ● Webs que ya no existen | Quitarlas de `sites` antes de desplegar, o con ✎ después | Se copian como las demás y avisan de caída tras cada arranque, igual que hoy |
| ● Claves de agente que solo tenían `sites` | Crear otra con «Estado del servidor» y revocar la vieja | El agente deja de ver las webs |
| ● Scripts que usen `/api/sites` | Cambiarlos a `/api/webs`: ahora la lista va dentro de `sites` | Reciben un 404 |
| `config.yml.bak-conexiones` y `.bak-telegram` | Guardarlos hasta cerrar la revisión | Sin la primera y sin otra copia no hay vuelta atrás sencilla |

## Volver atrás

- **Desde la antigua:** no arranca con el `config.yml` convertido (`connections: opción desconocida`). Hay que recuperar
  `config.yml` y `data/secrets.json` de la copia previa. Con `config.yml.bak-conexiones` arranca, pero sin las claves de
  qBittorrent, Sonarr y Radarr. `config.yml.bak-telegram` no sirve: ya está a medio convertir.
- ● **Desde la reciente:** arranca con el mismo `config.yml`, salvo que se haya guardado algo en Dominios desde Módulos
  (`modules.dominios: módulo desconocido`).
- ● La vigilancia vuelve a leer `modules.sites`. Lo cambiado con ✎ en Webs se queda en `data/webs.json`, sin uso. Si se
  despliega otra vez con ese archivo presente, no se vuelve a copiar nada de `sites`.

## Qué hay que decidir antes de desplegar

1. **¿Avisa Webs de todos los dominios de NPM?** Es la decisión 1 de [decisiones-dominios.md](decisiones-dominios.md).
   Es lo que más se nota al desplegar.
2. **¿Se quitan antes las webs que ya no existen?** Recomendado: sí.
3. **¿Se acepta que las cinco partes fijas ya no se puedan apagar?** Recomendado: sí. Se pueden ocultar con ✎, y sin
   conexiones ni hora no consultan nada de fuera, salvo ntfy, que solo mira los temas suscritos.
