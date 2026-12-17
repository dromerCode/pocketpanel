"""Las partes fijas del panel (Descargas, ntfy, Paquetes, Actualizaciones, Acciones rápidas). Por dentro son como un módulo
(manifiesto, api.py y web/, ver app/module.py), pero van siempre: no salen en la tienda ni se encienden o apagan. Sus
widgets se ponen y se quitan en Estado, sus cuentas van en Ajustes → Conexiones (app/connections.py) y sus opciones en
Ajustes → General. Sin conectar u ocultas no hacen nada de fondo."""
