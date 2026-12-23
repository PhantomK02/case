"""Captura en PNG cada diapositiva de un HTML (y opcionalmente lo imprime a PDF) con Chrome o Edge en headless.

Uso:
    python scripts/html_capture.py <fichero.html> --out <carpeta> [--slides N] [--size 1920x1080] [--pdf]
    python scripts/html_capture.py <fichero.html> --out <carpeta> --page [--size 1920x6000]

- Presentaciones: cuenta las <section class="slide"> y abre cada una con el hash #n (contrato de
  html-designer). Una captura por diapositiva: slide-01.png, slide-02.png…
- --page: una sola captura de toda la página (para informes en scroll o ejemplos sin diapositivas).
- --pdf: imprime el HTML a PDF junto al fichero (mismo nombre, .pdf).
- --check: además de capturar, busca texto que se sale o queda cortado, imágenes que no cargan y huecos
  `[MISSING: …]`. Sale con código 1 si encuentra algo. No juzga el diseño ni el contraste: eso se mira.
"""

from __future__ import annotations

import argparse
import html as html_text
import json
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


# Runs in the page: text outside its slide (or the page), text cut by a box that hides it, and images that did not load.
PROBE = """<script>
window.addEventListener('load', () => setTimeout(() => {
  const out = [], slack = 2;
  const shown = e => { const s = getComputedStyle(e); return s.visibility !== 'hidden' && +s.opacity > 0.01; };
  const notes = e => e.closest('.notes, script, style, noscript, template');
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const text = n.textContent.trim(), box = n.parentElement;
    if (!text || !box || notes(box) || !shown(box)) continue;
    const range = document.createRange(); range.selectNodeContents(n);
    const r = range.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    let where = '';
    const slide = box.closest('.slide');
    for (let p = box; p && p !== document.body && !where; p = p.parentElement) {
      const s = getComputedStyle(p), b = p.getBoundingClientRect(), hides = v => v === 'hidden' || v === 'clip';
      if ((hides(s.overflowX) || p === slide) && (r.right > b.right + slack || r.left < b.left - slack)) where = 'wider than its box';
      if ((hides(s.overflowY) || p === slide) && (r.bottom > b.bottom + slack || r.top < b.top - slack)) where = 'taller than its box';
    }
    if (!where && !slide && r.right > document.documentElement.clientWidth + slack) where = 'wider than the page';
    if (where) out.push('text ' + where + ': ' + text.slice(0, 60));
  }
  for (const i of document.images) if (i.complete && !i.naturalWidth) out.push('image does not load: ' + (i.getAttribute('src') || '').slice(0, 80));
  const pre = document.createElement('pre'); pre.id = 'case-check'; pre.textContent = JSON.stringify(out);
  document.body.appendChild(pre);
}, 300));
</script>"""


def gaps(source: str) -> list[str]:
    """Los `[MISSING: …]` que queden en el HTML, también en las notas."""
    return [f"gap: {m.group()[:80]}" for m in re.finditer(r"\[MISSING\b[^\]]*\]?", source)]


def probe(browsers: list[str], profile: str, page: Path, size: str, hashes: list[str]) -> list[str]:
    """Lo que encuentra PROBE en cada diapositiva, abriendo una copia temporal del HTML."""
    source = page.read_text(encoding="utf-8", errors="replace")
    head = f'<base href="{html_text.escape(page.parent.as_uri())}/">'
    m = re.search(r"<head\b[^>]*>", source, re.I)
    source = source[:m.end()] + head + source[m.end():] if m else head + source
    cut = source.lower().rfind("</body>")
    copy = Path(profile) / "check.html"
    copy.write_text(source[:cut] + PROBE + source[cut:] if cut >= 0 else source + PROBE, encoding="utf-8")
    found = []
    for mark in hashes:
        for browser in browsers:
            cmd = [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                   "--disable-extensions", "--allow-file-access-from-files", f"--window-size={size}",
                   f"--user-data-dir={os.path.join(profile, 'check')}", "--virtual-time-budget=4000", "--dump-dom",
                   copy.as_uri() + mark]
            try:
                dom = subprocess.run(cmd, capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
            except subprocess.TimeoutExpired:
                continue
            if m := re.search(r'<pre id="case-check">(.*?)</pre>', dom, re.S):
                found += [f"{mark or 'page'}: {line}" for line in json.loads(html_text.unescape(m.group(1)))]
                break
        else:
            found.append(f"{mark or 'page'}: it could not be checked")
    return found


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("html", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--slides", type=int, help="número de diapositivas (por defecto se cuentan)")
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--page", action="store_true", help="una sola captura de la página entera")
    ap.add_argument("--pdf", action="store_true")
    ap.add_argument("--check", action="store_true", help="busca texto cortado, imágenes rotas y [MISSING: …]")
    args = ap.parse_args()

    html = args.html.resolve()
    if not html.exists():
        raise SystemExit(f"No existe {html}")
    width, height = args.size.lower().split("x")
    args.out.mkdir(parents=True, exist_ok=True)
    browsers = find_browsers()
    profile = tempfile.mkdtemp(prefix="html_capture_")
    url = html.as_uri()
    problems: list[str] = []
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
        if args.check:
            problems = gaps(html.read_text(encoding="utf-8", errors="replace"))
            problems += probe(browsers, profile, html, f"{width},{height}", [f"#{i}" for i in range(1, n + 1)] or [""])
            problems = list({re.sub(r"^#\d+: (?=image )", "", p): p for p in reversed(problems)}.values())[::-1]
            print("\n".join([f"{len(problems)} problema(s)", *problems]))
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    main()
