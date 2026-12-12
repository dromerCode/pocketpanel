"""Mandar un archivo al navegador: por trozos (Range, para el vídeo), en línea solo si es seguro y con su nombre.

Lo usan la descarga del panel y los enlaces públicos (share.py)."""
import mimetypes
import re
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

# Lo que se puede ver en el navegador sin descargar. Nada que ejecute código (html, svg…): se serviría desde el
# mismo origen que el panel.
INLINE = re.compile(r"^(image/(png|jpeg|gif|webp|avif|bmp)|video/.*|audio/.*|application/pdf|text/plain)$")
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
SAFE = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox", "Cache-Control": "no-store"}


def disposition(kind: str, name: str) -> str:
    ascii_name = re.sub(r'[\x00-\x1f\x7f"?\\]', "_", name.encode("ascii", "replace").decode())
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


def mime_of(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def can_inline(name: str) -> bool:
    return bool(INLINE.match(mime_of(name)))


def send_file(fs, path: str, st: dict, range_header: str = "", inline: bool = False,
              extra: dict | None = None) -> StreamingResponse:
    """El archivo `path` (con su stat `st`) entero o, con `range_header`, el trozo que pide."""
    headers = {**SAFE, **(extra or {})}
    name = path.rsplit("/", 1)[-1]
    mime = mime_of(name)
    show = inline and INLINE.match(mime)
    size, start, end, status = st["size"], 0, st["size"], 200
    if (m := RANGE_RE.match(range_header or "")) and any(m.groups()):  # «bytes=-» no pide nada: entero
        a, b = m.groups()
        if a:
            start, end = int(a), min(size, int(b) + 1) if b else size
        elif b:
            start = max(0, size - int(b))
        if start >= size or start >= end:
            raise HTTPException(416, "rango fuera del archivo", headers={"Content-Range": f"bytes */{size}"})
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
    headers.update({"Accept-Ranges": "bytes", "Content-Length": str(end - start),
                    "Content-Disposition": disposition("inline" if show else "attachment", name)})
    return StreamingResponse(fs.read(path, start, end), status_code=status,
                             media_type=mime if show else "application/octet-stream", headers=headers)
