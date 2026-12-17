"""Imágenes para presentaciones HTML autocontenidas (contrato de html-designer).

Uso desde un generador:

    sys.path.insert(0, str(<raíz del sistema> / "scripts"))
    from html_images import encode_image, dedupe_data_uris

    FOTO = encode_image(ruta, max_width=1600, cache_dir=HERE / ".cache")   # data:image/webp;base64,…
    html = dedupe_data_uris(html)                                          # cada imagen, una sola vez

- encode_image: redimensiona al ancho máximo en pantalla (px del lienzo de 1920×1080, con el margen que
  decida el generador; nunca amplía) y codifica en WebP. Con transparencia, WebP sin pérdida. Si el
  original pesa menos y no hace falta redimensionar, se queda el original. Caché en disco por hash.
- dedupe_data_uris: deja cada data:image una sola vez en `window.__IMG`. En la maqueta, `src`/`href` pasan
  a `data-img="<n>"` (un script los rellena antes del primer render); dentro de los <script>, las cadenas
  "data:image…" pasan a `__IMG[n]`.

CLI:
    python scripts/html_images.py stats <fichero.html>   → peso, imágenes incrustadas, distintas y duplicados
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

URI_RE = re.compile(r"data:image/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=]+")
SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script>", re.S | re.I)
ATTR_RE = re.compile(r"(\s)(?:src|href|xlink:href)=([\"'])(" + URI_RE.pattern + r")\2")
JS_STR_RE = re.compile(r"([\"'])(" + URI_RE.pattern + r")\1")

MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}


def _uri(mime: str, data: bytes) -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def encode_image(path: Path | str, max_width: int | None = None, quality: int = 80,
                 cache_dir: Path | str | None = None) -> str:
    """Devuelve la imagen como data URI, redimensionada a max_width (sin ampliar) y en WebP."""
    from PIL import Image  # solo hace falta al codificar

    path = Path(path)
    raw = path.read_bytes()
    key = hashlib.sha1(raw + f"|{max_width}|{quality}".encode()).hexdigest()[:20]
    cache = Path(cache_dir) / f"{path.stem}-{key}.uri" if cache_dir else None
    if cache and cache.exists():
        return cache.read_text(encoding="ascii")

    im = Image.open(io.BytesIO(raw))
    resized = bool(max_width and im.width > max_width)
    if resized:
        im = im.resize((max_width, round(im.height * max_width / im.width)), Image.LANCZOS)
    alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    buf = io.BytesIO()
    if alpha:
        im.convert("RGBA").save(buf, "WEBP", lossless=True, method=6)
    else:
        im.convert("RGB").save(buf, "WEBP", quality=quality, method=6)
    data, mime = buf.getvalue(), "image/webp"
    if not resized and len(raw) <= len(data):
        data, mime = raw, MIME.get(path.suffix.lower(), "application/octet-stream")

    uri = _uri(mime, data)
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(uri, encoding="ascii")
    return uri


FILL_JS = ("function __fillImg(){document.querySelectorAll('[data-img]').forEach(function(e){"
           "e.setAttribute(e.localName==='image'?'href':'src',window.__IMG[+e.getAttribute('data-img')]);});}"
           "__fillImg();document.addEventListener('DOMContentLoaded',__fillImg);")


def dedupe_data_uris(html: str) -> str:
    """Incrusta cada data:image una sola vez y la referencia desde todos sus usos."""
    store: dict[str, int] = {}

    def idx(uri: str) -> int:
        return store.setdefault(uri, len(store))

    out, pos = [], 0
    for m in SCRIPT_RE.finditer(html):
        out.append(ATTR_RE.sub(lambda a: f'{a.group(1)}data-img="{idx(a.group(3))}"', html[pos:m.start()]))
        out.append(JS_STR_RE.sub(lambda s: f"window.__IMG[{idx(s.group(2))}]", m.group(0)))
        pos = m.end()
    out.append(ATTR_RE.sub(lambda a: f'{a.group(1)}data-img="{idx(a.group(3))}"', html[pos:]))
    body = "".join(out)
    if not store:
        return html

    uris = sorted(store, key=store.get)
    block = "<script>window.__IMG=[" + ",".join(f'"{u}"' for u in uris) + "];" + FILL_JS + "</script>"
    # Antes del primer <script> del body: la maqueta ya está parseada (relleno inmediato) y los scripts
    # que usan __IMG vienen detrás. Si no hay, antes de </body>.
    body_at = body.lower().find("<body")
    first = body.lower().find("<script", max(body_at, 0))
    at = first if first != -1 else body.lower().rfind("</body>")
    return body[:at] + block + body[at:]


def stats(html: str) -> dict:
    uris = URI_RE.findall(html)
    unique = set(uris)
    return {
        "bytes": len(html.encode("utf-8")),
        "imagenes": len(uris),
        "distintas": len(unique),
        "bytes_imagenes": sum(map(len, uris)),
        "bytes_duplicados": sum(map(len, uris)) - sum(map(len, unique)),
    }


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] != "stats":
        sys.exit(__doc__)
    s = stats(Path(sys.argv[2]).read_text(encoding="utf-8"))
    n = lambda x: f"{x:,}".replace(",", ".")
    print(f"{n(s['bytes'])} bytes · {s['imagenes']} imágenes incrustadas, {s['distintas']} distintas · "
          f"{n(s['bytes_imagenes'])} bytes en imágenes, {n(s['bytes_duplicados'])} duplicados")


if __name__ == "__main__":
    main()
