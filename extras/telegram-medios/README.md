# Bot de Telegram para el Indexador

Busca películas y series, las manda a qBittorrent y enseña cómo van, desde Telegram. No lleva lógica: reenvía cada mensaje a
`POST /api/medios/bot` y pinta la respuesta. Un archivo de Python sin dependencias.

1. En Telegram, habla con **@BotFather** → `/newbot` y copia el token. Que sea un bot solo para esto: si otro programa lee
   los mensajes del mismo bot, se los quitan el uno al otro.
2. En el panel, **Ajustes generales → API keys**: una clave solo con **Indexador** y **Puede cambiar cosas**. Con ella no se
   puede usar nada más del panel, ni tocar los proveedores, seguir series, pausar o borrar descargas.
3. `cp .env.example .env && chmod 600 .env`, y pon el token y la clave. `PANEL_URL` es la dirección del panel vista desde el
   servidor: las claves solo valen desde la red privada, salvo que se abran.
4. `docker compose up -d`, escríbele al bot y te dirá tu ID. Ponlo en `TELEGRAM_USUARIOS` y repite `docker compose up -d`.

Si algo falla: `docker logs pocketpanel-bot`. Ni el token ni la clave salen ahí.

## La API

`POST /api/medios/bot`, con `Authorization: Bearer ppk_…`:

```json
{"texto": "lo que se ha escrito"}
{"boton": "el que se ha pulsado"}
```

Contesta siempre lo mismo, también cuando algo falla (el error va en `texto`):

```json
{"texto": "HTML de Telegram", "foto": "https://… o null", "botones": [[{"texto": "📺 Pioneer One (2010)", "boton": "t|series|tt1748166"}]]}
```

`boton` es opaco y cabe en los 64 bytes de `callback_data`. Los de descargar caducan a las dos horas.
