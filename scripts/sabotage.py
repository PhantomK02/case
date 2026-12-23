"""Do the tests notice a mistake? Small faults, one at a time, in the lines a task changed (mutation testing).

Everything runs on a temporary copy of the repo; the user's working tree is never written. Python only for now.
A fault that leaves the tests green is a line nobody checks: evidence for the reviewer, not a verdict.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from case_core import CaseError, Repo
from gates import base_commit, changed_files, git, run_quietly, top_folder

COMPARE = {ast.Lt: ("<", "<="), ast.LtE: ("<=", "<"), ast.Gt: (">", ">="), ast.GtE: (">=", ">"),
           ast.Eq: ("==", "!="), ast.NotEq: ("!=", "=="), ast.Is: ("is", "is not"), ast.In: ("in", "not in")}
ARITHMETIC = {ast.Add: ("+", "-"), ast.Sub: ("-", "+"), ast.Mult: ("*", "+"), ast.Div: ("/", "*")}


@dataclass(frozen=True)
class Fault:
    path: str       # relative to the repo
    line: int
    start: int      # byte offsets in the file
    end: int
    new: bytes
    what: str


def is_test(path: str) -> bool:
    p = Path(path)
    return (p.name.startswith("test_") or p.stem.endswith("_test") or p.name == "conftest.py"
            or bool({"tests", "test"} & set(p.parts[:-1])))


def changed_lines(root: Path, base: str, path: str) -> set[int] | None:
    """Lines of the current file that differ from `base`; None means all of them (a new file)."""
    if not git(root, "ls-tree", base, "--", path).strip():
        return None
    out = git(root, "diff", "-U0", "--no-ext-diff", "--no-color", base, "--", path)
    lines: set[int] = set()
    for m in re.finditer(r"(?m)^@@ -\S+ \+(\d+)(?:,(\d+))? @@", out):
        lines.update(range(int(m.group(1)), int(m.group(1)) + int(m.group(2) or 1)))
    return lines


def faults(source: bytes, path: str, lines: set[int] | None) -> list[Fault]:
    """The faults that can be put in these lines, in file order. Each one still compiles."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    starts = [0]
    for raw in source.splitlines(keepends=True):
        starts.append(starts[-1] + len(raw))
    # ast counts columns from after the byte order mark, if there is one
    shift = 3 if source.startswith(b"\xef\xbb\xbf") else 0

    def at(line: int, col: int) -> int:
        return starts[line - 1] + col + (shift if line == 1 else 0)

    def span(node: ast.AST) -> tuple[int, int]:
        return at(node.lineno, node.col_offset), at(node.end_lineno, node.end_col_offset)

    found: list[Fault] = []

    def add(line: int, start: int, end: int, new: bytes, what: str) -> None:
        if lines is not None and line not in lines:
            return
        try:
            compile(source[:start] + new + source[end:], path, "exec", dont_inherit=True)
        except (SyntaxError, ValueError):
            return
        found.append(Fault(path, line, start, end, new, what))

    def swap(left: ast.AST, right: ast.AST, old: str, new: str) -> None:
        a, b = span(left)[1], span(right)[0]
        word = rb"\b" + old.encode() + rb"\b" if old.isalpha() else re.escape(old.encode())
        if m := re.search(word, source[a:b]):
            line = source.count(b"\n", 0, a + m.start()) + 1
            add(line, a + m.start(), a + m.end(), new.encode(), f"`{old}` → `{new}`")

    skipped = {id(n) for top in tree.body if isinstance(top, ast.If) and "__name__" in ast.dump(top.test)
               for n in ast.walk(top)}
    for node in ast.walk(tree):
        if id(node) in skipped:
            continue
        if isinstance(node, ast.Compare):
            for op, left, right in zip(node.ops, [node.left, *node.comparators], node.comparators):
                if type(op) in COMPARE:
                    swap(left, right, *COMPARE[type(op)])
        elif isinstance(node, ast.BoolOp):
            old, new = ("and", "or") if isinstance(node.op, ast.And) else ("or", "and")
            for left, right in zip(node.values, node.values[1:]):
                swap(left, right, old, new)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            a, b = span(node)
            add(node.lineno, a, b, b"(" + source[a + 3:b].strip() + b")", "`not` removed")
        elif isinstance(node, ast.BinOp) and type(node.op) in ARITHMETIC:
            swap(node.left, node.right, *ARITHMETIC[type(node.op)])
        elif isinstance(node, (ast.If, ast.While)):
            a, b = span(node.test)
            add(node.test.lineno, a, b, b"not (" + source[a:b] + b")", "condition inverted")
        elif isinstance(node, ast.Return) and node.value is not None and not (
                isinstance(node.value, ast.Constant) and node.value.value is None):
            a, b = span(node.value)
            add(node.lineno, a, b, b"None", "returns `None`")
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            a, b = span(node)
            add(node.lineno, a, b, str(not node.value).encode(), f"`{node.value}` → `{not node.value}`")
        elif isinstance(node, ast.Constant) and type(node.value) is int:
            a, b = span(node)
            add(node.lineno, a, b, str(node.value + 1).encode(), f"`{node.value}` → `{node.value + 1}`")
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            a, b = span(node)
            add(node.lineno, a, b, b"pass", "call removed")
    return sorted(set(found), key=lambda f: (f.start, f.end, f.new))


def pick(groups: list[list[Fault]], limit: int) -> list[Fault]:
    """Up to `limit` faults, spread over the files and along each one. Always the same ones for the same code."""
    share, chosen = [list(g) for g in groups if g], []
    while share and len(chosen) < limit:
        for i, group in enumerate(share):
            room = max(1, (limit - len(chosen)) // (len(share) - i))
            step = max(1, len(group) / room)
            taken = [group[int(k * step)] for k in range(min(room, len(group)))]
            chosen += taken
            share[i] = [f for f in group if f not in taken]
        share = [g for g in share if g]
    return chosen[:limit]


def copy_repo(root: Path, target: Path) -> None:
    """The files git knows or would add; what it ignores (environments, caches, .env) stays out."""
    for name in set(git(root, "ls-files", "-z", "-co", "--exclude-standard").split("\0")) - {""}:
        source = root / name
        if source.is_file() and not source.is_symlink():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / name)


def command_for_copy(command: str, repo: Path) -> str:
    """A test command that starts with a program inside the repo (.venv/…) has to find it from the copy."""
    m = re.match(r"\s*(\"[^\"]+\"|\S+)", command)
    program = m.group(1).strip('"') if m else ""
    if re.search(r"[/\\]", program) and not Path(program).is_absolute():
        for suffix in ("", ".exe", ".cmd", ".bat"):
            if (repo / (program + suffix)).is_file():
                return f'"{repo / (program + suffix)}"' + command[m.end():]
    return command


def stop_at_first(command: str) -> str:
    """pytest with -x: one failing test is enough to know that a fault was noticed."""
    m = re.match(r"\s*(?:\"[^\"]+\"|\S+)(?:\s+-m\s+pytest)?(?=\s|$)", command)
    first = m.group().strip() if m else ""
    is_pytest = bool(re.search(r"(^|[/\\\"])(pytest|py\.test)(\.exe)?\"?$|\s-m\s+pytest$", first))
    if not is_pytest or re.search(r"[|&;<>]|\s(-x|--exitfirst|--maxfail)\b", command):
        return command
    return f"{first} -x{command[m.end():]}"


def sabotage(repo: Repo, base: str | None = None, limit: int = 12, seconds: float = 90,
             tests: str | None = None) -> tuple[int, str]:
    """(0 every fault was noticed | 1 some were not | 2 nothing could be proved, report).

    `tests`: a command for a part of the tests, when the whole `test_command` is too slow for this."""
    if not tests and not repo.test_command:
        raise CaseError(f"repo '{repo.name}' has no test_command in project.toml")
    began = time.monotonic()
    root = top_folder(repo.path)
    start = base_commit(repo.path, base or repo.base)
    paths = [p for p, content in sorted(changed_files(repo.path, start).items())
             if p.endswith(".py") and content != "deleted" and not is_test(p)]
    groups = {p: faults((root / p).read_bytes(), p, changed_lines(root, start, p)) for p in paths}
    groups = {p: g for p, g in groups.items() if g}
    if not groups:
        return 2, "nothing to sabotage: no changed Python code outside the tests has a line that can be altered"
    folder = tempfile.mkdtemp(prefix="case-sabotage-")
    try:
        copy = Path(folder) / root.name
        copy.mkdir()
        copy_repo(root, copy)
        where = copy / repo.path.resolve().relative_to(root)
        # Without .pyc files Python cannot reuse the previous version of a file altered within the same second.
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        command = stop_at_first(command_for_copy(tests or repo.test_command, repo.path))
        t0 = time.monotonic()
        code = run_quietly(command, where, seconds, env)
        if code != 0:
            return 2, ("the tests do not pass in a clean copy of the repo "
                       f"({'out of time' if code is None else f'exit {code}'}), so they prove nothing. They may need "
                       "files that git ignores, or be failing already: run case.py verify")
        each = max(10.0, (time.monotonic() - t0) * 3 + 5)

        def green(path: str, content: bytes) -> bool:
            original = (copy / path).read_bytes()
            (copy / path).write_bytes(content)
            try:
                left = seconds - (time.monotonic() - began)
                return run_quietly(command, where, max(1.0, min(each, left)), env) == 0
            finally:
                (copy / path).write_bytes(original)

        def in_time() -> bool:
            return time.monotonic() - began < seconds

        # A file that cannot even be imported must break the tests. If not, they do not use this copy of it, and
        # every fault in it would look unnoticed.
        unused, usable = [], []
        for p, group in groups.items():
            if not in_time():
                break
            if green(p, b"raise RuntimeError('case.py sabotage')\n"):
                unused.append(p)
            else:
                usable.append(group)
        chosen, survived, tried = pick(usable, limit), [], 0
        for f in chosen:
            if not in_time():
                break
            source = (copy / f.path).read_bytes()
            passed = green(f.path, source[:f.start] + f.new + source[f.end:])
            if not passed and not in_time():
                break  # it may have been cut short by the total time: it proves nothing
            tried += 1
            if passed:
                text = source.splitlines()[f.line - 1].decode("utf-8", "replace").strip()
                survived.append(f"  {f.path}:{f.line}: {f.what}, in: {text[:100]}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    total = sum(len(g) for g in groups.values())
    lines = [f"{tried} fault(s) tried of {total} possible in '{repo.name}': {tried - len(survived)} noticed by the "
             f"tests, {len(survived)} not"]
    if tests:
        lines.append(f"Only with these tests: {tests}")
    if survived:
        lines += ["The tests still pass with these faults:", *survived]
    if unused:
        lines += ["The tests never load these files from the copy (no test uses them, or they are imported from an "
                  "installed package):", *(f"  {p}" for p in unused)]
    if tried < len(chosen) or len(usable) + len(unused) < len(groups):
        lines.append(f"Stopped at {seconds:g} s; give more time with --seconds")
    return (1 if survived or unused else 0 if tried else 2), "\n".join(lines)
