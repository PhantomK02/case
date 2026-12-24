"""Review seals and the user's acceptance: what CASE can check about a task without a model.

A seal records that one exact state of a repo was reviewed: every file that differs from the base branch, with the
hash of its content, plus who reviewed it and the result of the tests. If a file changes afterwards the seal no longer
covers it. Seals live in the project folder, in .case/seals/<task>.json, and only case.py writes them.

It catches mistakes, not an attacker: a program run by an agent could write a false record.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from _vault import parse_frontmatter, read_text, split_frontmatter
from case_core import CaseError, Project, Repo, holdout_dir, is_within

RECORDS = ".case"
DELETED = "deleted"


# --- git ---------------------------------------------------------------------------------------------

def git(repo: Path, *args: str, env: dict | None = None, stdin: str | None = None) -> str:
    """The output of a git command; a CaseError if it fails."""
    try:
        res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=60,
                             input=None if stdin is None else stdin.encode("utf-8", "surrogateescape"),
                             env={**os.environ, **(env or {})})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CaseError(f"git {args[0]} failed in {repo}: {exc}") from None
    # Bytes, not text mode: it would change the line ends, and with them a file name that has a \r.
    out, err = (raw.decode("utf-8", "surrogateescape") for raw in (res.stdout, res.stderr))
    if res.returncode != 0:
        raise CaseError(f"git {args[0]} failed in {repo}: {(err or out).strip()[:300]}")
    return out


def try_git(repo: Path, *args: str) -> str:
    try:
        return git(repo, *args).strip()
    except CaseError:
        return ""


def top_folder(repo: Path) -> Path:
    return Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()


def empty_tree(repo: Path) -> str:
    return git(repo, "hash-object", "-t", "tree", "--stdin", stdin="").strip()


def base_name(repo: Path, base: str | None = None) -> str | None:
    """The branch a change is compared with: the one given, the remote's default one or the usual names."""
    if base or (base := try_git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")):
        return base
    current = try_git(repo, "branch", "--show-current")
    return next((name for name in ("origin/main", "origin/master", "main", "master", "develop")
                 if name != current and try_git(repo, "rev-parse", "--verify", "--quiet", name)), None)


def base_commit(repo: Path, base: str | None = None) -> str:
    """Where the change starts: the last commit shared with the base branch, or HEAD if there is no other branch."""
    if not try_git(repo, "rev-parse", "--verify", "--quiet", "HEAD"):
        return empty_tree(repo)
    base = base_name(repo, base)
    if not base:
        return git(repo, "rev-parse", "HEAD").strip()
    return git(repo, "merge-base", base, "HEAD").strip()


def _entries(raw: str) -> dict[str, str]:
    """{path: content hash or "deleted"} from git's raw diff output (-z)."""
    parts, out = raw.split("\0"), {}
    for info, path in zip(parts[::2], parts[1::2]):
        _, _, _, new, status = info.split(" ")
        out[path] = DELETED if status.startswith("D") else new
    return out


def hashes(folder: Path, files: list[str]) -> dict[str, str]:
    """{file: hash of its content on disk}, with the rules git applies to line endings."""
    odd = {f for f in files if f.startswith('"') or re.search(r"[\r\n]", f)}  # --stdin-paths misreads these names
    out = {f: git(folder, "hash-object", "--", f).strip() for f in odd}
    if rest := [f for f in files if f not in odd]:  # one call: a process per file would take minutes with thousands
        found = git(folder, "hash-object", "--stdin-paths", stdin="".join(f"{f}\n" for f in rest)).split()
        out |= dict(zip(rest, found, strict=True))
    return out


def _against(repo: Path, base: str, *options: str) -> str:
    """`git diff-tree` between `base` and what the repo has now: committed, staged, unstaged and new files not ignored.

    Uses a temporary index and object folder, so the repo's own index is not touched. Git applies its line-ending
    rules, so CRLF in the working tree and LF in the commit are the same content.
    """
    root = top_folder(repo)
    index = Path(git(root, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
    objects = git(root, "rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
    with tempfile.TemporaryDirectory(prefix="case-seal-") as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index"), "GIT_OBJECT_DIRECTORY": str(Path(tmp) / "objects"),
               "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects}
        (Path(tmp) / "objects").mkdir()
        if index.is_file():
            shutil.copy2(index, env["GIT_INDEX_FILE"])
        git(root, "add", "-A", env=env)
        tree = git(root, "write-tree", env=env).strip()
        return git(root, "diff-tree", "-r", "-z", "--no-renames", *options, base, tree, env=env)


def changed_files(repo: Path, base: str) -> dict[str, str]:
    """{path: content hash or "deleted"} of every file whose content differs from `base`."""
    return _entries(_against(repo, base))


def changed_sizes(repo: Path, base: str) -> dict[str, tuple[int, int] | None]:
    """{path: (lines added, lines removed)} of every file that differs from `base`; None for a binary one."""
    out = {}
    for entry in _against(repo, base, "--numstat").split("\0"):
        if entry:
            added, removed, path = entry.split("\t", 2)
            out[path] = None if added == "-" else (int(added), int(removed))
    return out


def fingerprint(base: str, files: dict[str, str]) -> str:
    text = "\n".join([base, *(f"{path}\0{content}" for path, content in sorted(files.items()))])
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


# --- tasks and seals ---------------------------------------------------------------------------------

def find_task(project: Project, task_id: str) -> tuple[Path, dict]:
    if not re.fullmatch(r"[A-Z][A-Z0-9]*-\d{3,}", task_id):
        raise CaseError(f"'{task_id}' is not a task id")
    folder = project.dir / "tasks"
    files = sorted(folder.glob(f"{task_id}-*.md")) + sorted(folder.glob(f"{task_id}.md"))
    if not files:
        raise CaseError(f"unknown task {task_id} in project '{project.slug}'")
    return files[0], parse_frontmatter(read_text(files[0])) or {}


def command_for_copy(command: str, repo: Path) -> str:
    """A test command that starts with a program inside the repo (.venv/…) has to find it from the copy."""
    m = re.match(r"\s*(\"[^\"]+\"|\S+)", command)
    program = m.group(1).strip('"') if m else ""
    if re.search(r"[/\\]", program) and not Path(program).is_absolute():
        for suffix in ("", ".exe", ".cmd", ".bat"):
            if (repo / (program + suffix)).is_file():
                return f'"{repo / (program + suffix)}"' + command[m.end():]
    return command


WORKTREES = ".claude/worktrees"  # where Claude Code keeps its own


def worktree_folder(repo: Repo, task_id: str) -> Path:
    return repo.path / WORKTREES / task_id


def checkout(repo: Repo, task_id: str | None) -> Repo:
    """The repo in the task's own folder (case.py worktree), if it has one."""
    folder = worktree_folder(repo, task_id) if task_id else None
    if folder is None or not (folder / ".git").exists():
        return repo
    path = folder / try_git(repo.path, "rev-parse", "--show-prefix")  # the repo may be a folder of a bigger one
    commands = {}
    for name in ("test_command", "holdout_command"):  # `.venv/…` is only in the main folder
        command = getattr(repo, name)
        commands[name] = command if command_for_copy(command, path) != command else command_for_copy(command, repo.path)
    return replace(repo, path=path, **commands)


def repo_of(project: Project, task_id: str, fm: dict, name: str | None = None) -> Repo:
    wanted = name or str(fm.get("repo") or "")
    repos = [r for r in project.repos if r.name == wanted] or (
        project.repos if not wanted and len(project.repos) == 1 else [])
    if not repos:
        raise CaseError(f"task {task_id} names no repo of project '{project.slug}'; give one with --repo")
    return repos[0]


def task_repo(project: Project, task_id: str, name: str | None = None) -> tuple[Repo, dict]:
    """The repo to look at, checked out on the task's branch."""
    _, fm = find_task(project, task_id)
    repo = checkout(repo_of(project, task_id, fm, name), task_id)
    branch = str(fm.get("branch") or "")
    if branch and not name:  # the task's branch is the one of its own repo
        current = try_git(repo.path, "branch", "--show-current")
        if current != branch:
            raise CaseError(f"repo '{repo.name}' is on branch '{current or '?'}', not on the task's '{branch}'")
    return repo, fm


def seal_path(project: Project, task_id: str) -> Path:
    return project.dir / RECORDS / "seals" / f"{task_id}.json"


def review_path(project: Project, task_id: str) -> Path:
    return project.dir / RECORDS / "reviews" / f"{task_id}.json"


def load_seals(project: Project, task_id: str) -> dict[str, dict]:
    """{repo name: seal} of a task."""
    try:
        data = json.loads(seal_path(project, task_id).read_text(encoding="utf-8"))
        return {k: v for k, v in data["repos"].items() if isinstance(v.get("files"), dict)}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def load_reviews(project: Project, task_id: str) -> dict[str, dict]:
    """{repo name: recorded external review} of a task."""
    try:
        data = json.loads(review_path(project, task_id).read_text(encoding="utf-8"))
        return {k: v for k, v in data["repos"].items() if isinstance(v, dict) and v.get("fingerprint")}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


_FENCED_CODE = re.compile(r"(?m)^[ ]{0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:\n[ ]{0,3}\1[ \t]*$|\Z)", re.S)
_VERDICT_INLINE = re.compile(
    r"(?im)^[ ]{0,3}(?:#{1,6}[ \t]+|[-*][ \t]+)?(?:\*{1,2}|`)?(?:verdict|veredicto)(?:\*{1,2}|`)?[ \t]*:"
    r"(?:\*{1,2}|`)?[ \t]*(.*)$"
)
_VERDICT_HEADING = re.compile(
    r"(?im)^[ ]{0,3}#{1,6}[ \t]+(?:\*{1,2}|`)?(?:verdict|veredicto)(?:\*{1,2}|`)?[ \t]*\n+(?:[ \t]*\n)*([^\n]+)"
)
_APPROVE_EXACT = re.compile(
    r"(?i)^(?:\*{1,2}|`)?(?:approve|approved|aprobado)(?:\*{1,2}|`)?"
    r"(?:[.!]"
    r"|[ \t]*(?:—|--|-|\||,|:)[ \t]*(?:fingerprint[ \t]*:?[ \t]*)?`?[0-9a-f]{16}`?\.?"
    r"|[ \t]*\([ \t]*(?:no blockers?|sin bloqueantes?|(?:fingerprint[ \t]*:?[ \t]*)?`?[0-9a-f]{16}`?)[ \t]*\)\.?"
    r")?[ \t]*$"
)
_CHANGES_PREFIX = re.compile(
    r"(?i)^(?:\*{1,2}|`)?(?:changes[ _-]?(?:requested|required)|cambios[ _-]?(?:solicitados|requeridos)"
    r"|request[ _-]?changes|reject(?:ed)?|rechazado)(?:\*{1,2}|`)?(?=\s|$|[.,;):—-])"
)


# "Final verdict: changes requested", "| Verdict | changes requested |": not the line asked for, but it contradicts it.
_OTHER_CHANGES = re.compile(
    r"(?im)^\W*(?:\d+\W+)?(?:[\w-]+[ \t]+){0,2}(?:verdict|veredicto)(?:[ \t]+final)?\W+"
    r"(?:changes[ _-]?(?:requested|required)|cambios[ _-]?(?:solicitados|requeridos)|request[ _-]?changes|reject|rechazado)"
)


def _classify_verdict_value(raw: str) -> str:
    value = re.sub(r"^[ \t]*(?:[-*][ \t]+)?", "", raw).strip()
    if _APPROVE_EXACT.match(value):
        return "approve"
    if _CHANGES_PREFIX.match(value):
        return "changes requested"
    return "other"


def parse_verdict(text: str) -> str | None:
    """Strict, fail-closed verdict parser: every Verdict/Veredicto line or heading counts; any qualifier outside the
    closed approval forms or any conflicting verdicts return None."""
    clean = _FENCED_CODE.sub("", text.replace("\r\n", "\n"))
    clean = "\n".join(line for line in clean.splitlines() if not line.lstrip().startswith(">"))
    found = {_classify_verdict_value(m.group(1)) for m in _VERDICT_INLINE.finditer(clean)}
    for m in _VERDICT_HEADING.finditer(clean):
        if not _VERDICT_INLINE.match(m.group(1)):
            found.add(_classify_verdict_value(m.group(1)))
    if found == {"approve"}:
        return None if _OTHER_CHANGES.search(clean) else "approve"
    if found == {"changes requested"}:
        return "changes requested"
    return None


def record_review(project: Project, task_id: str, repo_name: str, reviewed: str, reviewer: str, verdict: str) -> dict:
    """Record an external reviewer's verdict for one exact fingerprint in .case/reviews/<task>.json."""
    entry = {"fingerprint": reviewed, "reviewer": reviewer, "verdict": verdict,
             "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds")}
    path = review_path(project, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"schema": 1, "task": task_id, "repos": {**load_reviews(project, task_id), repo_name: entry}}
    path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    return entry


def current_state(project: Project, task_id: str, repo: Repo, base: str | None = None) -> tuple[str, dict[str, str]]:
    start = base_commit(repo.path, base or repo.base)
    files = changed_files(repo.path, start)
    return start, files


def seal_problems(repo: Repo, seal: dict) -> list[str]:
    """What has changed since the review; empty if the seal still covers everything."""
    return compare(changed_files(repo.path, seal["base"]), seal["files"])


def compare(now: dict[str, str], sealed: dict[str, str]) -> list[str]:
    out = [f"changed after the review: {p}" for p in sorted(sealed) if p in now and now[p] != sealed[p]]
    out += [f"undone after the review: {p}" for p in sorted(sealed) if p not in now]
    return out + [f"not in the review: {p}" for p in sorted(now) if p not in sealed]


def approve(project: Project, task_id: str, reviewed: str | None = None, reviewer: str | None = None,
            name: str | None = None, base: str | None = None, timeout: int = 280, *,
            require_review: bool = False) -> dict:
    """Seal the current state of the task's repo, if it is still the one that was reviewed and its tests pass."""
    repo, _ = task_repo(project, task_id, name)
    start, files = current_state(project, task_id, repo, base)
    if not files:
        raise CaseError(f"nothing to seal: '{repo.name}' has no change")
    now_fp = fingerprint(start, files)
    if reviewed and now_fp != reviewed:
        raise CaseError(f"the code is not the one that was reviewed: its fingerprint was {reviewed} and now it is "
                        f"{now_fp}. Review the current change")
    attested = load_reviews(project, task_id).get(repo.name)
    is_attested = bool(attested and attested.get("verdict") == "approve" and attested.get("fingerprint") == now_fp)
    if require_review and not is_attested:
        if attested and attested.get("verdict") != "approve":
            raise CaseError(f"not sealed: the recorded review for '{repo.name}' gave '{attested.get('verdict')}', not approve")
        if attested and attested.get("fingerprint") != now_fp:
            raise CaseError(f"not sealed: the recorded approval for '{repo.name}' is for {attested.get('fingerprint')}, "
                            f"not {now_fp}. Review the current change")
        raise CaseError(f"not sealed: no recorded approval from a reviewer for '{repo.name}' ({now_fp}). "
                        f"Run `casectl ask --role code_review --task {task_id}` first, or have the user seal it "
                        f"with `--manual` in their own terminal")
    final_reviewed = reviewed or (attested["fingerprint"] if is_attested else "")
    final_reviewer = attested["reviewer"] if is_attested else (reviewer or "").strip()
    if not final_reviewed or not final_reviewer:
        raise CaseError("--approve needs --reviewed <fingerprint> and --reviewer <who>")
    if now_fp != final_reviewed:
        raise CaseError(f"the code is not the one that was reviewed: its fingerprint was {final_reviewed} and now it is "
                        f"{now_fp}. Review the current change")
    import evals
    if problem := evals.missing(project, repo, files):
        raise CaseError(f"not sealed: {problem}")
    checks = []
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    if repo.test_command:
        code = run_quietly(repo.test_command, repo.path, timeout, env)
        checks.append({"command": repo.test_command, "exit": code})
        if code != 0:
            raise CaseError(f"not sealed: the tests of '{repo.name}' "
                            + (f"did not finish in {timeout} s" if code is None else f"fail (exit {code})"))
    if repo.holdout_command:
        ok, text = run_holdout(project, repo, timeout)
        if not ok:
            raise CaseError(f"not sealed: {text}")
        checks.append({"command": repo.holdout_command, "exit": 0})
    if checks:
        if changed_files(repo.path, start) != files:
            raise CaseError("not sealed: running the tests changed files of the repo; ignore them in git or remove them")
    seal = {"fingerprint": final_reviewed, "base": start, "files": files, "reviewer": final_reviewer, "verdict": "approve",
            "attested": is_attested, "checks": checks, "eval": evals.current(project, repo),
            "sealed_at": datetime.now().astimezone().isoformat(timespec="seconds")}
    path = seal_path(project, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"schema": 1, "task": task_id, "repos": {**load_seals(project, task_id), repo.name: seal}}
    path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    return seal


def run_holdout(project: Project, repo: Repo, timeout: int = 280, show: bool = False) -> tuple[bool, str]:
    """Run the tests agents do not see. They only learn whether the tests pass; `show` is for the user."""
    folder = holdout_dir(project, repo)
    if not repo.path.is_dir():
        return False, f"'{repo.name}': repo folder not found"
    if not folder.is_dir() or not any(folder.iterdir()):
        return False, f"'{repo.name}' has a holdout_command and no hidden tests: the user puts them in {folder}"
    # What a run leaves behind (temporary folders, the cache of pytest) names the tests: it goes where the hook lets no agent look
    with tempfile.TemporaryDirectory(prefix=".run-", dir=project.vault.path / "holdout", ignore_cleanup_errors=True) as tmp:
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "TMP": tmp, "TEMP": tmp, "TMPDIR": tmp, "PYTEST_DEBUG_TEMPROOT": tmp,
               "PYTEST_ADDOPTS": f"{os.environ.get('PYTEST_ADDOPTS', '')} -o {shlex.quote(f'cache_dir={Path(tmp).as_posix()}/cache')}".strip()}
        code = run_quietly(repo.holdout_command.replace("{holdout}", f'"{folder.as_posix()}"'), repo.path, timeout, env, show)
    if code == 0:
        return True, f"the hidden tests of '{repo.name}' pass"
    if show:
        return False, f"the hidden tests of '{repo.name}' " + (f"did not finish in {timeout} s" if code is None else f"fail (exit {code})")
    how = f"did not finish in {timeout} s" if code is None else "fail"
    return False, (f"the hidden tests of '{repo.name}' {how}. Do not look for them: read the task again and check what the code "
                   "does with cases your tests leave out. The user sees which one fails with `casectl holdout`")


def run_quietly(command: str, cwd: Path, timeout: float, env: dict | None = None, show: bool = False) -> int | None:
    """Exit code of a shell command, or None if it ran out of time; then its child processes are stopped too."""
    group = {} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen(command, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, env=env,
                            **{} if show else {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}, **group)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        return None


def seal_report(project: Project, task_id: str, name: str | None = None, base: str | None = None) -> tuple[int, str]:
    repo, _ = task_repo(project, task_id, name)
    start, files = current_state(project, task_id, repo, base)
    lines = [f"{task_id} in '{repo.name}': {len(files)} changed file(s)", f"fingerprint: {fingerprint(start, files)}"]
    seal = load_seals(project, task_id).get(repo.name)
    if not seal:
        import evals
        lines += [f"evaluation: {p}"] if (p := evals.missing(project, repo, files)) else []
        return 1, "\n".join([*lines, "seal: none"])
    tests = ", ".join(f"{c['command']} (exit {c['exit']})" for c in seal["checks"]) or "the repo has no test_command"
    who = f"reviewed by {seal['reviewer']} on {seal['sealed_at'][:16].replace('T', ' ')}; tests: {tests}"
    if seal.get("attested") is False:
        who += "; manual"
    if ev := seal.get("eval"):
        who += f"; evaluation: {ev['score']:g} over {ev['cases']} cases"
    problems = seal_problems(repo, seal)
    if problems:
        return 1, "\n".join([*lines, f"seal: EXPIRED ({who})", *(f"  {p}" for p in problems[:20])])
    return 0, "\n".join([*lines, f"seal: valid ({who})"])


# --- the commit gate (called by hooks/case_guard.py) -------------------------------------------------

COMMIT_VALUE_FLAGS = {"-m", "-F", "-C", "-c", "-t", "--message", "--file", "--author", "--date", "--template",
                      "--reuse-message", "--reedit-message", "--fixup", "--squash", "--trailer", "--cleanup"}


def _pathspecs(args: list[str], valued: set[str]) -> tuple[list[str], set[str]]:
    paths, flags, skip = [], set(), False
    for a in args:
        if skip:
            skip = False
        elif a.startswith("-") and a != "-":
            flags.add(a)
            skip = a in valued or bool(re.fullmatch(r"-[a-zA-Z]*[mFCct]", a))
        else:
            paths.append(a)
    return paths, flags


def _short(flags: set[str], letter: str) -> bool:
    """Whether a one-letter option is given, alone or in a group (`-am`). What follows -m, -F… is its value."""
    return any(letter in re.split(r"(?<=[mFCctS])", f[1:], maxsplit=1)[0] for f in flags if re.match(r"-[a-zA-Z]", f))


def _long(flags: set[str], name: str, least: int) -> bool:
    """Whether a long option is given; git also takes its first letters, `least` of them at the minimum."""
    return any(len(f) >= least + 2 and name.startswith(f.partition("=")[0]) for f in flags if f.startswith("--"))


def commit_problem(project: Project, folder: Path, adds: list[tuple[Path, list[str]]], commit: list[str],
                   checks: frozenset[str] = frozenset({"seal"})) -> str | None:
    """Why `git commit` with these arguments, after these `git add`, may not run: with the `seal` gate, something no
    seal covers; with the `secrets` gate, a secret."""
    repo = next((r for r in project.repos if is_within(folder, r.path)), None)
    if repo is None:
        return None  # not one of the project's repos
    root = top_folder(folder)
    head = try_git(root, "rev-parse", "--verify", "--quiet", "HEAD") or empty_tree(root)
    going = _entries(git(root, "diff-index", "--cached", "-r", "-z", "--no-renames", head))
    tracked = set(git(root, "ls-files", "-z", "-m", "-d").split("\0")) - {""}
    new = set(git(root, "ls-files", "-z", "-o", "--exclude-standard").split("\0")) - {""}
    named, flags = _pathspecs(commit, COMMIT_VALUE_FLAGS)
    added = set(tracked) if "--all" in flags or _short(flags, "a") else set()
    if named and not _long(flags, "--include", 3):  # `git commit <paths>` takes those paths and leaves out what is staged
        fixed = [(folder / p).resolve() for p in named if not re.search(r"[*?\[$:]", p)]
        if len(fixed) == len(named):
            going = {f: c for f, c in going.items() if any(is_within((root / f).resolve(), t) for t in fixed)}
        adds = []
    for at, args, extra in [*((at, *_pathspecs(args, set())) for at, args in adds), (folder, named, flags)]:
        paths, is_add = args, extra is not flags
        if (_long(extra, "--patch", 3) or _long(extra, "--interactive", 3) or _short(extra, "p") or _short(extra, "i")
                or is_add and (_short(extra, "e") or _long(extra, "--edit", 1))):
            return "stage part of a file in one command and commit in the next, so that what goes in can be checked"
        if _long(extra, "--pathspec-from-file", 6):
            return "name the files instead of using --pathspec-from-file, so that what goes in can be checked"
        if is_add and not paths and (_short(extra, "A") or _long(extra, "--all", 2)):
            added |= tracked | new
        if is_add and not paths and (_short(extra, "u") or _long(extra, "--update", 1)):
            added |= tracked
        for p in paths:
            if re.search(r"[*?\[$:]", p):
                added |= tracked | new
                continue
            target = (at / p).resolve()
            added |= {f for f in tracked | new if is_within((root / f).resolve(), target)}
    going |= {f: DELETED for f in added}
    present = [f for f in sorted(added) if (root / f).is_file()]
    going |= hashes(root, present)
    if not going:
        return None
    if "secrets" in checks:
        import leaks
        found = [f for f in leaks.scan(root, head, going, cached=set(going) - added) if f[3]]
        if found:
            return ("it would commit a secret: " + "; ".join(leaks.describe(found, 5)) + ". Take it out or, if it is "
                    f"not a real one, ask the user to mark its line with `{leaks.ALLOW}`")
    if "seal" not in checks:
        return None
    best = sorted(going)
    folder_of_seals = project.dir / RECORDS / "seals"
    for file in folder_of_seals.glob("*.json") if folder_of_seals.is_dir() else []:
        seal = load_seals(project, file.stem).get(repo.name)
        if seal:
            missing = sorted(p for p, content in going.items() if seal["files"].get(p) != content)
            if not missing:
                return None
            best = min(best, missing, key=len)
    shown = ", ".join(best[:5]) + (f" and {len(best) - 5} more" if len(best) > 5 else "")
    return (f"no review seal covers this content: {shown}. Have the change reviewed and sealed "
            "(case.py seal --task <ID>)")


# --- acceptance --------------------------------------------------------------------------------------

def criteria(path: Path) -> tuple[list[str], int]:
    """The boxes of a task that are not ticked, and how many are, leaving out examples inside code blocks.
    `1. [ ] x` and `- [] x` count too: whoever wrote them meant a box."""
    text = re.sub(r"(?ms)^\s*(```|~~~).*?^\s*\1", "", path.read_text(encoding="utf-8-sig"))
    boxes = re.findall(r"(?m)^[ \t]*(?:[-*+]|\d+[.)])[ \t]*\[([ \txX]*)\](?!\()[ \t]*(\S.*)$", text)
    pending = [line.strip() for mark, line in boxes if not mark.strip()]
    return pending, len(boxes) - len(pending)


def _sabotage_file(project: Project, task_id: str) -> Path:
    return project.dir / RECORDS / "sabotage" / f"{task_id}.json"


def _sabotages(project: Project, task_id: str) -> dict:
    try:
        kept = json.loads(_sabotage_file(project, task_id).read_text(encoding="utf-8"))["repos"]
        return kept if isinstance(kept, dict) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def keep_sabotage(project: Project, task_id: str, repo: Repo, reviewed: str, code: int, text: str) -> None:
    """Keep the result of `sabotage` for `accept`. It belongs to one exact code, as a seal does."""
    path = _sabotage_file(project, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    kept = {**_sabotages(project, task_id), repo.name: {"fingerprint": reviewed, "exit": code, "report": text}}
    path.write_text(json.dumps({"schema": 1, "task": task_id, "repos": kept}, indent=2) + "\n", encoding="utf-8")


CODE = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte", ".go", ".rs", ".java", ".kt", ".scala", ".cs", ".php",
        ".rb", ".swift", ".c", ".h", ".cc", ".cpp", ".hpp", ".sql", ".sh", ".ps1", ".tf"}
TEST_NAME = re.compile(r"(^|/)(tests?|specs?|__tests__)/|(^|/)test_[^/]*$|(^|/)conftest\.py$|[._-](test|spec)s?\.[^/.]+$|(Test|Tests|Spec)\.\w+$")


def _changes(project: Project, task_id: str, repo: Repo) -> list[str]:
    import evals
    import sabotage
    seal = load_seals(project, task_id).get(repo.name)
    start = seal["base"] if seal else base_commit(repo.path, repo.base)
    sizes = changed_sizes(repo.path, start)
    if not sizes:
        return [f"'{repo.name}': no change to show"]
    lines = [f"'{repo.name}': {len(sizes)} file(s), +{sum(s[0] for s in sizes.values() if s)} "
             f"-{sum(s[1] for s in sizes.values() if s)} lines"]
    biggest = sorted(sizes, key=lambda p: (-sum(sizes[p] or (0, 0)), p))
    lines += [f"  {p}  " + ("binary" if sizes[p] is None else "+{} -{}".format(*sizes[p])) for p in biggest[:8]]
    lines += [f"  … and {len(sizes) - 8} more"] if len(sizes) > 8 else []
    files = changed_files(repo.path, start)
    code = [p for p in files if Path(p).suffix.lower() in CODE and not TEST_NAME.search(p)]
    look = []
    if code and not any(TEST_NAME.search(p) and content != DELETED for p, content in files.items()):
        look.append("code changed and no test did")
    if gone := [p for p, content in files.items() if content == DELETED and TEST_NAME.search(p)]:
        look.append(f"tests deleted: {', '.join(gone[:5])}")
    if any(files[p] != DELETED and (p.endswith(".py") or Path(p).suffix in sabotage.JS and not sabotage.is_test(p)) for p in code):
        last = _sabotages(project, task_id).get(repo.name)
        if not last or last.get("fingerprint") != fingerprint(start, files):
            look.append("nobody has checked whether the tests notice a mistake in this code: "
                        f"case.py sabotage --project {project.slug} --task {task_id}")
        elif last.get("exit") != 0:
            look.append("sabotage: " + str(last.get("report", "")).replace("\n", "\n    "))
        else:
            lines.append("sabotage: " + str(last.get("report", "")).replace("\n", "\n  "))
    if problem := evals.missing(project, repo, files):
        look.append(f"evaluation: {problem}")
    return lines + [f"  look: {line}" for line in look] + [f"the whole change: git -C \"{repo.path.as_posix()}\" diff {start[:12]}"]


def summary(project: Project, task_id: str) -> list[str]:
    """What the user should see before accepting: the size of the change and what nobody has checked. Never a verdict."""
    try:
        first = task_repo(project, task_id)[0]
        repos = [first, *(checkout(r, task_id) for r in project.repos if r.name in load_seals(project, task_id) and r.name != first.name)]
    except CaseError:
        return []  # not a code task, or its branch is not checked out: the line of the seal says so
    out = []
    for repo in repos:
        try:
            out += _changes(project, task_id, repo)
        except CaseError as exc:
            out.append(f"'{repo.name}': the change cannot be shown ({exc})")
    return out


def set_done(project: Project, task_id: str) -> Path:
    """Move a task from review to done, in its file and in the table of project.md."""
    path, fm = find_task(project, task_id)
    if fm.get("status") != "review":
        raise CaseError(f"{task_id} is '{fm.get('status', '')}': only a task in review can be accepted")
    with open(path, encoding="utf-8", newline="") as f:  # keep the file's own line endings
        text = f.read()
    raw, _ = split_frontmatter(text.replace("\r\n", "\n").removeprefix("\ufeff"))
    cut = text.index("---", text.index("---") + 3) if raw else 0
    today = datetime.now().date().isoformat()
    front = re.sub(r"(?m)^(status:[ \t]*)[^\r\n]*", r"\g<1>done", text[:cut], count=1)
    front = re.sub(r"(?m)^(updated:[ \t]*)[^\r\n]*", rf"\g<1>{today}", front, count=1)
    _write(path, front + text[cut:])
    index = project.dir / "project.md"
    if index.is_file():
        with open(index, encoding="utf-8", newline="") as f:
            lines = f.read().split("\n")
        for i, line in enumerate(lines):
            if line.lstrip().startswith("|") and re.search(rf"\b{task_id}\b", line.split("|")[1]):
                lines[i] = re.sub(r"\|(\s*)review(\s*)\|", r"|\1done\2|", line, count=1)
        _write(index, "\n".join(lines))
    return path


def _write(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def becomes_done(path: Path, new_text: str) -> bool:
    """Whether writing `new_text` to a task file closes a task that is not closed now."""
    def status(text: str) -> str:
        fm = parse_frontmatter(text.replace("\r\n", "\n").removeprefix("\ufeff")) or {}
        return str(fm.get("status", "")).strip().lower()
    return status(new_text) == "done" and not (path.is_file() and status(read_text(path)) == "done")
