"""Do the tests notice a mistake? Small faults, one at a time, in the lines a task changed (mutation testing).

Everything runs on a temporary copy of the repo; the user's working tree is never written. Python, JavaScript
and TypeScript.
A fault that leaves the tests green is a line nobody checks: evidence for the reviewer, not a verdict.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from case_core import CaseError, Repo
from gates import command_for_copy, base_commit, changed_files, git, run_quietly, top_folder

COMPARE = {ast.Lt: ("<", "<="), ast.LtE: ("<=", "<"), ast.Gt: (">", ">="), ast.GtE: (">=", ">"),
           ast.Eq: ("==", "!="), ast.NotEq: ("!=", "=="), ast.Is: ("is", "is not"), ast.In: ("in", "not in")}
ARITHMETIC = {ast.Add: ("+", "-"), ast.Sub: ("-", "+"), ast.Mult: ("*", "+"), ast.Div: ("/", "*")}


JS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
TYPED = {".ts", ".tsx", ".mts", ".cts"}
JS_BREAK = b"throw new Error('case.py sabotage');\n"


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
    if p.suffix in JS and (re.search(r"[._-](test|spec)$|\.config$|\.d$", p.stem) or {"__tests__", "__mocks__"} & set(p.parts)):
        return True  # tests, and files with nothing to run or that only set up the tools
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


def js_faults(root: Path, files: dict[str, set[int] | None], seconds: float) -> tuple[list[list[Fault]], list[str]]:
    """The faults of each JavaScript or TypeScript file, and why some files could not be read. See sabotage_js.cjs."""
    node = shutil.which("node")
    if not node:
        return [], [f"  {p}: there is no `node`" for p in files]
    request = {"root": str(root), "files": [{"path": p, "lines": None if n is None else sorted(n)} for p, n in files.items()]}
    try:
        res = subprocess.run([node, "--expose-internals", "--no-warnings", str(Path(__file__).with_name("sabotage_js.cjs"))],
                             input=json.dumps(request), capture_output=True, text=True, encoding="utf-8", timeout=seconds)
        out = json.loads(res.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return [], [f"  {p}: it could not be read ({type(exc).__name__})" for p in files]
    groups: dict[str, list[Fault]] = {}
    for path, line, start, end, new, what in out["faults"]:
        groups.setdefault(path, []).append(Fault(path, line, start, end, new.encode(), what))
    return ([sorted(g, key=lambda f: (f.start, f.end, f.new)) for g in groups.values()],
            [f"  {p}: {why[:200]}" for p, why in out["unread"]])


def _link(target: Path, link: Path) -> None:
    if os.name == "nt":  # a junction: a symbolic link needs a permission
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def link_modules(root: Path, copy: Path) -> list[Path]:
    """Give the copy the node_modules of the repo, which git ignores. Returns the links, to undo them.

    Each package is a link inside a real folder, so that the caches the tools write there (.vite, .cache) stay in the
    copy. A package of the repo itself (a workspace) leads to the copy, where the faults are."""
    links: list[Path] = []
    folders = {p.parent.relative_to(copy) for p in copy.rglob("package.json")} | {Path()}
    for rel in sorted(folders):
        source, base = root / rel / "node_modules", root
        if not source.is_dir() and rel == Path():  # node looks further up too: the task's own folder is inside the repo
            source = next((p / "node_modules" for p in root.parents if (p / "node_modules").is_dir()), source)
            base = source.parent
        if not source.is_dir():
            continue
        entries = [(e, Path(e.name)) for e in source.iterdir() if not e.name.startswith((".", "@")) or e.name == ".bin"]
        for scope in source.glob("@*"):
            entries += [(e, Path(scope.name, e.name)) for e in scope.iterdir()] if scope.is_dir() else []
        for entry, name in entries:
            real = entry.resolve()
            if not real.is_dir():
                continue
            if real.is_relative_to(base) and "node_modules" not in real.relative_to(base).parts:
                real = copy / real.relative_to(base)
                if not real.is_dir():
                    continue
            link = copy / rel / "node_modules" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            _link(real, link)
            links.append(link)
    return links


def clean_up(folder: Path, links: list[Path]) -> None:
    """Delete the copy. The links go first: nothing may follow them into the repo's own node_modules."""
    for link in links:
        try:
            os.rmdir(link) if os.name == "nt" else link.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            if os.path.lexists(link):
                return  # better a leftover in the temporary folder
    shutil.rmtree(folder, ignore_errors=True)


class Types:
    """Does the project's own compiler accept a TypeScript file? One that it rejects is a fault nobody needs a test for."""

    def __init__(self, copy: Path, node: str, seconds: float) -> None:
        self.copy, self.node, self.seconds, self.configs = copy, node, seconds, {}

    def _tsc(self, near: Path) -> Path | None:
        return next((t for p in [near, *near.parents] if p.is_relative_to(self.copy)
                     and (t := p / "node_modules" / "typescript" / "lib" / "tsc.js").is_file()), None)

    def _run(self, tsc: Path, config: Path, seconds: float) -> int | None:
        return run_quietly(f'"{self.node}" "{tsc}" --noEmit -p "{config}"', config.parent, seconds)

    def _config(self, path: str) -> tuple[Path, Path] | None:
        """The compiler and the tsconfig that includes this file, if the project has no type error to begin with."""
        file = self.copy / path
        tsc = self._tsc(file.parent)
        for folder in file.parents if tsc else []:
            if not folder.is_relative_to(self.copy):
                break
            for config in sorted(folder.glob("tsconfig*.json"), key=lambda c: (len(c.name), c.name)):
                try:
                    res = subprocess.run([self.node, str(tsc), "--listFilesOnly", "-p", str(config)], cwd=folder,
                                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=self.seconds)
                except (OSError, subprocess.TimeoutExpired):
                    return None
                listed = {os.path.normcase(os.path.realpath(folder / line.strip())) for line in res.stdout.splitlines() if line.strip()}
                if os.path.normcase(os.path.realpath(file)) in listed:
                    return (tsc, config) if self._run(tsc, config, self.seconds) == 0 else None
        return None

    def knows(self, path: str) -> bool:
        if path not in self.configs:
            self.configs[path] = self._config(path)
        return self.configs[path] is not None

    def rejects(self, path: str, seconds: float) -> bool:
        """With the fault already in the copy."""
        code = self._run(*self.configs[path], seconds)
        return code is not None and code != 0


def stop_at_first(command: str) -> str:
    """pytest with -x, jest and vitest with --bail: one failing test is enough to know that a fault was noticed."""
    if re.match(r"\s*(npx\s+|pnpm\s+(exec\s+)?|yarn\s+)?(jest|vitest)(\s|$)", command) and not re.search(r"[|&;<>]|\s--bail\b", command):
        return f"{command.rstrip()} --bail=1"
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
             if (p.endswith(".py") or Path(p).suffix in JS) and content != "deleted" and not is_test(p)]
    groups = {p: faults((root / p).read_bytes(), p, changed_lines(root, start, p)) for p in paths if p.endswith(".py")}
    groups = {p: g for p, g in groups.items() if g}
    js = {p: changed_lines(root, start, p) for p in paths if not p.endswith(".py")}
    nothing = "nothing to sabotage: no changed Python, JavaScript or TypeScript code outside the tests has a line that can be altered"
    if not groups and not js:
        return 2, nothing
    folder, links = tempfile.mkdtemp(prefix="case-sabotage-"), []
    try:
        copy = Path(folder).resolve() / root.name
        copy.mkdir()
        copy_repo(root, copy)
        unread: list[str] = []
        if js:
            links = link_modules(root, copy)
            found, unread = js_faults(copy, js, seconds)
            groups |= {g[0].path: g for g in found}
        if not groups:
            return 2, "\n".join([nothing, *(["These files could not be read:", *unread] if unread else [])])
        where = copy / repo.path.resolve().relative_to(root)
        # Without .pyc files Python cannot reuse the previous version of a file altered within the same second.
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        if js:
            env.setdefault("CI", "1")  # vitest and others would stay waiting for changes
        command = stop_at_first(command_for_copy(tests or repo.test_command, repo.path))
        t0 = time.monotonic()
        code = run_quietly(command, where, seconds, env)
        if code != 0:
            return 2, ("the tests do not pass in a clean copy of the repo "
                       f"({'out of time' if code is None else f'exit {code}'}), so they prove nothing. They may need "
                       "files that git ignores, or be failing already: run case.py verify")
        each = max(10.0, (time.monotonic() - t0) * 3 + 5)

        types = Types(copy, shutil.which("node") or "node", max(1.0, seconds / 2))

        def green(path: str, content: bytes, check_types: bool = False) -> bool | None:
            """Whether the tests pass with this content; None if the compiler already rejects it."""
            original = (copy / path).read_bytes()
            (copy / path).write_bytes(content)
            try:
                left = seconds - (time.monotonic() - began)
                if check_types and types.knows(path) and types.rejects(path, max(1.0, left)):
                    return None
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
            if green(p, b"raise RuntimeError('case.py sabotage')\n" if p.endswith(".py") else JS_BREAK):
                unused.append(p)
            else:
                usable.append(group)
        chosen, survived, tried, rejected = pick(usable, limit), [], 0, 0
        spare = pick([[f for f in g if f not in chosen] for g in usable], 2 * limit) if js else []  # for the rejected ones
        cut = False
        for f in [*chosen, *spare]:
            if tried >= limit:
                break
            if not in_time():
                cut = True
                break
            source = (copy / f.path).read_bytes()
            passed = green(f.path, source[:f.start] + f.new + source[f.end:], Path(f.path).suffix in TYPED)
            if not passed and not in_time():
                cut = True
                break  # it may have been cut short by the total time: it proves nothing
            if passed is None:
                rejected += 1
                continue
            tried += 1
            if passed:
                text = source.splitlines()[f.line - 1].decode("utf-8", "replace").strip()
                survived.append(f"  {f.path}:{f.line}: {f.what}, in: {text[:100]}")
        untyped = [p for p, config in types.configs.items() if config is None]
    finally:
        clean_up(Path(folder), links)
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
    if unread:
        lines += ["These files could not be read, so nobody has checked them:", *unread]
    if rejected:
        lines.append(f"{rejected} more left out: the TypeScript compiler already rejects them")
    if untyped and tried:
        lines += ["The types of these files could not be checked (no tsconfig includes them, or it has errors), so the compiler "
                  "may notice some of these faults:", *(f"  {p}" for p in untyped)]
    if cut or len(usable) + len(unused) < len(groups):
        lines.append(f"Stopped at {seconds:g} s; give more time with --seconds")
    return (1 if survived or unused or (unread and tried) else 0 if tried else 2), "\n".join(lines)
