"""Shared helpers for the engine scripts: paths and markdown frontmatter (standard library, PyYAML optional)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

IGNORED_PARTS = {"__pycache__", ".obsidian", ".git", "node_modules", ".trash"}

try:  # salida UTF-8 también en la consola de Windows
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass


def is_ignored(path: Path) -> bool:
    """Copias de conflicto de OneDrive, cachés y carpetas de herramientas."""
    if "safeBackup" in path.name or path.name.startswith("~$") or path.name == "desktop.ini":
        return True
    return any(part in IGNORED_PARTS for part in path.parts)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")


_FM_RE = re.compile(r"\A---\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)


def split_frontmatter(text: str) -> tuple[str | None, str]:
    m = _FM_RE.match(text)
    if not m:
        return None, text
    return m.group(1), text[m.end():]


def _simple_yaml(raw: str) -> dict:
    """Parser mínimo para frontmatter plano (clave: valor y listas [a, b]) si no hay PyYAML."""
    data: dict = {}
    for line in raw.split("\n"):
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*?)\s*$", line)
        if not m:
            continue
        key, value = m.groups()
        if value.startswith("[") and value.endswith("]"):
            items = [v.strip().strip("'\"") for v in value[1:-1].split(",")]
            data[key] = [v for v in items if v]
        else:
            data[key] = value.strip("'\"")
    return data


def parse_frontmatter(text: str) -> dict | None:
    """Devuelve el frontmatter con todos los escalares como texto (None si no hay)."""
    raw, _ = split_frontmatter(text)
    if raw is None:
        return None
    try:
        import yaml

        data = yaml.load(raw, Loader=yaml.BaseLoader)  # todo como str: sin conversión de fechas
        return data if isinstance(data, dict) else {}
    except ImportError:
        return _simple_yaml(raw)
    except Exception as exc:  # YAML inválido
        return {"__error__": str(exc)}
