"""Old versions of a project's folder, kept on this machine: `case.py history`.

Each project of a vault with `history` in config.toml has its own git store there, outside the vault: a folder deleted by
mistake does not take its history with it, and no git command run in a project can reach it. A version is saved at the
end of each Claude Code turn that changed something. Files over 1 MB, secrets and code repos are left out. It has no
remote. It undoes mistakes; it is no backup of the disk.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from case_core import ENGINE, CaseError, Project, Vault, config_path, is_within, load_vaults, scan
from leaks import is_secret_file

BIGGEST = 1_000_000  # bytes
WAIT = 10  # seconds for another save to finish
SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__"}
OPTIONS = ("core.bare=false", "core.autocrlf=false", "core.safecrlf=false", "core.longpaths=true", "core.quotepath=off",
           "core.excludesFile=", "core.attributesFile=", "commit.gpgsign=false", "user.name=CASE history", "user.email=history@localhost")


def store(project: Project) -> Path:
    if not project.vault.history:
        raise CaseError(f"vault '{project.vault.id}' keeps no history. To turn it on: casectl history --on {project.vault.id}")
    return project.vault.history / f"{project.slug}.git"


def _git(project: Project, *args: str, stdin: str = "", ok: tuple[int, ...] = (0,)) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    where = store(project)
    options = [x for o in (*OPTIONS, f"core.hooksPath={where / 'hooks'}") for x in ("-c", o)]
    places = [] if args[0] == "init" else [f"--git-dir={where}", f"--work-tree={project.dir}"]
    res = subprocess.run(["git", *places, *options, *args], cwd=project.dir, env=env,
                         input=stdin.encode("utf-8", "surrogateescape"), capture_output=True, timeout=120)
    out, err = (raw.decode("utf-8", "surrogateescape") for raw in (res.stdout, res.stderr))
    if res.returncode not in ok:
        raise CaseError(f"history: git {args[0]} failed: {(err or out).strip()[:300]}")
    return out


def _is_link(path: Path) -> bool:
    """A symbolic link or, on Windows, a junction, which `is_symlink` does not see: both may lead out of the project."""
    return path.is_symlink() or getattr(os.lstat(path), "st_reparse_tag", 0) == 0xA0000003


def files(root: Path) -> list[str]:
    """What is worth keeping: everything but big files, secrets, code repos and what tools generate."""
    out = []
    for folder, subs, names in os.walk(root):
        here = Path(folder)
        subs[:] = [s for s in subs if s not in SKIP and not _is_link(here / s) and not (here / s / ".git").exists()]
        for name in names:
            path = here / name
            try:
                if not is_secret_file(path.relative_to(root)) and not _is_link(path) and path.stat().st_size <= BIGGEST:
                    out.append(path.relative_to(root).as_posix())
            except OSError:  # deleted meanwhile
                continue
    return out


def _errors(vault: Vault) -> Path:
    return vault.history / "last-error.txt"


def last_error(vault: Vault) -> str | None:
    """Why the last version could not be saved, if so. For `case.py check`: the hook that saves shows nothing."""
    try:
        return _errors(vault).read_text(encoding="utf-8").strip() if vault.history else None
    except OSError:
        return None


def save(project: Project, message: str = "end of a turn") -> bool:
    """Save a version. False if nothing changed since the last one."""
    try:
        done = _save(project, message)
    except (CaseError, OSError, subprocess.SubprocessError) as exc:
        if project.vault.history and project.vault.history.is_dir():
            _errors(project.vault).write_text(f"{datetime.now():%Y-%m-%d %H:%M} {project.slug}: {exc}\n", encoding="utf-8")
        raise
    _errors(project.vault).unlink(missing_ok=True)
    return done


@contextmanager
def _turn(where: Path):
    """One save at a time: two sessions of a project may end their turns together."""
    lock, limit = where.with_suffix(".lock"), time.time() + WAIT
    where.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
            break
        except (FileExistsError, PermissionError):  # on Windows, also while the other one deletes it
            try:
                if time.time() - lock.stat().st_mtime > 600:  # left by a run that was cut off
                    lock.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.time() > limit:
                raise CaseError(f"another save of this history has not finished ({lock})") from None
            time.sleep(0.1)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def _save(project: Project, message: str) -> bool:
    with _turn(store(project)):
        return _save_alone(project, message)


def _save_alone(project: Project, message: str) -> bool:
    where = store(project)
    if not (where / "HEAD").exists():
        _git(project, "init", "-q", "--bare", "--template=", str(where))
        (where / "hooks").mkdir(exist_ok=True)
        (where / "hooks" / "pre-push").write_text("#!/bin/sh\necho 'CASE history never leaves this machine' >&2\nexit 1\n")
        (where / "hooks" / "pre-push").chmod(0o755)
    lock = where / "index.lock"
    if lock.exists() and time.time() - lock.stat().st_mtime > 600:  # left by a run that was cut off
        lock.unlink(missing_ok=True)
    kept = {f for f in _git(project, "ls-files", "-z").split("\0") if f}
    now = files(project.dir)
    gone = [f for f in kept if not os.path.lexists(project.dir / f)]
    _git(project, "update-index", "-z", "--add", "--remove", "--replace", "--stdin", stdin="".join(f"{f}\0" for f in [*gone, *now]))
    first = not _git(project, "rev-parse", "-q", "--verify", "HEAD", ok=(0, 1)).strip()
    if not (now if first else _git(project, "diff-index", "--cached", "--name-only", "HEAD").strip()):
        return False
    _git(project, "commit", "-q", "-m", message)
    return True


def _inside(project: Project, raw: str) -> str:
    """A path given by the user, relative to the project's folder."""
    for base in (Path.cwd(), project.dir):
        path = Path(os.path.abspath(base / raw))
        if is_within(path, project.dir) and path != project.dir:
            return path.relative_to(project.dir).as_posix()
    raise CaseError(f"{raw} is not inside the folder of '{project.slug}'")


def restore(project: Project, path: str, version: str | None) -> str:
    """Bring a file or folder back. The current state is saved first, so this can be undone too."""
    save(project, f"before restoring {path}")
    spec = f":(literal){path}"
    if not version:
        touched = _git(project, "rev-list", "--max-count=2", "HEAD", "--", spec).split()
        if not touched:
            raise CaseError(f"the history has no version of {path}")
        if (project.dir / path).exists():
            if len(touched) < 2:
                raise CaseError(f"the history has only the current version of {path}")
            version = touched[1]
        else:
            version = f"{touched[0]}^"  # the version before the one that deleted it
    elif not re.fullmatch(r"[0-9a-f]{4,40}", version):
        raise CaseError(f"'{version}' is not a version of the list")
    _git(project, "restore", f"--source={version}", "--worktree", "--", spec)
    save(project, f"restored {path}")
    return _git(project, "log", "-1", "--format=%h, %ad", "--date=format:%Y-%m-%d %H:%M", version).strip()


def command(project: Project, path: str | None, save_now: bool, bring_back: bool, version: str | None) -> int:
    path = _inside(project, path) if path else None
    if bring_back:
        if not path:
            raise CaseError("say which file or folder to restore")
        print(f"restored {path} from {restore(project, path, version)}. The state before this is in the history too")
        return 0
    if save_now:
        print("saved" if save(project, "saved by hand") else "nothing new to save")
        return 0
    if not (store(project) / "HEAD").exists():
        print("no version saved yet")
        return 0
    text = _git(project, "log", "--max-count=20", "--format=%n%h  %ad  %s", "--date=format:%Y-%m-%d %H:%M", "--name-status",
                *(["--", f":(literal){path}"] if path else []))
    shown = []
    for block in re.split(r"\n\n(?=[0-9a-f]{7,} )", text.strip()):
        lines = [line for line in block.splitlines() if line]
        shown += lines[:9] + ([f"… and {len(lines) - 9} more"] if len(lines) > 9 else [])
    print("\n".join(shown) or "no version of it")
    return 0


def turn_on(vaults: list[Vault], vault_id: str, folder: str | None) -> int:
    """Add `history` to the vault in config.toml and save the first version of its projects."""
    vault = next((v for v in vaults if v.id == vault_id), None)
    if vault is None:
        raise CaseError(f"unknown vault '{vault_id}'. Vaults: {', '.join(v.id for v in vaults)}")
    if not vault.history:
        target = Path(folder).expanduser().resolve() if folder else vault.path.parent / "case-history" / vault.id
        if is_within(target, ENGINE):
            raise CaseError("keep the history outside the CASE engine")
        config = config_path()
        old = config.read_bytes()
        text = old.decode("utf-8")
        end = "\r\n" if "\r\n" in text else "\n"
        tables = re.split(r"(?m)^(?=[ \t]*\[)", text)
        mine = [i for i, t in enumerate(tables) if re.match(r"\s*\[\[\s*vaults\s*\]\]", t)
                and re.search(rf"(?m)^\s*id\s*=\s*[\"']{re.escape(vault.id)}[\"']", t)]
        if len(mine) != 1:
            raise CaseError(f'add this under the vault in {config.name}: history = "{target.as_posix()}"')
        tables[mine[0]] = re.sub(r"(?m)^([ \t]*id[ \t]*=[^\r\n]*)", lambda m: f'{m.group(1)}{end}history = "{target.as_posix()}"',
                                 tables[mine[0]], count=1)
        config.write_bytes("".join(tables).encode("utf-8"))
        try:
            vaults = load_vaults()
            vault = next(v for v in vaults if v.id == vault_id)
            if vault.history != target:
                raise CaseError(f"{config.name} could not be changed")
        except CaseError:
            config.write_bytes(old)
            raise
    for project in scan([vault])[0]:
        save(project, "first version")
        print(f"{project.slug}: {len(files(project.dir))} files in the history")
    print(f"History of '{vault.id}' in {vault.history}. It is saved at the end of each Claude Code turn. Files over 1 MB and "
          "secrets are not in it")
    return 0
