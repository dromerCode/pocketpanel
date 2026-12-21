from ...module import Module, field

MODULE = Module(
    icon="☁", title="Clientes",
    desc="Las webs de clientes que sirves desde una VM con relevo en casa: dónde están servidas, la VM, las copias, "
         "los despliegues, el DNS y las tareas programadas, y sus acciones (pasar a casa, restaurar, alta y baja de "
         "proyectos). Necesita en este servidor los scripts de clientes: hay plantillas genéricas en "
         "app/modules/clientes/plantillas (su README explica cómo instalarlas y configurarlas).",
    order=97,
    uses=("npm",),
    fields=[
        field("script", "Script del panel", default="~/bin/clientes/panel.sh", required=True,
              help="El script que lee el estado y lanza las acciones."),
        field("test_domain", "Dominio de las pruebas", default="",
              help="Bajo qué dominio se propone el subdominio de cada prueba (p. ej. midominio.com → "
                   "tienda-test.midominio.com). Vacío: se escribe a mano."),
    ],
)
