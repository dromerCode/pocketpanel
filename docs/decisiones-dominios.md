# Dominios: tres decisiones antes de fusionar

Respuesta rápida: **1B, 2B, 3A** es lo recomendado. La rama está hoy en **1A, 2A, 3A**.

## 1. ¿Qué pasa con las webs de `sites` y sus avisos push?

El módulo «Webs y certificados» desaparece y lo sustituye la ficha Webs de Estado, que siempre está activa.
Al arrancar por primera vez se copian las URL, el intervalo y los días de aviso. `config.yml` no se toca.

| Opción | A favor | En contra |
|---|---|---|
| **A.** Dejarlo así | No hay que hacer nada y no se pierde ninguna web | Empieza a avisar aunque el módulo estuviera apagado. Vigila además todos los dominios activos de NPM, sin forma de silenciarlos |
| **B.** Copiar igual y añadir un interruptor «Avisar» en Webs, apagado si el módulo lo estaba | Conserva las webs y respeta lo que ya había elegido | Falta programarlo: un ajuste, la migración y sus tests |
| **C.** No copiar nada | Se empieza de cero | Hay que volver a escribir las webs, y mientras tanto no se vigilan |

**Recomendación: B.** Webs cuenta como caída cualquier respuesta 4xx. Un dominio de NPM que pida contraseña (401)
daría el aviso «no responde» nada más desplegar, aunque «Comprobar» en Dominios lo dé por bueno.
Al hacer B conviene que 401 y 403 cuenten como «responde».

En cualquier caso, una clave de agente que solo tuviera `sites` deja de ver las webs: ahora van con «estado».

## 2. ¿Puede un agente con escritura renovar certificados?

Hoy sí. Es lo único que puede cambiar en Dominios: crear, editar, apagar y borrar ya son solo del panel.

| Opción | A favor | En contra |
|---|---|---|
| **A.** Sí, como ahora | Un agente puede arreglar un certificado a punto de caducar. No cambia qué se publica | No hay límite de intentos. Let's Encrypt solo da 5 certificados iguales por semana: un agente en bucle puede agotarlos y bloquear una renovación necesaria |
| **B.** No, solo desde el panel | Dominios queda en solo lectura para todos los agentes: una regla fácil de recordar | Si falla la renovación automática, hay que entrar en el panel |
| **C.** Solo si quedan 30 días o menos | Útil y con menos riesgo | Más código, y sigue permitiendo repetir si la renovación falla |

**Recomendación: B.** NPM ya renueva solo sus certificados, así que se pierde poco. Es añadir `@panel_only` a la ruta
y ajustar el texto de las claves y los tests. Abrirlo más adelante es igual de fácil.

## 3. ¿Basta el puerto para proteger el dominio del panel?

Hoy un dominio no se puede editar, apagar ni borrar si va al puerto del panel (`PANEL_PORT`, 9300 por defecto),
en cualquier máquina, o si su nombre está en `PANEL_ALLOWED_HOSTS`.

| Opción | A favor | En contra |
|---|---|---|
| **A.** Puerto o nombre, como ahora | Es lo más difícil de saltarse por error. Funciona sin configurar nada y con comodines | También bloquea un servicio ajeno que use ese puerto en otra máquina: hay que cambiarlo en NPM |
| **B.** Puerto y además que el destino sea este servidor | Quita ese falso bloqueo | El panel no sabe con seguridad todas sus IP y nombres (Docker, Tailscale). Si falla, permite dejarte fuera |
| **C.** Solo el nombre | Regla exacta | Si `PANEL_ALLOWED_HOSTS` está vacío no protege nada, y tampoco cubre `*.example.com` |

**Recomendación: A.** El fallo de A es una molestia que se resuelve en NPM; el de B o C puede cortar el acceso al panel.
