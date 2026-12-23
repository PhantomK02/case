"""Genera la capa de Codex a partir de la de Claude, para que las dos digan lo mismo.

    CLAUDE.md                     → AGENTS.md
    plugin/skills/<s>/SKILL.md    → codex/skills/<s>/SKILL.md
    plugin/skills/<s>/references/ → codex/skills/<s>/references/

Antigravity (agy) uses the same codex/skills/ when it is CASE's fallback host.

Los bloques `<!-- solo-claude:<id> -->…<!-- /solo-claude:<id> -->` se sustituyen por la sección
`## <id>` de codex/overrides/<s>.md (o _global.md para CLAUDE.md); si no hay sección, se quitan.
Después se cambian las referencias a CLAUDE.md y skills/ por las de Codex.

Uso:
    python scripts/sync_codex.py           # genera
    python scripts/sync_codex.py --check   # solo comprueba; código 1 si algo está desalineado
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from _vault import ROOT

CLAUDE_SKILLS = ROOT / "plugin" / "skills"
CODEX_SKILLS = ROOT / "codex" / "skills"
OVERRIDES = ROOT / "codex" / "overrides"

BLOCK_RE = re.compile(r"<!-- solo-claude:([\w-]+) -->\n(.*?)<!-- /solo-claude:\1 -->\n?", re.S)
REPLACEMENTS = [("~/.claude/CLAUDE.md", "~/.codex/AGENTS.md"), ("CLAUDE.md", "AGENTS.md"), (".claude/skills/", "codex/skills/"), ("`skills/", "`codex/skills/")]


def load_overrides(name: str) -> dict[str, str]:
    path = OVERRIDES / f"{name}.md"
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    sections: dict[str, str] = {}
    for m in re.finditer(r"^## ([\w-]+)\n(.*?)(?=^## |\Z)", text, re.S | re.M):
        sections[m.group(1)] = m.group(2).strip("\n") + "\n"
    return sections


def transform(text: str, overrides_name: str, source_label: str) -> str:
    text = text.replace("\r\n", "\n")
    overrides = load_overrides(overrides_name)

    def repl(m: re.Match) -> str:
        return overrides.get(m.group(1), "")

    text = BLOCK_RE.sub(repl, text)
    text = re.sub(r"<!-- (?:Fuente de verdad|Source of truth)\..*?-->\n", "", text)
    for old, new in REPLACEMENTS:
        text = text.replace(old, new)
    text = re.sub(r"\n{3,}", "\n\n", text)
    notice = f"<!-- Generated from {source_label} by scripts/sync_codex.py. Do not edit by hand. -->\n"
    if text.startswith("---\n"):  # después del frontmatter del skill
        end = text.index("\n---\n", 4) + 5
        return text[:end] + "\n" + notice + text[end:]
    return notice + "\n" + text


def validate_frontmatter() -> list[str]:
    """El frontmatter de cada skill tiene que ser YAML válido con `name` (= carpeta) y `description`."""
    import yaml

    errors = []
    for skill in sorted(CLAUDE_SKILLS.glob("*/SKILL.md")):
        text = skill.read_text(encoding="utf-8").replace("\r\n", "\n")
        m = re.match(r"---\n(.*?)\n---\n", text, re.S)
        try:
            fm = yaml.safe_load(m.group(1)) if m else None
        except yaml.YAMLError as exc:
            errors.append(f"{skill.parent.name}: frontmatter no es YAML válido ({str(exc).splitlines()[0]}); "
                          "¿hay un ': ' dentro de la descripción?")
            continue
        if not isinstance(fm, dict) or fm.get("name") != skill.parent.name or not fm.get("description"):
            errors.append(f"{skill.parent.name}: el frontmatter necesita `name: {skill.parent.name}` y `description`")
    return errors


def targets() -> list[tuple[Path, Path, str]]:
    pairs = [(ROOT / "CLAUDE.md", ROOT / "AGENTS.md", "_global")]
    for skill in sorted(CLAUDE_SKILLS.glob("*/SKILL.md")):
        name = skill.parent.name
        pairs.append((skill, CODEX_SKILLS / name / "SKILL.md", name))
        for ref in sorted((skill.parent / "references").rglob("*.md")):
            pairs.append((ref, CODEX_SKILLS / name / ref.relative_to(skill.parent), name))
    return pairs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    errors = validate_frontmatter()
    if errors:
        print("Frontmatter inválido (no se genera nada):")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)

    drift = 0
    for src, dst, name in targets():
        label = src.relative_to(ROOT).as_posix()
        out = transform(src.read_text(encoding="utf-8"), name, label)
        current = dst.read_text(encoding="utf-8").replace("\r\n", "\n") if dst.exists() else None
        if current == out:
            continue
        drift += 1
        if args.check:
            print(f"desalineado: {dst.relative_to(ROOT).as_posix()}")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(out, encoding="utf-8", newline="\n")
            print(f"generado: {dst.relative_to(ROOT).as_posix()}")

    expected = {dst for _, dst, _ in targets()}
    for stale in sorted(p for p in CODEX_SKILLS.glob("*/references/**/*.md") if p not in expected):
        print(f"sobra: {stale.relative_to(ROOT).as_posix()} ya no existe en plugin/skills/ (bórralo)")
        drift += args.check

    src_names = {p.parent.name for p in CLAUDE_SKILLS.glob("*/SKILL.md")}
    for orphan in sorted(p.parent.name for p in CODEX_SKILLS.glob("*/SKILL.md")):
        if orphan not in src_names:
            print(f"sobra: codex/skills/{orphan} no existe en plugin/skills/ (bórralo)")
            drift += args.check

    if args.check:
        print("Todo alineado." if not drift else f"{drift} fichero(s) desalineados.")
        sys.exit(1 if drift else 0)
    print("Sin cambios." if not drift else f"{drift} fichero(s) generados.")


if __name__ == "__main__":
    main()
