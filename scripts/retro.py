"""`case.py retro`: what has gone wrong more than once in a project, from the records in `.case/`. No model, read only."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from case_core import Project
from gates import RECORDS

LEAST = 2  # cases behind a proposal: once is an accident

# What to change so that agents stop trying it. Never "allow it": a control that blocks is doing its work.
ADVICE = {
    "secrets": "say in the project's rules how to run the program without opening its `.env`, and which `.env.example` to read",
    "commit with a secret": "say in the project's rules where credentials go, and keep that file in `.gitignore`",
    "commit without a seal": "say in the project's rules that a change is reviewed and sealed before its commit",
    "outside the project": "say in the project's rules where temporary files go and which folders it uses",
    "another project": "say in the project's rules what belongs to the other project, so that they ask you to open a session there",
    "accept a task": "say in the project's rules that finished work stays in `review`",
    "project settings": "say in the project's rules that changes to the settings are shown to you, not made",
    "force push": "say in the project's rules how a branch that is already pushed gets corrected",
}


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _repos(project: Project, kind: str) -> list[tuple[str, str, dict]]:
    """(task, repo, record) of every task with a record of this kind."""
    found = []
    for file in sorted((project.dir / RECORDS / kind).glob("*.json")):
        repos = _json(file).get("repos")
        found += [(file.stem, name, r) for name, r in repos.items() if isinstance(r, dict)] if isinstance(repos, dict) else []
    return found


def blocks(project: Project, since: date) -> dict[str, list[str]]:
    """{rule: the date of each call it blocked}."""
    found: dict[str, list[str]] = defaultdict(list)
    try:
        lines = (project.dir / RECORDS / "blocks.jsonl").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return found
    for line in lines:
        try:
            entry = json.loads(line)
            day, rule = date.fromisoformat(entry["date"]), entry["rule"]
        except (ValueError, KeyError, TypeError):
            continue  # a line cut short by a session that was closed
        if day >= since and isinstance(rule, str):
            found[rule].append(day.isoformat())
    return found


def unnoticed(project: Project) -> dict[str, list[str]]:
    """{file: the tasks whose tests did not notice a fault in it, or never load it}."""
    found: dict[str, list[str]] = defaultdict(list)
    for task, repo, record in _repos(project, "sabotage"):
        section = ""
        for line in str(record.get("report", "")).splitlines():
            if not line.startswith("  "):
                section = line
            elif section.startswith(("The tests still pass", "The tests never load")):
                path = re.sub(r":\d+: .*$", "", line.strip())
                if task not in found[f"{repo}: {path}"]:
                    found[f"{repo}: {path}"].append(task)
    return found


def retro(project: Project, days: int = 30, today: date | None = None) -> str:
    since = (today or date.today()) - timedelta(days=days)
    stopped, gaps = blocks(project, since), unnoticed(project)
    tried = _repos(project, "sabotage")
    failed = sorted({t for t, _, r in tried if r.get("exit") == 1})
    refused = sorted({t for t, _, r in _repos(project, "reviews") if r.get("verdict") == "changes requested"})
    lines = [f"{project.name}: what the records say. Nothing is changed", "", f"Calls the hook blocked since {since.isoformat()}: "
             + str(sum(map(len, stopped.values())))]
    lines += [f"  {len(d):>3}  {rule} (last: {max(d)})" for rule, d in sorted(stopped.items(), key=lambda x: (-len(x[1]), x[0]))]
    lines += [f"Tasks tried with `sabotage`: {len({t for t, *_ in tried})}; their tests missed something in "
              + (f"{len(failed)}: {', '.join(failed)}" if failed else "0")]
    if refused:
        lines.append(f"Tasks whose last review asks for changes: {', '.join(refused)}")

    ideas = []
    for rule, when in sorted(stopped.items(), key=lambda x: (-len(x[1]), x[0])):
        own = rule.startswith("project rule: ")
        advice = ("agents keep running into it: explain it better in the project's rules, or give the rule a `hint` with "
                  "what to do instead") if own else ADVICE.get(rule)
        if advice and len(when) >= LEAST:
            shown = sorted(set(when))
            ideas.append((f"{rule}: {advice}", f"{len(when)} blocked calls, on {', '.join(shown[-5:])}"))
    for file, tasks in sorted(gaps.items(), key=lambda x: (-len(x[1]), x[0])):
        if len(tasks) >= LEAST:
            ideas.append((f"{file}: open a task to test it better", f"its tests missed faults in {', '.join(tasks)}"))
    lines += ["", "Proposals, for you to decide:" if ideas else f"No proposals: nothing has happened {LEAST} times or more"]
    for n, (what, why) in enumerate(ideas, 1):
        lines += [f"  {n}. {what}", f"     Seen: {why}"]
    return "\n".join(lines)
