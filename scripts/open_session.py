"""`casectl open`: Claude Code in the project's folder, with its rules and its safety hook, from wherever you are.

It writes nothing: the settings are the ones that `case.py sync` left in the project's folder.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import checks
from case_core import CaseError, Project, Vault, find_project, is_within, scan
from gates import find_task, try_git

FROM_ANOTHER_SESSION = ("CASE_READONLY", "CASE_GEMINI_IMAGES", "CASE_HUB", "CASE_HOST")


def claude_command() -> list[str] | None:
    """How to run claude: CASE_CLAUDE (a path, for tests) or claude on PATH."""
    override = os.environ.get("CASE_CLAUDE", "").strip()
    if override:
        return [sys.executable, override] if override.endswith(".py") else [override]
    found = shutil.which("claude")
    return [found] if found else None


def _git_dir(folder: Path) -> str:
    found = try_git(folder, "rev-parse", "--path-format=absolute", "--git-common-dir") if folder.is_dir() else ""
    return os.path.normcase(found)


def choose(vaults: list[Vault], target: str | None, here: Path) -> tuple[Project, str | None]:
    """(project, task): from a task ID, a slug or the folder you are in, be it the project's or one of its repos."""
    if target and re.fullmatch(r"[A-Za-z][A-Za-z0-9]*-\d{3,}", target):
        prefix = target.upper().rpartition("-")[0]
        if project := next((p for p in scan(vaults)[0] if p.prefix == prefix), None):
            find_task(project, target.upper())  # it says so if there is no such task
            return project, target.upper()
    if target:
        return find_project(target, vaults), None
    projects = scan(vaults)[0]
    if project := next((p for p in projects if is_within(here, p.dir)), None):
        return project, None
    mine = _git_dir(here)  # the same one in every worktree of a repo
    if project := next((p for p in projects for r in p.repos
                        if is_within(here, r.path) or mine and _git_dir(r.path) == mine), None):
        return project, None
    raise CaseError("this folder is not a project nor a repo of one: name the project (casectl open shop) or a task, or "
                    "set this repo up with casectl init")


def open_session(vaults: list[Vault], target: str | None, extra: list[str]) -> int:
    if os.environ.get("CLAUDECODE"):
        raise CaseError("this opens a session for you: run it in your own terminal, not inside another session")
    project, task = choose(vaults, target, Path.cwd().resolve())
    command = claude_command()
    if not command:
        raise CaseError("the claude command was not found; install Claude Code")
    if any("workspace out of date" in line for line in checks.check(vaults, project.slug)):
        # Without its hook and rules, the session would run unguarded.
        raise CaseError(f"the workspace is out of date; run casectl sync --project {project.slug}")
    env = {k: v for k, v in os.environ.items() if k not in FROM_ANOTHER_SESSION} | {"CASE_PROJECT": project.slug}
    print(f"{project.name}: {project.dir}", file=sys.stderr, flush=True)
    # The ID and never the title: on Windows claude may be a .cmd, and cmd.exe would run what a title says after an `&`.
    process = subprocess.Popen([*command, *(["--name", task] if task else []), *extra], cwd=project.dir, env=env)
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:  # Ctrl+C is for Claude Code, which got it too
            continue
