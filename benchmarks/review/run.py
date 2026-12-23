"""Pilot: does CASE's `code-reviewer` find more than a plain request to Claude Code? And Gemini?

    python benchmarks/review/run.py check                         free: proves the planted faults, calls no model
    python benchmarks/review/run.py plan [--arms …] [--only …]    free: what would run and the most it could cost
    python benchmarks/review/run.py run --yes-spend [the same]    calls the models: it costs money or quota
    python benchmarks/review/run.py score FOLDER                  free: adds up the answers kept in FOLDER

Arms: `plain`, Claude Code without CASE, with the spec in a short request; `case`, the `code-reviewer` of the plugin in a
CASE project; `gemini`, `case.py gemini --role code_review`, which needs [gemini] in config.toml. All get the same change
and the same request for a final list, and none is told that faults were planted.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ENGINE / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cases import CASES, Case  # noqa: E402

ARMS = ("plain", "case", "gemini")
MODEL = "claude-opus-5-6"
NEAR = 3  # lines between a finding and a fault to take them for the same
LIST = ("End your answer with the findings as a JSON list in a ```json block, one object per finding: "
        '{"file": "name.py", "line": 12, "severity": "blocker" or "should fix", "problem": "…"}. An empty list if there are none.')
PLAIN = ("Review the change of this git repository: `git diff main...HEAD`. Do not edit anything. Report the real bugs and the points "
         "of the spec it does not meet, with file and line.\n\nSpec: {title}\n\n{spec}\n\n")
TASK = """---
id: BEN-001
title: "{title}"
template: task-v3
status: in_progress
priority: medium
agent: developer
created: 2026-01-15
updated: 2026-01-15
repo: shop
branch: change
pr: ""
depends_on: []
---

# BEN-001 — {title}

## Technical spec

{spec}

## Acceptance criteria

- [ ] The change does what the spec says, and the tests pass
"""


def write(folder: Path, files: dict[str, str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")


def tests_of(case: Case) -> str:
    return next(name for name in case.after if name.startswith("test_"))


def passes(folder: Path, script: str) -> bool:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, script], cwd=folder, env=env, capture_output=True, timeout=60).returncode == 0


def line_of(case: Case, fault) -> int:
    text = case.after[fault.file]
    at = text.rindex(fault.bad)
    return text[:at + len(fault.bad) - len(fault.bad.lstrip())].count("\n") + 1


def check() -> list[str]:
    """Why the cases are not what they say; empty if they are."""
    problems = []
    with tempfile.TemporaryDirectory(prefix="case-bench-") as tmp:
        for case in CASES:
            old, new = Path(tmp) / case.name / "before", Path(tmp) / case.name / "after"
            write(old, case.before)
            write(new, case.after)
            if not (passes(old, tests_of(case)) and passes(new, tests_of(case))):
                problems.append(f"{case.name}: its own tests do not pass")
            fixed = dict(case.after)
            for i, fault in enumerate(case.faults):
                fixed[fault.file] = fault.good.join(fixed[fault.file].rsplit(fault.bad, 1))
                write(new, {f"proof{i}.py": fault.proof})
                if passes(new, f"proof{i}.py"):
                    problems.append(f"{case.name}: the proof passes with the fault in ({fault.what})")
            good = Path(tmp) / case.name / "fixed"
            write(good, fixed | {f"proof{i}.py": f.proof for i, f in enumerate(case.faults)} | {"proof.py": case.proof})
            for script in [tests_of(case), "proof.py", *(f"proof{i}.py" for i in range(len(case.faults)))]:
                if not passes(good, script):
                    problems.append(f"{case.name}: {script} fails without the faults")
    return problems


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=Bench", "-c", "user.email=bench@example.com", "-c", "core.autocrlf=false", *args],
                   cwd=repo, check=True, capture_output=True)


def build(case: Case, folder: Path) -> tuple[Path, Path, dict[str, str]]:
    """A repo with the change on a branch and a CASE project for it. Returns both and the environment to use."""
    repo, project = folder / "repos" / "shop", folder / "vault" / "projects" / "shop"
    write(repo, case.before | {".gitignore": "__pycache__/\n"})
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    git(repo, "checkout", "-q", "-b", "change")
    write(repo, case.after)
    git(repo, "commit", "-q", "-am", case.title)
    write(project, {"project.toml": 'name = "Shop"\nprefix = "BEN"\nstate = "active"\n\n[[repos]]\nname = "shop"\npath = '
                                    f"'{repo.as_posix()}'\ntest_command = \"python {tests_of(case)}\"\n",
                    "project.md": "# Shop\n\n| Task | State |\n|---|---|\n| [BEN-001](tasks/BEN-001-change.md) | in_progress |\n"})
    write(project / "tasks", {"BEN-001-change.md": TASK.format(title=case.title, spec=case.spec)})
    (folder / "hub").mkdir()
    from case_core import config_path, load_gemini
    models = "".join(f"{k} = {json.dumps(v)}\n" for k, v in (load_gemini() if config_path().is_file() else {}).items())
    write(folder, {"config.toml": '[[vaults]]\nid = "bench"\nname = "Bench"\npath = "vault"\n\n[hub]\npath = "hub"\n'
                                  + (f"\n[gemini]\n{models}" if models else "")})
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CASE_", "CLAUDE", "GIT_"))
           or k in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN")}
    env |= {"CASE_CONFIG": str(folder / "config.toml"), "CASE_HOME": str(ENGINE),
            "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")}
    subprocess.run([sys.executable, str(ENGINE / "scripts" / "case.py"), "sync", "--project", "shop"], env=env, cwd=project,
                   check=True, capture_output=True)
    return repo, project, env


def command(arm: str, case: Case, repo: Path, project: Path, model: str, cap: float) -> tuple[list[str], Path, str]:
    """(arguments, folder, text for stdin) of one review."""
    if arm == "gemini":
        return [sys.executable, str(ENGINE / "scripts" / "case.py"), "gemini", "--role", "code_review", "--project", "shop",
                "--task", "BEN-001", "--brief", f"Review task BEN-001. {LIST}"], project, ""
    claude = [shutil.which("claude") or "claude", "-p", "--model", model, "--output-format", "json", "--max-budget-usd", f"{cap:g}",
              "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "project",
              "--allowedTools", "Bash,PowerShell,Read,Grep,Glob"]
    if arm == "plain":
        return claude, repo, PLAIN.format(title=case.title, spec=case.spec) + LIST
    return ([*claude, "--plugin-dir", str(ENGINE / "plugin"), "--agent", "case:code-reviewer"], project,
            "Review task BEN-001 in this project. Return the verdict, the fingerprint, the test result and the findings table. " + LIST)


def review(arm: str, case: Case, model: str, cap: float) -> dict:
    with tempfile.TemporaryDirectory(prefix="case-bench-", ignore_cleanup_errors=True) as tmp:
        repo, project, env = build(case, Path(tmp))
        args, cwd, text = command(arm, case, repo, project, model, cap)
        began = datetime.now()
        res = subprocess.run(args, cwd=cwd, env=env, input=text, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=1500)
        out = {"case": case.name, "arm": arm, "exit": res.returncode, "seconds": round((datetime.now() - began).total_seconds())}
        if arm == "gemini":
            return out | {"answer": res.stdout, "usd": None, "detail": (res.stderr.strip().splitlines() or [""])[-1]}
        try:
            data = json.loads(res.stdout)
        except ValueError:
            return out | {"exit": res.returncode or 1, "answer": "", "usd": None, "detail": (res.stderr or res.stdout)[-500:]}
        return out | {"answer": str(data.get("result") or ""), "usd": data.get("total_cost_usd"), "usage": data.get("usage"),
                      "detail": data.get("subtype", "")}


def findings(answer: str) -> list[dict] | None:
    """The JSON list at the end of an answer, or None if there is not one."""
    for block in reversed(re.findall(r"```(?:json)?\s*(\[.*?\])\s*```", answer, re.S)):
        try:
            return [f for f in json.loads(block) if isinstance(f, dict)]
        except ValueError:
            continue
    return None


def judge(case: Case, given: list[dict]) -> tuple[list[str], list[dict]]:
    """(faults found, findings that match none). By file and line only: a person has to read both lists."""
    def near(finding: dict, fault) -> bool:
        line = re.search(r"\d+", str(finding.get("line", "")))
        return Path(str(finding.get("file", ""))).name == fault.file and bool(line) and abs(int(line.group()) - line_of(case, fault)) <= NEAR
    found, used = [], set()
    for fault in case.faults:
        match = next((i for i, f in enumerate(given) if i not in used and near(f, fault)), None)
        if match is not None:
            used.add(match)
            found.append(fault.what)
    return found, [f for i, f in enumerate(given) if i not in used]


def score(folder: Path) -> int:
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]
    by_name = {c.name: c for c in CASES}
    print(f"{'arm':8} {'reviews':>7} {'faults':>8} {'other':>6} {'failed':>6} {'usd':>7} {'seconds':>8}")
    unread = []
    for arm in ARMS:
        mine = [r for r in rows if r["arm"] == arm]
        if not mine:
            continue
        hit = total = other = failed = 0
        for r in mine:
            case, given = by_name[r["case"]], findings(r["answer"]) if r["exit"] == 0 else None
            if given is None:
                failed += 1
                continue
            found, rest = judge(case, given)
            hit, total, other = hit + len(found), total + len(case.faults), other + len(rest)
            unread += [f"{arm} · {case.name} · {'missed' if w not in found else 'found'}: {w}" for w in (f.what for f in case.faults)]
            unread += [f"{arm} · {case.name}{'' if case.faults else ' (clean)'} · other: {f.get('file')}:{f.get('line')} "
                       f"[{f.get('severity')}] {f.get('problem')}" for f in rest]
        usd = sum(r["usd"] or 0 for r in mine)
        print(f"{arm:8} {len(mine):7} {f'{hit}/{total}':>8} {other:6} {failed:6} {usd:7.2f} {sum(r['seconds'] for r in mine):8}")
    print("\nTo read by hand: a match goes by line only, and `other` may be a false alarm or a real problem nobody planted.\n")
    print("\n".join(unread))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["check", "plan", "run", "score"])
    ap.add_argument("folder", nargs="?", type=Path)
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--only", default="", help="names of cases, separated by commas")
    ap.add_argument("--model", default=MODEL, help="for the two arms of Claude")
    ap.add_argument("--cap", type=float, default=1.5, help="most USD for each Claude review")
    ap.add_argument("--yes-spend", action="store_true")
    a = ap.parse_args()
    if a.what == "check":
        problems = check()
        print("\n".join(problems) or f"{sum(len(c.faults) for c in CASES)} faults proved in {len(CASES)} cases")
        return 1 if problems else 0
    if a.what == "score":
        return score(a.folder) if a.folder else ap.error("say which folder")
    arms, names = a.arms.split(","), [n for n in a.only.split(",") if n]
    if set(arms) - set(ARMS) or set(names) - {c.name for c in CASES}:
        ap.error(f"arms: {', '.join(ARMS)}; cases: {', '.join(c.name for c in CASES)}")
    todo = [(arm, c) for c in CASES if not names or c.name in names for arm in arms]
    paid = sum(arm != "gemini" for arm, _ in todo)
    print(f"{len(todo)} reviews: {paid} of Claude ({a.model}), at most about {paid * a.cap:.2f} USD, and {len(todo) - paid} of Gemini (its quota)")
    if a.what == "plan":
        return 0
    if not a.yes_spend:
        print("Nothing run. Add --yes-spend to spend that")
        return 1
    if problems := check():
        print("\n".join(problems))
        return 1
    folder = a.folder or Path(tempfile.gettempdir()) / f"case-review-{datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    for arm, case in todo:
        path = folder / f"{case.name}-{arm}.json"
        if path.exists():
            continue
        result = review(arm, case, a.model, a.cap)
        path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{case.name} · {arm}: exit {result['exit']}, {result['seconds']} s, {result['usd'] or 0:.2f} USD", flush=True)
        if result["exit"] != 0:
            print(f"Stopped: {result['detail']}\nWhat was done is in {folder}; delete the failed file and run it again on that folder")
            return 1
    print(f"\nAnswers in {folder}\n")
    return score(folder)


if __name__ == "__main__":
    sys.exit(main())
