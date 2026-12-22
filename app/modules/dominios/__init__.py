from ...module import Module

MODULE = Module(
    icon="◎", title="Dominios",
    desc="Tu Nginx Proxy Manager desde el panel: crea dominios con su certificado, cámbialos, apágalos o bórralos, y "
         "comprueba por qué uno no va.",
    order=70,
    uses=("npm",),
)
