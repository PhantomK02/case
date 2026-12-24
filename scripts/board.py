"""`case.py board`: the open tasks of your projects in the terminal, with what has been checked of each one. Read only."""

from __future__ import annotations

import shutil

import evals
import gates
from case_core import CaseError, Project, Vault, scan
from status import build_status, git_branch

OPEN = ("in_progress", "review", "blocked", "backlog")
CHECKED = ("in_progress", "review")  # the ones with code to look at


def checks(project: Project, task_id: str, seen: dict) -> list[str]:
    """Seal, sabotage and evaluation of a code task, for the code its repo has now. Empty if there is nothing to say.

    Reading a repo with big new files takes long, so it is read only if a result has to be compared with it, and once:
    `seen` keeps what was read, {(repo, base): files}."""
    try:
        _, fm = gates.find_task(project, task_id)
        seals = gates.load_seals(project, task_id)
        if not fm.get("branch") and not seals:
            return []
        repo, _ = gates.task_repo(project, task_id)
    except CaseError:
        return ["not checked: its branch is not the one in the repo"] if project.repos else []
    try:
        seal, last = seals.get(repo.name), gates._sabotages(project, task_id).get(repo.name)
        if not seal and not last and not repo.eval:
            return ["seal none"]
        start = seal["base"] if seal else gates.base_commit(repo.path, repo.base)
        if (repo.path, start) not in seen:
            seen[repo.path, start] = gates.changed_files(repo.path, start)
        files = seen[repo.path, start]
        out = ["seal " + ("none" if not seal else "EXPIRED" if gates.compare(files, seal["files"]) else "valid")]
        if last:
            same = last.get("fingerprint") == gates.fingerprint(start, files)
            out.append("sabotage " + ("of an older version" if not same else "passed" if last.get("exit") == 0 else "NOT passed"))
        if repo.eval:
            result = evals.current(project, repo)
            if evals.missing(project, repo, files):
                out.append(f"evaluation {result['score']:g}, TOO LOW" if result else "evaluation MISSING")
            elif result:
                out.append(f"evaluation {result['score']:g}")
        return out
    except CaseError:
        return ["not checked: git cannot read its repo"]


def board(vaults: list[Vault], only: str | None = None, width: int | None = None) -> str:
    state, width = build_status(vaults, only), max(60, width or shutil.get_terminal_size((110, 24)).columns)
    projects = {p.slug: p for p in scan(vaults)[0]}
    lines: list[str] = []
    seen: dict = {}
    for shown in state["projects"]:
        if shown["state"] == "archived" and not only:
            continue
        project, tasks = projects[shown["slug"]], shown["tasks"]
        on = f"  gates: {', '.join(sorted(project.gates))}" if project.gates else ""
        paused = "" if shown["state"] == "active" else f" ({shown['state']})"
        lines += ["", f"{shown['name']}{paused}  [{shown['vault']}/{shown['slug']}]{on}"]
        lines += [f"  repo {r.name}: {git_branch(r.path) or 'no branch'}" for r in project.repos]
        for status in OPEN:
            mine = sorted((t for t in tasks if t["status"] == status), key=lambda t: t["updated"] or "", reverse=True)
            for i, t in enumerate(mine):
                line = f"  {status if i == 0 else '':12}{t['id']:12}{t['updated'] or '':12}{t['title']}"
                lines.append(line if len(line) <= width else line[:width - 1] + "…")
                found = checks(project, t["id"], seen) if status in CHECKED else []
                if t["pr"]:
                    found.append(f"pull request {t['pr']['number'] or ''} {t['pr']['state']}".replace("  ", " "))
                lines += [f"{'':26}{' · '.join(found)}"] if found else []
        done = sum(t["status"] == "done" for t in tasks)
        if not any(t["status"] in OPEN for t in tasks):
            lines.append("  no open tasks")
        lines += [f"  {done} done"] if done else []
    if state["errors"]:
        lines += ["", f"{len(state['errors'])} file(s) could not be read: case.py check"]
    return "\n".join(lines).strip("\n") or "no projects yet: case.py init"
