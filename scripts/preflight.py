"""Two questions with a checkable answer: is a task ready to be implemented, and is its change ready to be committed?

`case.py ready` runs before `developer` starts, and `case.py preflight` before `git-manager` commits. They only read.
"""

from __future__ import annotations

import re

import leaks
from _vault import read_text, split_frontmatter
from case_core import CaseError, Project
from gates import (
    base_commit, base_name, changed_files, checkout, find_task, git, seal_report, task_repo, top_folder, try_git,
)

OPEN_QUESTION = re.compile(r"\[(TO DECIDE|TBD|TODO|POR DECIDIR)\b[^\]]*\]", re.I)
FROM_TEMPLATE = ("What must be true when the task is done, in one or two sentences.",
                 "Proposed design, files or modules affected, interfaces and rejected alternatives.",
                 "Commands that prove the criteria are met, with the expected result.")


def ready(project: Project, task_id: str) -> list[str]:
    """What a code task lacks before someone implements it. It looks at what does not depend on the language of the
    task: its fields, open questions, criteria and text left from the template."""
    path, fm = find_task(project, task_id)
    missing = []
    if fm.get("status") not in ("backlog", "in_progress"):
        missing.append(f"its status is '{fm.get('status', '')}', not backlog or in_progress")
    repo = next((r for r in project.repos if r.name == fm.get("repo")), None)
    repo = checkout(repo, task_id) if repo else None
    branch = str(fm.get("branch") or "")
    if repo is None:
        missing.append(f"repo '{fm.get('repo', '')}' is not one of project.toml")
    elif not try_git(repo.path, "rev-parse", "--git-dir"):
        missing.append(f"repo '{repo.name}' is not a git repo on this disk: {repo.path}")
        repo = None  # nothing else to ask it
    if not branch:
        missing.append("it names no branch")
    elif repo is not None and (current := try_git(repo.path, "branch", "--show-current")) != branch:
        missing.append(f"repo '{repo.name}' is on '{current or '?'}', not on '{branch}': git-manager creates it or switches")
    text = read_text(path)
    skipped = text.count("\n") - split_frontmatter(text)[1].count("\n")
    body = split_frontmatter(text)[1]
    for number, line in enumerate(body.split("\n"), skipped + 1):
        if m := OPEN_QUESTION.search(line):
            missing.append(f"open question in line {number}: {m.group()[:80]}")
        elif line.strip() in FROM_TEMPLATE or line.strip() == "- `command` → expected result":
            missing.append(f"line {number} is still the text of the template")
    if not re.search(r"(?m)^\s*[-*] \[[ xX]\]\s+\S", body):
        missing.append("it has no acceptance criteria (`- [ ] …`)")
    for other in fm.get("depends_on") or []:
        try:
            status = find_task(project, str(other))[1].get("status")
        except CaseError:
            status = "missing"
        if status not in ("done", "superseded"):
            missing.append(f"it depends on {other}, which is '{status}'")
    return missing


def preflight(project: Project, task_id: str, name: str | None = None, base: str | None = None) -> tuple[list[str], list[str]]:
    """(what stops the commit, what to look at before it)"""
    repo, _ = task_repo(project, task_id, name)
    base = base or repo.base or None
    root = top_folder(repo.path)
    stops, notes = [], []
    email = try_git(root, "config", "user.email")
    if not project.commit_email:
        stops.append("project.toml has no commit_email: ask the user which one to use")
    elif email.lower() != project.commit_email.lower():
        stops.append(f"git would commit as '{email}': the user has to run "
                     f'git -C "{repo.path.as_posix()}" config user.email "{project.commit_email}"')
    task_mark = re.compile(rf"\b{re.escape(project.prefix)}-\d{{3,}}\b", re.I)
    branch = try_git(root, "branch", "--show-current")
    if not branch:
        stops.append("the repo is not on a branch")
    elif task_mark.search(branch):
        stops.append(f"the branch name '{branch}' carries a task ID")
    elif branch == (base_name(root, base) or "").removeprefix("origin/"):
        notes.append(f"this is the base branch ('{branch}')")
    start = base_commit(root, base)
    if base_name(root, base):
        for entry in git(root, "log", "--format=%h%x1f%B%x1e", f"{start}..HEAD").split("\x1e"):
            commit, _, message = entry.strip().partition("\x1f")
            if task_mark.search(message) or re.search(r"(?im)^co-authored-by:", message):
                stops.append(f"commit {commit} carries a task ID or a Co-Authored-By trailer")
    files = changed_files(root, start)
    if not files:
        stops.append(f"'{repo.name}' has no change")
    found = leaks.scan(root, start, files)
    stops += leaks.describe([f for f in found if f[3]])
    notes += leaks.describe([f for f in found if not f[3]])
    code, report = seal_report(project, task_id, name, base)
    if code:
        state = next((line for line in report.split("\n") if line.startswith("seal:")), "seal: none")
        (stops if "seal" in project.gates else notes).append(state)
    return stops, notes
