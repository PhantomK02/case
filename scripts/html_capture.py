"""Captura en PNG cada diapositiva de un HTML (y opcionalmente lo imprime a PDF) con Chrome o Edge en headless.

Uso:
    python scripts/html_capture.py <fichero.html> --out <carpeta> [--slides N] [--size 1920x1080] [--pdf]
    python scripts/html_capture.py <fichero.html> --out <carpeta> --page [--size 1920x6000]

- Presentaciones: cuenta las <section class="slide"> y abre cada una con el hash #n (contrato de
  html-designer). Una captura por diapositiva: slide-01.png, slide-02.png…
- --page: una sola captura de toda la página (para informes en scroll o ejemplos sin diapositivas).
- --pdf: imprime el HTML a PDF junto al fichero (mismo nombre, .pdf).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

# Chrome primero: en equipos corporativos Edge headless puede estar bloqueado por política (sale sin escribir nada).
BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "google-chrome", "chromium", "chrome", "msedge",
]
SLIDE_RE = re.compile(r"<section\b[^>]*\bclass\s*=\s*[\"'][^\"']*\bslide\b", re.I)


def find_browsers() -> list[str]:
    found = []
    for b in BROWSERS:
        path = b if os.path.isfile(b) else shutil.which(b)
        if path and path not in found:
            found.append(path)
    if not found:
        raise SystemExit("No encuentro Chrome ni Edge para capturar.")
    return found


def run(browsers: list[str], profile: str, args: list[str], out: Path) -> bool:
    """Prueba cada navegador hasta que uno escriba `out`. El que funciona pasa a ser el primero."""
    for k, browser in enumerate(list(browsers)):
        cmd = [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
               "--no-default-browser-check", "--disable-extensions", f"--user-data-dir={os.path.join(profile, f'b{k}')}",
               *args]
        out.unlink(missing_ok=True)
        try:
            subprocess.run(cmd, check=False, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            pass
        if out.exists() and out.stat().st_size > 0:
            browsers.remove(browser)
            browsers.insert(0, browser)
            return True
    return False


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("html", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--slides", type=int, help="número de diapositivas (por defecto se cuentan)")
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--page", action="store_true", help="una sola captura de la página entera")
    ap.add_argument("--pdf", action="store_true")
    args = ap.parse_args()

    html = args.html.resolve()
    if not html.exists():
        raise SystemExit(f"No existe {html}")
    width, height = args.size.lower().split("x")
    args.out.mkdir(parents=True, exist_ok=True)
    browsers = find_browsers()
    profile = tempfile.mkdtemp(prefix="html_capture_")
    url = html.as_uri()
    try:
        n = 0 if args.page else (args.slides or len(SLIDE_RE.findall(html.read_text(encoding="utf-8", errors="replace"))))
        if n == 0:
            out = args.out / f"{html.stem}.png"
            ok = run(browsers, profile, [f"--window-size={width},{height}", f"--screenshot={out}", url], out)
            print(out if ok else f"FALLO: {out}")
        for i in range(1, n + 1):
            out = args.out / f"slide-{i:02d}.png"
            ok = run(browsers, profile, [f"--window-size={width},{height}", f"--screenshot={out}", f"{url}#{i}"], out)
            print(out if ok else f"FALLO: {out}")
        if args.pdf:
            pdf = html.with_suffix(".pdf")
            ok = run(browsers, profile, ["--no-pdf-header-footer", f"--print-to-pdf={pdf}", url], pdf)
            print(pdf if ok else f"FALLO: {pdf}")
        print(f"{n or 1} captura(s) en {args.out}")
    finally:
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    main()
