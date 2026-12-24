"""A folder of its own for a task's branch (`git worktree`), so that two tasks can be worked on at once.

It lives in `<repo>/.claude/worktrees/<ID>`, where Claude Code keeps its own: inside the repo, so the safety hook and the
permissions of the session already cover it. gates.checkout() makes the tests, the seal and the review look there.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import gates
from case_core import CaseError, Project, Repo
from leaks import is_secret_file

MAIN_NAMES = ("origin/main", "origin/master", "main", "master", "develop")


def _exists(repo: Path, ref: str) -> bool:
    return bool(gates.try_git(repo, "rev-parse", "--verify", "--quiet", ref))


def _start(repo: Repo, base: str | None) -> str:
    """The branch a new one starts from. Unlike gates.base_name, it may be the one the repo is on."""
    found = base or repo.base or gates.try_git(repo.path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return found or next((name for name in MAIN_NAMES if _exists(repo.path, name)), "HEAD")


def _ignore(repo: Repo) -> None:
    """Keep the folder out of `git status` without touching a file of the repo: in .git/info/exclude."""
    if gates.try_git(repo.path, "check-ignore", f"{gates.WORKTREES}/x"):
        return
    exclude = Path(gates.git(repo.path, "rev-parse", "--git-path", "info/exclude").strip())
    exclude = exclude if exclude.is_absolute() else repo.path / exclude
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    with open(exclude, "w", encoding="utf-8", newline="\n") as f:
        f.write(text + ("" if not text or text.endswith("\n") else "\n") + f"{gates.WORKTREES}/\n")


def _name_branch(path: Path, branch: str) -> None:
    """Write the branch in the task, where the seal and the review look for it."""
    with open(path, encoding="utf-8", newline="") as f:  # keep the file's own line endings
        text = f.read()
    cut = text.index("---", text.index("---") + 3) if text.lstrip("\ufeff").startswith("---") else 0
    front, count = re.subn(r"(?m)^branch:[^\r\n]*", lambda _: f"branch: {branch}", text[:cut], count=1)
    if not count:
        front = f"{front}branch: {branch}" + ("\r\n" if "\r\n" in text else "\n")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(front + text[cut:])


def _left_out(repo: Repo) -> list[str]:
    """What the repo's folder has and git does not keep, so the new folder lacks it: .env, .venv, node_modules…"""
    names = gates.try_git(repo.path, "ls-files", "-o", "-i", "--exclude-standard", "--directory").splitlines()
    boring = re.compile(r"(^|/)(__pycache__|\.pytest_cache|\.ruff_cache|\.mypy_cache|\.claude)/|\.(pyc|log)$")
    return [n for n in names if not boring.search(n)]


def create(project: Project, task_id: str, branch: str | None = None, base: str | None = None) -> list[str]:
    """Create the task's folder. Returns what to tell; the first line is its path."""
    path, fm = gates.find_task(project, task_id)
    if fm.get("status") in ("done", "superseded"):
        raise CaseError(f"{task_id} is '{fm['status']}': there is nothing to work on")
    repo = gates.repo_of(project, task_id, fm)
    folder = gates.worktree_folder(repo, task_id)
    if (folder / ".git").exists():
        return [str(gates.checkout(repo, task_id).path), "it was already there"]
    own = str(fm.get("branch") or "")
    if branch and own and branch != own:
        raise CaseError(f"the branch of {task_id} is '{own}', not '{branch}'")
    branch = branch or own
    if not branch:
        raise CaseError(f"{task_id} names no branch: give one with --branch, in the style of the repo")
    if re.search(rf"\b{re.escape(project.prefix)}-\d{{3,}}\b", branch, re.I):
        raise CaseError(f"'{branch}' has a task id: the link between both is in the task, not in the branch")
    if not gates.try_git(repo.path, "check-ref-format", "--branch", branch):
        raise CaseError(f"'{branch}' is not a valid branch name")
    if branch == gates.try_git(repo.path, "branch", "--show-current"):
        raise CaseError(f"the folder of '{repo.name}' is on '{branch}', and git allows a branch in one folder only: "
                        "switch that folder to another branch first")
    if _exists(repo.path, f"refs/heads/{branch}"):
        told, options, at = f"branch '{branch}', which already existed", [], branch
    elif _exists(repo.path, f"refs/remotes/origin/{branch}"):
        told, options, at = f"branch '{branch}', from the remote", ["--track", "-b", branch], f"origin/{branch}"
    else:
        start = _start(repo, base)
        told, options, at = f"new branch '{branch}', from '{start}'", ["--no-track", "-b", branch], start
    _ignore(repo)
    gates.git(repo.path, "worktree", "add", "-q", *options, str(folder), at)
    if not own:
        _name_branch(path, branch)
    lines = [str(gates.checkout(repo, task_id).path), told]
    if missing := _left_out(repo):
        lines.append("not there, because git does not keep it: " + ", ".join(missing[:8])
                     + (f" and {len(missing) - 8} more" if len(missing) > 8 else ""))
    return lines


def _would_lose(repo: Repo, folder: Path) -> list[str]:
    """What is only in this folder. Empty: it can go."""
    out = []
    if changed := gates.git(folder, "status", "--porcelain", "-z", "--untracked-files=all").strip("\0"):
        out.append(f"{len(changed.split(chr(0)))} change(s) without a commit")
    bases = [b for b in (repo.base, *MAIN_NAMES) if b and _exists(folder, b)]
    if commits := gates.git(folder, "rev-list", "HEAD", "--not", "--remotes", *bases).split():
        out.append(f"{len(commits)} commit(s) not pushed")
    top = gates.top_folder(repo.path)
    ignored = gates.git(folder, "ls-files", "-z", "-o", "-i", "--exclude-standard").split("\0")
    # Folders that git ignores (node_modules, .venv…) are made again; a loose file such as .env may not be.
    whole = gates.git(folder, "ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory").split("\0")
    loose = {n for n in whole if n and not n.endswith("/")} | {n for n in ignored if n and is_secret_file(n)}
    mine = [n for n in sorted(loose) if not _same(folder / n, top / n)]
    if mine:
        out.append("file(s) that git ignores and are only here: " + ", ".join(mine[:5])
                   + (f" and {len(mine) - 5} more" if len(mine) > 5 else ""))
    return out


def _same(one: Path, other: Path) -> bool:
    try:
        return one.read_bytes() == other.read_bytes()
    except OSError:
        return False


def remove(project: Project, task_id: str) -> str:
    """Remove the task's folder, never its branch, and only if nothing is lost."""
    _, fm = gates.find_task(project, task_id)
    repo = gates.repo_of(project, task_id, fm)
    folder = gates.worktree_folder(repo, task_id)
    if not (folder / ".git").exists():
        raise CaseError(f"{task_id} has no folder of its own")
    if lost := _would_lose(repo, folder):
        raise CaseError(f"{folder} stays: it has {'; '.join(lost)}")
    if Path.cwd().resolve().is_relative_to(folder.resolve()):
        os.chdir(repo.path)  # Windows does not delete the folder a program is in
    gates.git(repo.path, "worktree", "remove", str(folder))
    return f"removed {folder}; its branch stays"


def listing(project: Project) -> list[str]:
    lines = []
    for repo in project.repos:
        root = repo.path / gates.WORKTREES
        for folder in sorted(root.iterdir()) if root.is_dir() else []:
            if not (folder / ".git").exists() or not folder.name.startswith(f"{project.prefix}-"):
                continue  # another one, made by Claude Code
            try:
                state = "; ".join(_would_lose(repo, folder)) or "nothing only here"
            except CaseError as exc:
                state = str(exc)
            lines.append(f"{folder.name}  {gates.try_git(folder, 'branch', '--show-current') or 'no branch'}  {folder}\n  {state}")
    return lines or ["no task has a folder of its own"]
