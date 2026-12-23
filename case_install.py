"""`uvx --from git+https://github.com/PhantomK02/case casectl init`: install CASE without cloning it by hand.

The engine cannot live where uvx or pipx leave a package: that folder is a cache, and the safety hook of every project
points at the engine. So this puts a git clone in ~/.case/engine, and hands every command over to it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = "https://github.com/PhantomK02/case.git"


def engine() -> Path:
    return Path.home() / ".case" / "engine"


def install(source: str = SOURCE) -> Path:
    """The engine's folder, cloned if it is not there yet. An unfinished clone is never left in its place."""
    target = engine()
    if (target / "scripts" / "case.py").is_file():
        return target
    if target.exists():
        raise SystemExit(f"casectl: {target} exists and is not CASE. Move it and run this again")
    if not shutil.which("git"):
        raise SystemExit("casectl: git is needed")
    print(f"Installing CASE in {target}", flush=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix="new-", ignore_cleanup_errors=True) as tmp:
        clone = Path(tmp) / "engine"
        if subprocess.run(["git", "clone", "--quiet", source, str(clone)]).returncode:
            raise SystemExit("casectl: the download failed, and nothing was installed")
        os.replace(clone, target)
    return target


def main() -> int:
    script = install() / "scripts" / "case.py"
    # Not this interpreter if it is the one of a temporary environment, but the one it was made from
    python = getattr(sys, "_base_executable", None) or sys.executable
    return subprocess.run([python, str(script), *sys.argv[1:]]).returncode


if __name__ == "__main__":
    sys.exit(main())
