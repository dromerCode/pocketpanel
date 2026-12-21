"""Las preferencias del Indexador tal como vienen."""
from app.modules.medios import MODULE
from app.modules.medios.preferencias import Gustos

OPTS = MODULE.defaults()
GUSTOS = Gustos(OPTS)
