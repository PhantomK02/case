"""Evaluations of prompts, models or retrieval, required before a seal: `[repos.eval]` in project.toml.

CASE runs the evaluation the repo already has and keeps its result. The command writes a JSON object with `score`,
`cases` and `cost_usd` to the file named in CASE_EVAL_OUT. The result belongs to the content of `paths` and to the
command: any change there asks for a new one, and a change elsewhere does not. Sealing never starts an evaluation.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from case_core import CaseError, Project, Repo
from gates import RECORDS, git, hashes, run_quietly, top_folder

KEPT = 50


def _pattern(glob: str) -> re.Pattern:
    glob = glob.replace("\\", "/").removeprefix("./")
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", f"{glob}**" if glob.endswith("/") else glob)
    known = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile("".join(known.get(p) or re.escape(p) for p in parts) + r"\Z")


def _matches(repo: Repo, file: str) -> bool:
    return any(_pattern(p).match(file) for p in repo.eval.paths)


def key(repo: Repo) -> str:
    """What a result belongs to: the command and the content of every file in `paths`."""
    listed = {f for f in git(repo.path, "ls-files", "-z", "-co", "--exclude-standard").split("\0") if f}
    files = sorted(f for f in listed if _matches(repo, f) and (repo.path / f).is_file())
    if not files:
        raise CaseError(f"no file of '{repo.name}' matches the paths of its evaluation: {', '.join(repo.eval.paths)}")
    inside = git(repo.path, "rev-parse", "--show-prefix").strip()  # the repo may be a folder of a bigger one
    found = hashes(top_folder(repo.path), [inside + f for f in files])
    text = "\n".join([repo.eval.command, *(f"{f}\0{h}" for f, h in sorted(found.items()))])
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _file(project: Project, repo: Repo) -> Path:
    return project.dir / RECORDS / "evals" / f"{repo.name}.json"


def runs(project: Project, repo: Repo) -> list[dict]:
    """The results kept, oldest first."""
    try:
        return [r for r in json.loads(_file(project, repo).read_text(encoding="utf-8"))["runs"] if isinstance(r, dict)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def current(project: Project, repo: Repo) -> dict | None:
    """The last result for the content the repo has now."""
    if not repo.eval or not (kept := runs(project, repo)):
        return None
    now = key(repo)
    return next((r for r in reversed(kept) if r.get("key") == now), None)


def missing(project: Project, repo: Repo, changed: dict[str, str]) -> str | None:
    """Why this change (paths from the root of the git repo) still lacks an evaluation, or None."""
    if not repo.eval:
        return None
    inside = git(repo.path, "rev-parse", "--show-prefix").strip()
    touched = sorted(f for f in changed if f.startswith(inside) and _matches(repo, f[len(inside):]))
    if not touched:
        return None
    result = current(project, repo)
    if result is None:
        return (f"the change touches {', '.join(touched[:3])}{'…' if len(touched) > 3 else ''}, and there is no evaluation of "
                "this version. The user has to run `casectl evaluate <ID>`")
    if result["score"] < repo.eval.min_score:
        return f"the evaluation gave {result['score']:g}, below the minimum of {repo.eval.min_score:g}"
    return None


def read_result(path: Path) -> dict:
    """The result the command wrote, checked."""
    def number(value: object) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CaseError("the evaluation wrote no result in the file named by CASE_EVAL_OUT") from None
    except (OSError, ValueError) as exc:
        raise CaseError(f"the result of the evaluation is not valid JSON: {exc}") from None
    if not isinstance(data, dict) or not number(data.get("score")):
        raise CaseError("the result of the evaluation needs a number in `score`")
    if not isinstance(data.get("cases"), int) or isinstance(data["cases"], bool) or data["cases"] < 1:
        raise CaseError("the result of the evaluation needs in `cases` how many it ran, at least 1")
    if not number(data.get("cost_usd")) or data["cost_usd"] < 0:
        raise CaseError("the result of the evaluation needs its cost in `cost_usd` (0 if it was free)")
    return {"score": data["score"], "cases": data["cases"], "cost_usd": data["cost_usd"]}


def evaluate(project: Project, repo: Repo, timeout: int = 1800) -> int:
    """Ask, run the evaluation and keep its result. Exit code 0: it reaches the minimum."""
    ev = repo.eval
    if not ev:
        raise CaseError(f"'{repo.name}' has no evaluation: add [repos.eval] under it in project.toml")
    before, kept = key(repo), runs(project, repo)
    if done := current(project, repo):
        print(f"This version already has a result: {done['score']:g} over {done['cases']} cases.")
    cost = kept[-1]["cost_usd"] if kept else ev.usd
    source = "as the last run" if kept else "as project.toml says"
    if cost is not None and cost > ev.max_usd:
        raise CaseError(f"it would cost about {cost:.2f} USD, more than the max_usd of {ev.max_usd:.2f}")
    print(f"{ev.command}\n" + (f"About {cost:.2f} USD, {source}" if cost is not None else "Cost not known: there is no previous run")
          + f". Limit {ev.max_usd:.2f} USD, but CASE cannot stop the spending once it has started.")
    if not sys.stdin.isatty():
        raise CaseError("run it in your own terminal: it asks before spending")
    if input("Run it? [y/N] ").strip().lower() not in ("y", "yes", "s", "si", "sí"):
        print("not run")
        return 1
    with tempfile.TemporaryDirectory(prefix="case-eval-") as tmp:  # a new folder: no result of another run can be there
        out = Path(tmp) / "result.json"
        code = run_quietly(ev.command, repo.path, timeout, {**os.environ, "CASE_EVAL_OUT": str(out)}, show=True)
        if code != 0:
            raise CaseError("nothing kept: the evaluation " + (f"did not finish in {timeout} s" if code is None else f"failed (exit {code})")
                            + ". It may have spent money")
        result = read_result(out)
    if key(repo) != before:
        raise CaseError("nothing kept: the files being evaluated changed during the run")
    result |= {"key": before, "at": datetime.now().astimezone().isoformat(timespec="seconds")}
    path = _file(project, repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "runs": [*kept, result][-KEPT:]}, indent=2) + "\n", encoding="utf-8")
    score, enough = result["score"], result["score"] >= ev.min_score
    print(f"\n{score:g} over {result['cases']} cases ({'reaches' if enough else 'below'} the minimum of {ev.min_score:g}), "
          f"{result['cost_usd']:.2f} USD")
    if 0 < score < 1:
        error = math.sqrt(score * (1 - score) / result["cases"])
        print(f"If each case passes or fails, chance alone moves it by about ±{2 * error:.2f}.")
    if kept:
        print(f"Previous run: {kept[-1]['score']:g} over {kept[-1]['cases']} cases")
    if result["cost_usd"] > ev.max_usd:
        print(f"It cost more than max_usd ({ev.max_usd:.2f})")
    return 0 if enough else 1
