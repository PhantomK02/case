"""Copia los skills de codex/skills/ al directorio de skills de Codex (~/.codex/skills por defecto).

Uso:
    python scripts/install_codex_skills.py [--prefix kb-] [--dest RUTA] [--dry-run]

Con --prefix, cada skill se instala como <prefijo><nombre> (también en su campo `name`), por si
choca con otro skill instalado. Ejecuta antes `python scripts/sync_codex.py`.
"""

from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path

from _vault import ROOT


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prefix", default="")
    ap.add_argument("--dest", type=Path, default=Path.home() / ".codex" / "skills")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    src_root = ROOT / "codex" / "skills"
    for src in sorted(src_root.glob("*/SKILL.md")):
        name = args.prefix + src.parent.name
        dst = args.dest / name
        print(f"{src.parent.relative_to(ROOT).as_posix()} → {dst}")
        if args.dry_run:
            continue
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src.parent, dst)
        if args.prefix:
            skill = dst / "SKILL.md"
            text = skill.read_text(encoding="utf-8")
            skill.write_text(re.sub(r"(?m)^name:\s*.*$", f"name: {name}", text, count=1), encoding="utf-8")


if __name__ == "__main__":
    main()
