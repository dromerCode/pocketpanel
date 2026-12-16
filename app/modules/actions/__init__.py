from ...module import Module

MODULE = Module(
    icon="⚡", title="Acciones rápidas", desc="Botones que ejecutan tus comandos de actions.yml.",
    enabled=True, order=20,
    api_keys=False,  # ejecuta comandos en el host: solo desde el panel
)
