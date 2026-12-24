"""`casectl init`: set up CASE for the git repo you are in. It shows what it found, lets you correct it and asks before
writing anything. Only for the user: the safety hook does not let an agent run it."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import os
from pathlib import Path

import case
import checks
import plugin_setup
import workspace
from case_core import ENGINE, PREFIX_RE, SLUG_RE, CaseError, Project, config_path, installed, is_within, load_vaults, scan
from gates import try_git

YES = ("y", "yes", "s", "si", "sí")


def test_commands(repo: Path) -> list[str]:
    """Commands that may run the repo's tests, the most likely first. A guess: the user confirms it."""
    def text(name: str) -> str:
        try:
            return (repo / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    out = []
    pytest = (repo / "pytest.ini").exists() or "[tool.pytest" in text("pyproject.toml") or "[tool:pytest]" in text("setup.cfg")
    if pytest or any((repo / "tests").glob("**/test_*.py")) or any(repo.glob("test_*.py")):
        if (repo / "uv.lock").exists():
            out.append("uv run pytest -q")
        for python in (Path(".venv/Scripts/python.exe"), Path(".venv/bin/python")):
            if (repo / python).exists():
                out.append(f"{python} -m pytest -q")
        out.append("python -m pytest -q")
    try:
        script = json.loads(text("package.json") or "{}").get("scripts", {}).get("test", "")
    except (ValueError, AttributeError):
        script = ""
    if script and "no test specified" not in script:
        tool = next((t for f, t in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun run")) if (repo / f).exists()), "npm")
        out.append(f"{tool} test")
    out += [c for f, c in (("Cargo.toml", "cargo test"), ("go.mod", "go test ./...")) if (repo / f).exists()]
    if any(repo.glob("*.sln")) or any(repo.glob("*.slnx")):
        out.append("dotnet test")
    if re.search(r"(?m)^test:", text("Makefile")):
        out.append("make test")
    return out


def base_branches(repo: Path) -> list[str]:
    names = [try_git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"), "origin/develop", "develop", "origin/main",
             "origin/master", "main", "master"]
    found = [n for n in names if n and try_git(repo, "rev-parse", "--verify", "--quiet", n)]
    return [n for i, n in enumerate(found) if n not in found[:i] and f"origin/{n}" not in found]


def provider(repo: Path) -> str:
    url = try_git(repo, "remote", "get-url", "origin").lower()
    return next((p for p in ("github", "bitbucket") if p in url), "none")


def owner(repo: Path, projects: list[Project]) -> Project | None:
    """The project that already has this repo: the same folder, one inside the other, or another worktree of it."""
    def common(path: Path) -> str:
        return os.path.normcase(try_git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")) if path.is_dir() else ""
    mine = common(repo)
    return next((p for p in projects for r in p.repos
                 if is_within(repo, r.path) or is_within(r.path, repo) or mine and common(r.path) == mine), None)


def _prefix(slug: str, used: set[str]) -> str:
    words = [w for w in slug.upper().split("-") if w]
    first = ("".join(w[0] for w in words) if len(words) > 2 else "".join(words))[:4]
    first = first if first[:1].isalpha() else f"P{first}"[:4]
    return next(p for p in (first, *(f"{first}{n}" for n in range(2, 1000))) if p not in used)


def init(cwd: Path) -> int:
    if not sys.stdin.isatty():
        raise CaseError("run it in your own terminal: it asks before writing")

    def ask(question: str, default: str = "", others: list[str] = ()) -> str:
        also = f" (also found: {', '.join(others)})" if others else ""
        return input(f"{question}{also}{f' [{default}]' if default else ''}: ").strip() or default

    def agree(question: str) -> bool:
        return input(f"{question} [y/N] ").strip().lower() in YES

    top = try_git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        raise CaseError("run it inside a git repo")
    repo = Path(top).resolve()
    if is_within(repo, ENGINE):
        raise CaseError("this is the CASE engine: run it inside the repo you want to work on")

    new_config = not config_path().exists()
    if new_config:
        print("CASE keeps tasks and notes in a folder of its own, a vault, outside your repos.")
        folder = Path(ask("Folder for the vault", str((Path.home() if installed() else ENGINE.parent) / "case-vault"))).expanduser().resolve()
        if is_within(folder, repo) or is_within(folder, ENGINE) or is_within(repo, folder):
            raise CaseError("the vault must be outside the repo and outside the engine")
        vault_id, projects = "personal", []
    else:
        vaults = load_vaults()
        projects, _ = scan(vaults)
        if taken := owner(repo, projects):
            raise CaseError(f"this repo already belongs to project '{taken.slug}': {taken.dir}")
        ids = [v.id for v in vaults]
        vault_id = ids[0] if len(ids) == 1 else ask("Vault", ids[0], ids[1:])
        if vault_id not in ids:
            raise CaseError(f"unknown vault '{vault_id}'")

    name = ask("Project name", repo.name)
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"
    prefix = ask("Prefix of its tasks", _prefix(slug, {p.prefix for p in projects})).upper()
    if not SLUG_RE.match(slug) or not PREFIX_RE.match(prefix):
        raise CaseError(f"'{slug}' or '{prefix}' is not valid: a shorter name, and a prefix of 1-10 letters or digits")
    if any(p.slug == slug or p.prefix == prefix for p in projects):
        raise CaseError(f"there is already a project '{slug}' or with the prefix {prefix}")
    tests = test_commands(repo)
    test = ask("Command that runs the tests (- for none)", tests[0] if tests else "-", tests[1:])
    test = "" if test == "-" else test
    bases = base_branches(repo)
    base = ask("Branch the work starts from", bases[0] if bases else try_git(repo, "branch", "--show-current"), bases[1:])
    if base and not try_git(repo, "rev-parse", "--verify", "--quiet", base) and try_git(repo, "rev-parse", "-q", "--verify", "HEAD"):
        raise CaseError(f"'{repo.name}' has no branch '{base}'")
    email = ask("Email of its commits", try_git(repo, "config", "user.email"))
    git_provider = provider(repo)

    print(f"\nProject  {slug} ({prefix}-001…), in vault {vault_id}\nRepo     {repo}\nTests    {test or 'none'}\nBase     {base or '?'}\n"
          f"Git      {git_provider}, commits as {email or '?'}")
    if not agree("Create it?"):
        print("nothing written")
        return 1

    def quoted(value: str) -> str:
        return json.dumps(value, ensure_ascii=False)
    if new_config:
        (folder / "projects").mkdir(parents=True, exist_ok=True)
        config_path().write_text(f'[[vaults]]\nid = "personal"\nname = "Personal"\npath = {quoted(folder.as_posix())}\n\n'
                                 f'[hub]\npath = {quoted((folder.parent / "case-hub").as_posix())}\n', encoding="utf-8")
    vaults = load_vaults()
    project = workspace.new_project(vaults, slug, vault_id, name, prefix, git_provider)
    toml = project.dir / "project.toml"
    lines = [f"name = {quoted(repo.name)}", f"path = {quoted(repo.as_posix())}", *([f"base = {quoted(base)}"] if base else []),
             *([f"test_command = {quoted(test)}"] if test else [])]
    text = toml.read_text(encoding="utf-8").replace('commit_email = ""', f"commit_email = {quoted(email)}")
    toml.write_text(re.sub(r"# \[\[repos\]\]\n(# .*\n)+", lambda _: "[[repos]]\n" + "\n".join(lines) + "\n", text), encoding="utf-8")
    project = case.find_project(slug, vaults)
    workspace.sync_project(project)
    workspace.sync_hub(vaults)
    print(f"created {project.dir}")

    if test and agree("Run the tests now, to see that the command works?"):
        print(checks.verify(project)[1])
    if plugin_setup.plugin_problem() and agree("Install or update the CASE plugin in Claude Code?"):
        try:
            print("\n".join(plugin_setup.setup()))
        except (CaseError, OSError, subprocess.SubprocessError) as exc:
            print(f"the plugin was not installed ({exc}). Later: casectl setup")
    if agree("Mark the project's folder as trusted in ~/.claude.json? Otherwise Claude Code asks when you open it."):
        plugin_setup.trust(project)
    print("\n".join(plugin_setup.write_launchers()))
    print(f'\nNow: cd "{project.dir}", run `claude` and type /case:pm load the context')
    return 0
