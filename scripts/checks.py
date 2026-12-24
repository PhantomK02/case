"""`case.py check`, `verify` and `accept`: is the project in order, do its tests pass, is the task done?"""

from __future__ import annotations

import re
import sys

import codex_review
from _vault import parse_frontmatter, read_text
from case_core import (
    AGENTS, TASK_STATUSES, CaseError, Project, Vault, clear_live_status, find_project, load_codex, load_gemini,
    scan, write_live_status,
)
from plugin_setup import _read_json, plugin_problem
from status import DATE_RE, git_branch
from workspace import (
    GEMINI_MARK, GENERATED_MARK, agy_command, agy_hooks, agy_skills, claude_md_for, gemini_md_for, settings_for,
)



def task_problems(project: Project) -> list[str]:
    """Frontmatter problems in the project's tasks, against docs/conventions.md."""
    problems = []
    folder = project.dir / "tasks"
    ids: dict[str, str] = {}
    listed = listed_states(project)
    for f in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        fm = parse_frontmatter(read_text(f))
        where = f"{project.slug}: tasks/{f.name}"
        if fm is None:
            problems.append(f"{where}: no frontmatter")
            continue
        tid = fm.get("id", "")
        if not re.fullmatch(rf"{re.escape(project.prefix)}-\d{{3,}}", tid):
            problems.append(f"{where}: id '{tid}' is not {project.prefix}-NNN")
        elif not f.name.startswith(tid + "-") and f.stem != tid:
            problems.append(f"{where}: file name does not start with its id {tid}")
        elif tid in ids:
            problems.append(f"{where}: id {tid} is also used by {ids[tid]}")
        ids.setdefault(tid, f.name)
        if fm.get("status") not in TASK_STATUSES:
            problems.append(f"{where}: status '{fm.get('status', '')}' is not one of {', '.join(TASK_STATUSES)}")
        if fm.get("priority", "medium") not in ("low", "medium", "high"):
            problems.append(f"{where}: priority '{fm.get('priority')}' is not low, medium or high")
        for key in ("created", "updated"):
            if not DATE_RE.match(fm.get(key, "")):
                problems.append(f"{where}: {key} is not a YYYY-MM-DD date")
        if fm.get("status") == "superseded" and not fm.get("superseded_by"):
            problems.append(f"{where}: superseded tasks need superseded_by")
        repo = fm.get("repo", "")
        if repo and repo not in {r.name for r in project.repos}:
            problems.append(f"{where}: repo '{repo}' is not in project.toml")
        if fm.get("status") not in ("backlog", "in_progress", "blocked", "review"):
            continue  # closed tasks keep what was true in their day
        if fm.get("agent") and fm["agent"] not in AGENTS:
            problems.append(f"{where}: agent '{fm['agent']}' is not one of {', '.join(AGENTS)}")
        if listed is not None and tid not in listed:
            problems.append(f"{where}: it is not in the tasks table of project.md")
        elif listed is not None and listed.get(tid) and fm["status"] not in listed[tid]:
            problems.append(f"{where}: it is '{fm['status']}', but project.md says '{sorted(listed[tid])[0]}'")
    return problems



def listed_states(project: Project) -> dict[str, set[str]] | None:
    """{task ID: states written in its row} from the tables of project.md; None if there is no such file."""
    index = project.dir / "project.md"
    rows: dict[str, set[str]] = {}
    for line in read_text(index).split("\n") if index.is_file() else []:
        cells = [c.strip().strip("`*").lower() for c in line.strip().strip("|").split("|")] if line.lstrip().startswith("|") else []
        if cells and (m := re.search(rf"\b{re.escape(project.prefix)}-\d{{3,}}\b", cells[0], re.I)):
            rows.setdefault(m.group().upper(), set()).update(c for c in cells[1:] if c in TASK_STATUSES)
    return rows if index.is_file() else None

VERIFY_LIMIT = 1400



def _hidden(project: Project, repo, timeout: int, lines: list[str]) -> bool:
    if not repo.holdout_command:
        return True
    import gates
    ok, text = gates.run_holdout(project, repo, timeout)
    lines.append(f"{'PASS' if ok else 'FAIL'} {text}")
    return ok



def verify(project: Project, task_id: str | None = None, timeout: int = 280) -> tuple[int, str]:
    """Run each repo's test_command (or only the task's repo). No model, no network of its own."""
    import subprocess
    repos = project.repos
    if task_id:
        files = [f for f in (project.dir / "tasks").glob(f"{task_id}-*.md")] + [
            f for f in (project.dir / "tasks").glob(f"{task_id}.md")]
        if not files:
            raise CaseError(f"unknown task {task_id} in project '{project.slug}'")
        repo_name = (parse_frontmatter(read_text(files[0])) or {}).get("repo", "")
        if repo_name:
            repos = [r for r in project.repos if r.name == repo_name]
            if not repos:
                return 1, f"FAIL {task_id}: repo '{repo_name}' is not in project.toml"
    if not repos:
        return 0, f"{project.slug}: no repos to verify"
    import gates
    lines, failed = [], False
    for r in [gates.checkout(r, task_id) for r in repos]:
        branch = git_branch(r.path) or "?"
        if not r.path.is_dir():
            failed = True
            lines.append(f"FAIL {r.name}: repo folder not found")
            continue
        if not r.test_command:
            lines.append(f"SKIP {r.name} ({branch}): no test_command in project.toml")
            failed |= not _hidden(project, r, timeout, lines)
            continue
        started_at = write_live_status(project.slug, "developer", "verify",
                                       f"Ejecutando tests de {r.name}…", task=task_id)
        try:
            res = subprocess.run(r.test_command, shell=True, cwd=r.path, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=timeout)
            ok, tail = res.returncode == 0, (res.stdout + res.stderr).strip().splitlines()[-8:]
        except subprocess.TimeoutExpired:
            ok, tail = False, [f"timed out after {timeout} s"]
        finally:
            clear_live_status(project.slug, agent="developer", task=task_id, started_at=started_at)
        failed |= not ok
        lines.append(f"{'PASS' if ok else 'FAIL'} {r.name} ({branch}): {r.test_command}")
        if not ok:
            lines += [f"  {line[:160]}" for line in tail]
        failed |= not _hidden(project, r, timeout, lines)
    text = "\n".join(lines)
    if len(text) > VERIFY_LIMIT:
        text = text[:VERIFY_LIMIT].rsplit("\n", 1)[0] + "\n  …"
    return (1 if failed else 0), text


def accept(project: Project, task_id: str, yes: bool) -> int:
    """The user accepts a task in review. The safety hook does not let an agent run it."""
    import gates
    path, fm = gates.find_task(project, task_id)
    print(f"{task_id}: {fm.get('title', '')} ({fm.get('status', '')})")
    if fm.get("repo") or len(project.repos) == 1:
        try:
            print(gates.seal_report(project, task_id)[1])
        except CaseError as exc:
            print(f"seal: not checked ({exc})")
    if fm.get("status") == "review":
        print("\n".join(gates.summary(project, task_id)))
    pending, ticked = gates.criteria(path)
    if fm.get("status") == "review" and (pending or not ticked):
        if pending:
            print(f"{len(pending)} criteria not ticked:", *(f"  - [ ] {line}" for line in pending), sep="\n")
        else:
            print("no acceptance criteria found (`- [x] …`): nothing says what was checked")
        if yes or not sys.stdin.isatty():
            raise CaseError("--yes only accepts a task with all its criteria ticked: tick them in the task, or run this in "
                            "your own terminal without --yes")
        if input(f"Type {task_id} to accept it anyway: ").strip().upper() != task_id.upper():
            print("not accepted")
            return 1
    elif fm.get("status") == "review" and not yes:
        if not sys.stdin.isatty():
            raise CaseError("run it in your own terminal, or confirm with --yes")
        if input("Accept it and mark it as done? [y/N] ").strip().lower() not in ("y", "yes", "s", "si", "sí"):
            print("not accepted")
            return 1
    print(f"done: {gates.set_done(project, task_id)}")
    import worktrees
    try:
        if gates.worktree_folder(gates.repo_of(project, task_id, fm), task_id).is_dir():
            print(worktrees.remove(project, task_id))
    except CaseError as exc:  # it may hold work, or the task has no repo: accepted all the same
        if project.repos and "names no repo" not in str(exc):
            print(exc)
    return 0


def check(vaults: list[Vault], only: str | None = None) -> list[str]:
    projects, errors = scan(vaults)
    problems = [f"[{v}] {m}" for v, m in errors]
    if only is not None:
        projects = [find_project(only, vaults)]
        problems = [line for line in problems if f"'{only}'" in line or f"/{only}/" in line]
    for p in projects:
        problems += [f"[{p.vault.id}] {line}" for line in task_problems(p)]
        for r in p.repos:
            if not r.path.is_dir():
                problems.append(f"[{p.vault.id}] {p.slug}: repo '{r.name}' not found")
        settings = p.dir / ".claude" / "settings.json"
        agy = p.dir / ".agents" / "hooks.json"
        skills = p.dir / ".agents" / "skills.json"
        cmd, gmd = p.dir / "CLAUDE.md", p.dir / "GEMINI.md"
        if (_read_json(settings) != settings_for(p) or _read_json(agy) != agy_hooks() or _read_json(skills) != agy_skills()
                or not cmd.exists() or (GENERATED_MARK in read_text(cmd) and read_text(cmd) != claude_md_for(p))
                or not gmd.exists() or (GEMINI_MARK in read_text(gmd) and read_text(gmd) != gemini_md_for(p))):
            problems.append(f"[{p.vault.id}] {p.slug}: workspace out of date; run case.py sync --project {p.slug}")
    import history
    problems += [f"[{v.id}] history: {p}" for v in vaults if only is None and (p := history.last_error(v))]
    plugin = plugin_problem()
    if plugin:
        problems.append(f"[plugin] {plugin}")
    if load_gemini() and not agy_command():
        problems.append("[gemini] config.toml has [gemini] but the agy command was not found; install Antigravity "
                        "or remove [gemini] (CASE then works with one model family)")
    if load_codex() and not codex_review.codex_command():
        problems.append("[codex] config.toml has [codex] but the codex command was not found; install the Codex CLI or "
                        "remove [codex]")
    return problems
