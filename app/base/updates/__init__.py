from ...module import Module

MODULE = Module(
    icon="⬆", title="Actualizaciones", desc="Imágenes nuevas de los contenedores.",
    order=30,
    after=("backups",),  # hace una copia antes de actualizar si los backups están activos
)
