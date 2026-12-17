"""Lee los terminales de T3 Code de los hilos de este proyecto (solo lectura).

T3 Code guarda la salida de cada terminal en ~/.t3/userdata/logs/terminals/terminal_<hilo>[_<terminal>].log,
con el id del hilo y del terminal en base64. Este script los localiza, se queda con los de los hilos de este
proyecto y devuelve el final en texto plano, sin códigos de color.

Uso:
    python scripts/t3_terminal.py list                    # terminales de este proyecto, el más reciente primero
    python scripts/t3_terminal.py read                    # final del terminal usado más recientemente
    python scripts/t3_terminal.py read 2 --lines 200      # el nº 2 de la lista
    python scripts/t3_terminal.py read f4a903             # el más reciente de un hilo (parte de su id)
    python scripts/t3_terminal.py list --all              # también los de otros proyectos
    python scripts/t3_terminal.py wait                    # espera al próximo comando y devuelve su salida
"""

from __future__ import annotations

import argparse
import base64
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

from _vault import ROOT

HERE = Path.cwd()  # the project folder of the session (T3 opens each project there)

T3 = Path.home() / ".t3" / "userdata"
LOGS = T3 / "logs" / "terminals"
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def b64(s: str) -> str:
    try:
        return base64.b64decode(s + "=" * (-len(s) % 4)).decode("utf-8")
    except Exception:
        return s


def threads() -> dict[str, tuple[str, str]]:
    """thread_id -> (título, workspace del proyecto). Vacío si no se puede leer la base de datos."""
    try:
        con = sqlite3.connect(f"file:{T3 / 'statev2.sqlite'}?mode=ro", uri=True)
        rows = con.execute(
            "select t.thread_id, t.title, p.workspace_root from projection_threads t "
            "left join projection_projects p on p.project_id = t.project_id")
        return {tid: (title or "", root or "") for tid, title, root in rows}
    except sqlite3.Error:
        return {}


PROMPT = re.compile(r"PS ([A-Za-z]:\\[^>\r\n\x1b]*)>")


def inside(a: str, b: Path) -> bool:
    """¿La carpeta a es b o está dentro de b?"""
    if not a:
        return False
    try:
        pa, pb = Path(a).resolve(), b.resolve()
        return pa == pb or pb in pa.parents
    except OSError:
        return False


def terminals(all_projects: bool) -> list[dict]:
    info = threads()
    out = []
    for f in LOGS.glob("terminal_*.log"):
        parts = f.stem[len("terminal_"):].split("_", 1)
        tid = b64(parts[0])
        term = b64(parts[1]) if len(parts) > 1 else "term-1"
        title, root = info.get(tid, ("", ""))
        if not root:  # sin base de datos legible: la carpeta del primer prompt de PowerShell
            m = PROMPT.search(f.read_text(encoding="utf-8", errors="replace")[:20000])
            root = m.group(1) if m else ""
        if not all_projects and not inside(root, HERE):
            continue
        out.append({"file": f, "thread": tid, "term": term, "title": title or tid, "root": root,
                    "mtime": f.stat().st_mtime, "size": f.stat().st_size})
    return sorted(out, key=lambda t: t["mtime"], reverse=True)


def clean(raw: str) -> list[str]:
    lines = []
    for line in ANSI.sub("", raw).split("\n"):
        line = line.rstrip("\r").split("\r")[-1]  # un \r intermedio reescribe la línea (barras de progreso)
        lines.append("".join(c for c in line if c == "\t" or c >= " "))
    return lines


PROMPT_END = re.compile(r"^(PS [A-Za-z]:\\.*>|[\w.@:~/-]*[$#])\s*$")


def wait(a) -> None:
    """Espera a que termine el próximo comando que se lance en un terminal del proyecto.

    Da el comando por terminado cuando su terminal vuelve al prompt (PowerShell `PS ...>` o shell `$`/`#`) y
    lleva 2 s sin escribir, o cuando lleva --idle segundos sin salida nueva (puede estar esperando una
    respuesta del usuario). Mientras espera solo mira el tamaño de los ficheros; no gasta tokens.
    """
    start = {t["file"]: t["size"] for t in terminals(a.all)}
    t0 = time.time()
    while True:
        time.sleep(2)
        now = time.time()
        grown = [t for t in terminals(a.all) if t["size"] > start.get(t["file"], 0)]
        if a.term:
            grown = [t for t in grown if t["term"] == a.term]
        for t in sorted(grown, key=lambda t: t["mtime"], reverse=True):
            with open(t["file"], "rb") as fh:
                fh.seek(start.get(t["file"], 0))
                new = [l for l in clean(fh.read().decode("utf-8", errors="replace")) if l.strip()]
            if len(new) < 2:  # solo el prompt de un terminal recién abierto: aún no hay comando
                continue
            quiet = now - t["mtime"]
            if PROMPT_END.match(new[-1].strip()) and quiet >= 2:
                why = "terminado: el terminal ha vuelto al prompt"
            elif quiet >= a.idle:
                why = f"sin salida nueva desde hace {int(quiet)} s: puede seguir en marcha o esperar una respuesta"
            else:
                continue
            print(f"# {t['title']} [{t['term']}], {why}. Últimas {a.lines} líneas de lo nuevo:\n")
            print("\n".join(new[-a.lines:]))
            return
        if now - t0 > a.timeout:
            print(f"# Sin comando terminado tras {a.timeout} s. Vuelve a lanzar `wait` o pregunta al usuario.")
            sys.exit(2)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["list", "read", "wait"])
    ap.add_argument("which", nargs="?", help="nº de la lista o parte del id del hilo")
    ap.add_argument("--term", help="id del terminal, p. ej. term-2")
    ap.add_argument("--lines", type=int, default=80)
    ap.add_argument("--all", action="store_true", help="incluir terminales de otros proyectos")
    ap.add_argument("--idle", type=int, default=120, help="wait: segundos sin salida para darlo por parado")
    ap.add_argument("--timeout", type=int, default=1700, help="wait: segundos máximos de espera")
    a = ap.parse_args()

    if a.cmd == "wait":
        wait(a)
        return

    ts = terminals(a.all)
    if not ts:
        sys.exit(f"No hay terminales de T3 Code para {HERE}." + ("" if a.all else " Prueba con --all."))
    if a.cmd == "list":
        for i, t in enumerate(ts, 1):
            when = datetime.fromtimestamp(t["mtime"]).strftime("%Y-%m-%d %H:%M")
            print(f"{i:>2}. {when}  {t['title']}  [{t['term']}]  {t['size']} B")
        return

    sel = ts
    if a.which and a.which.isdigit():
        sel = [ts[int(a.which) - 1]] if 0 < int(a.which) <= len(ts) else []
    elif a.which:
        sel = [t for t in ts if a.which.lower() in t["title"].lower()]
    if a.term:
        sel = [t for t in sel if t["term"] == a.term]
    if not sel:
        sys.exit("Ningún terminal coincide. Usa `list` para ver los disponibles.")
    t = sel[0]
    lines = clean(t["file"].read_text(encoding="utf-8", errors="replace"))
    while lines and not lines[-1].strip():
        lines.pop()
    when = datetime.fromtimestamp(t["mtime"]).strftime("%Y-%m-%d %H:%M:%S")
    print(f"# {t['title']} [{t['term']}], última escritura {when}, últimas {a.lines} líneas\n")
    print("\n".join(lines[-a.lines:]))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    main()
