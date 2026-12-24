"""CASE core: configuration, vaults and projects. Standard library only (Python 3.11+).

A vault is a local folder with `projects/<slug>/`. A project folder holds `project.toml`, `project.md`,
`tasks/`, `research/` and `journal/`, and is also the workspace where agent sessions run.
The slug is the folder name; it must be unique across all vaults.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
PREFIX_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}$")
TASK_STATUSES = ("backlog", "in_progress", "blocked", "review", "done", "superseded")
PROJECT_STATES = ("active", "paused", "archived")
GIT_PROVIDERS = ("github", "bitbucket", "none")
RULE_LEVELS = ("info", "warn", "block")
GATES = {
    "seal": "`git commit` needs a valid review seal (case.py seal)",
    "done": "only the user moves a task to `done` (case.py accept)",
    "secrets": "agents do not open files that hold secrets, and a commit may not contain one (case.py preflight)",
}


class CaseError(Exception):
    """A user-facing error: the message is shown as is."""


@dataclass(frozen=True)
class Vault:
    id: str
    name: str
    path: Path
    history: Path | None = None  # where case.py history keeps old versions, outside the vault
    gates: frozenset[str] = frozenset()  # the gates its new projects start with


@dataclass(frozen=True)
class Eval:
    """How a repo measures the quality of its prompts, models or retrieval: [repos.eval] in project.toml."""
    command: str
    paths: tuple[str, ...]
    min_score: float
    max_usd: float
    usd: float | None = None  # what a run costs, until there is one to look at


@dataclass(frozen=True)
class Repo:
    name: str
    path: Path
    test_command: str = ""
    base: str = ""
    eval: Eval | None = None
    holdout_command: str = ""  # runs the tests agents do not see; {holdout} is their folder


@dataclass(frozen=True)
class Rule:
    text: str
    level: str
    deny: tuple[str, ...] = ()
    hint: str = ""  # what to do instead, for the agent that hits the rule


@dataclass
class Project:
    slug: str
    name: str
    prefix: str
    state: str
    git_provider: str
    commit_email: str
    vault: Vault
    dir: Path
    repos: list[Repo] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    gates: frozenset[str] = frozenset()
    connectors: bool = True  # the user's claude.ai connectors, in this project's sessions


def holdout_dir(project: Project, repo: Repo) -> Path:
    """Where the user keeps the tests agents do not see: outside the project's folder, which its sessions read whole."""
    return project.vault.path / "holdout" / project.slug / repo.name


# --- configuration -----------------------------------------------------------------------------------

def installed() -> bool:
    """Did `casectl` (case_install.py) put the engine where it is?"""
    return (ENGINE.parent.name, ENGINE.name) == (".case", "engine")


def config_path() -> Path:
    """In the engine's folder; in ~/.case if casectl installed the engine there, so that replacing it loses nothing."""
    inside = ENGINE / "config.toml"
    return Path(os.environ.get("CASE_CONFIG") or (ENGINE.parent / "config.toml" if installed() and not inside.exists() else inside))


def load_vaults(path: Path | None = None) -> list[Vault]:
    path = path or config_path()
    if not path.exists():
        raise CaseError(f"No CASE configuration found. Copy config.example.toml to {path.name} and edit it.")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise CaseError(f"Invalid {path.name}: {exc}") from None
    vaults: list[Vault] = []
    seen: set[str] = set()
    for i, raw in enumerate(data.get("vaults", [])):
        vid = str(raw.get("id", ""))
        if not SLUG_RE.match(vid):
            raise CaseError(f"{path.name}: vaults[{i}].id must be lowercase letters, digits and dashes")
        if vid in seen:
            raise CaseError(f"{path.name}: duplicate vault id '{vid}'")
        seen.add(vid)
        if not raw.get("path"):
            raise CaseError(f"{path.name}: vault '{vid}' has no path")
        vpath = Path(raw["path"]).expanduser()
        if not vpath.is_absolute():
            vpath = path.parent / vpath
        history = _abs(raw["history"], path.parent) if raw.get("history") else None
        if history and (is_within(history, vpath.resolve()) or is_within(vpath.resolve(), history)):
            raise CaseError(f"{path.name}: the history of vault '{vid}' must be outside the vault")
        gates = raw.get("gates", [])
        if not isinstance(gates, list) or any(g not in GATES for g in gates):
            raise CaseError(f"{path.name}: the gates of vault '{vid}' must be a list with any of {', '.join(GATES)}")
        vaults.append(Vault(vid, str(raw.get("name") or vid), vpath.resolve(), history, frozenset(gates)))
    if not vaults:
        raise CaseError(f"{path.name} defines no [[vaults]]")
    return vaults


@dataclass(frozen=True)
class Shared:
    """A folder outside the vaults that every session may use: a notes inbox, a design library…"""
    id: str
    path: Path
    access: str  # "read" or "write"


def _load_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CaseError(f"Invalid {path.name}: {exc}") from None


def _abs(raw: str, base: Path) -> Path:
    p = Path(raw).expanduser()
    return (p if p.is_absolute() else base / p).resolve()


def load_shared(path: Path | None = None) -> list[Shared]:
    path = path or config_path()
    out = []
    for i, raw in enumerate(_load_toml(path).get("shared", [])):
        sid, access = str(raw.get("id", "")), raw.get("access", "read")
        if not SLUG_RE.match(sid) or not raw.get("path"):
            raise CaseError(f"{path.name}: shared[{i}] needs an id (lowercase, dashes) and a path")
        if access not in ("read", "write"):
            raise CaseError(f"{path.name}: shared '{sid}' access must be read or write")
        out.append(Shared(sid, _abs(raw["path"], path.parent), access))
    return out


GEMINI_ROLES = ("refuter", "code_review", "red_team", "research", "image", "cheap")
CODEX_ROLES = tuple(r for r in GEMINI_ROLES if r != "image")  # it reads and answers, no more


def _load_models(provider: str, roles: tuple[str, ...], path: Path | None) -> dict[str, str]:
    path = path or config_path()
    table = _load_toml(path).get(provider, {})
    if not isinstance(table, dict):
        raise CaseError(f"{path.name}: [{provider}] must be a table of role = \"model\"")
    out = {}
    for role, model in table.items():
        if role not in roles:
            raise CaseError(f"{path.name}: unknown [{provider}] role '{role}' (known: {', '.join(roles)})")
        if not isinstance(model, str) or not model.strip():
            raise CaseError(f"{path.name}: [{provider}] {role} must be a model name")
        out[role] = model.strip()
    return out


def load_gemini(path: Path | None = None) -> dict[str, str]:
    """[gemini] in config.toml: the Gemini model for each role CASE hands to the other model family."""
    return _load_models("gemini", GEMINI_ROLES, path)


def load_codex(path: Path | None = None) -> dict[str, str]:
    """[codex] in config.toml: the same for Codex. A role goes to one of the two, so it cannot be in both."""
    out = _load_models("codex", CODEX_ROLES, path)
    if both := sorted(set(out) & set(load_gemini(path))):
        raise CaseError(f"{(path or config_path()).name}: {', '.join(both)} in both [gemini] and [codex]; keep each role in one")
    return out


def hub_dir(path: Path | None = None) -> Path:
    """The CASE hub: the workspace for what spans projects (briefings, the daily close of all projects)."""
    path = path or config_path()
    return _abs(_load_toml(path).get("hub", {}).get("path", "case-hub"), path.parent)


# --- projects ----------------------------------------------------------------------------------------

def validate_project_data(data: dict, slug: str) -> list[str]:
    """Problems in a parsed project.toml (empty list if valid)."""
    problems = []
    if not SLUG_RE.match(slug):
        problems.append(f"folder name '{slug}' is not a valid slug (lowercase letters, digits and dashes)")
    if not isinstance(data.get("name"), str) or not data["name"].strip():
        problems.append("name is required")
    if not PREFIX_RE.match(str(data.get("prefix", ""))):
        problems.append("prefix must be 1-10 uppercase letters or digits, starting with a letter")
    if data.get("state", "active") not in PROJECT_STATES:
        problems.append(f"state must be one of {', '.join(PROJECT_STATES)}")
    if not isinstance(data.get("claude_ai_connectors", True), bool):
        problems.append("claude_ai_connectors must be true or false")
    if data.get("git_provider", "none") not in GIT_PROVIDERS:
        problems.append(f"git_provider must be one of {', '.join(GIT_PROVIDERS)}")
    gates = data.get("gates", {})
    if not isinstance(gates, dict) or any(k not in GATES or not isinstance(v, bool) for k, v in gates.items()):
        problems.append(f"[gates] only takes {' and '.join(GATES)}, each true or false")
    names = set()
    for i, repo in enumerate(data.get("repos", [])):
        if not repo.get("name") or not repo.get("path"):
            problems.append(f"repos[{i}] needs name and path")
        elif repo["name"] in names:
            problems.append(f"duplicate repo name '{repo['name']}'")
        if not isinstance(repo.get("test_command", ""), str):
            problems.append(f"repos[{i}].test_command must be a string")
        if not isinstance(repo.get("base", ""), str):
            problems.append(f"repos[{i}].base must be the name of a branch")
        hidden = repo.get("holdout_command", "")
        if not isinstance(hidden, str) or hidden and "{holdout}" not in hidden or re.search(r"[\"']\{holdout\}|\{holdout\}[^\s\"']*[\"']", hidden):
            problems.append(f"repos[{i}].holdout_command must be a command with {{holdout}}, without quotes, where the folder of "
                            "the hidden tests goes")
        if "eval" in repo:
            problems += [f"repos[{i}].eval{p}" for p in _eval_problems(repo["eval"])]
        names.add(repo.get("name"))
    for i, rule in enumerate(data.get("rules", [])):
        if not rule.get("text"):
            problems.append(f"rules[{i}] needs text")
        if rule.get("level", "info") not in RULE_LEVELS:
            problems.append(f"rules[{i}].level must be one of {', '.join(RULE_LEVELS)}")
        if not isinstance(rule.get("hint", ""), str):
            problems.append(f"rules[{i}].hint must be a string")
        for pattern in rule.get("deny", []):
            try:
                re.compile(pattern)
            except re.error as exc:
                problems.append(f"rules[{i}].deny '{pattern}': {exc}")
    return problems


def _eval_problems(raw: object) -> list[str]:
    def number(value: object) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if not isinstance(raw, dict):
        return [" must be a table"]
    out = [f".{k} is not known" for k in sorted(raw.keys() - {"command", "paths", "min_score", "max_usd", "usd"})]
    if not isinstance(raw.get("command"), str) or not raw["command"].strip():
        out.append(".command is required")
    if not isinstance(raw.get("paths"), list) or not raw["paths"] or not all(isinstance(p, str) and p for p in raw["paths"]):
        out.append(".paths must list the files that need an evaluation when they change")
    if not number(raw.get("min_score")):
        out.append(".min_score must be a number")
    if not number(raw.get("max_usd")) or raw["max_usd"] < 0:
        out.append(".max_usd must be 0 or more")
    if "usd" in raw and (not number(raw["usd"]) or raw["usd"] < 0):
        out.append(".usd must be 0 or more")
    return out


def load_project(vault: Vault, folder: Path) -> Project:
    toml = folder / "project.toml"
    try:
        data = tomllib.loads(toml.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CaseError(f"{vault.id}/{folder.name}/project.toml: {exc}") from None
    problems = validate_project_data(data, folder.name)
    if problems:
        raise CaseError(f"{vault.id}/{folder.name}/project.toml: " + "; ".join(problems))
    repos = []
    for raw in data.get("repos", []):
        rpath = Path(raw["path"]).expanduser()
        repos.append(Repo(raw["name"], (rpath if rpath.is_absolute() else folder / rpath).resolve(),
                          raw.get("test_command", "").strip(), raw.get("base", "").strip(),
                          Eval(ev["command"].strip(), tuple(ev["paths"]), ev["min_score"], ev["max_usd"], ev.get("usd"))
                          if (ev := raw.get("eval")) else None, raw.get("holdout_command", "").strip()))
    rules = [Rule(r["text"], r.get("level", "info"), tuple(r.get("deny", [])), r.get("hint", "").strip()) for r in data.get("rules", [])]
    return Project(
        slug=folder.name, name=data["name"].strip(), prefix=data["prefix"],
        state=data.get("state", "active"), git_provider=data.get("git_provider", "none"),
        commit_email=str(data.get("commit_email", "")), vault=vault, dir=folder.resolve(),
        repos=repos, rules=rules, gates=frozenset(k for k, on in data.get("gates", {}).items() if on),
        connectors=data.get("claude_ai_connectors", True),
    )


def scan(vaults: list[Vault]) -> tuple[list[Project], list[tuple[str, str]]]:
    """All valid projects and the errors found, as (vault id, message). Never raises for a bad project."""
    projects: list[Project] = []
    errors: list[tuple[str, str]] = []
    for vault in vaults:
        root = vault.path / "projects"
        if not root.is_dir():
            errors.append((vault.id, "vault has no projects/ folder or cannot be read"))
            continue
        for folder in sorted(p for p in root.iterdir() if p.is_dir() and (p / "project.toml").exists()):
            try:
                projects.append(load_project(vault, folder))
            except CaseError as exc:
                errors.append((vault.id, str(exc)))
    by_slug: dict[str, Project] = {}
    by_prefix: dict[str, Project] = {}
    unique: list[Project] = []
    for p in projects:
        if p.slug in by_slug:
            errors.append((p.vault.id, f"project '{p.slug}' also exists in vault '{by_slug[p.slug].vault.id}'"))
            continue
        if p.prefix in by_prefix:
            errors.append((p.vault.id, f"project '{p.slug}' reuses prefix {p.prefix} of '{by_prefix[p.prefix].slug}'"))
            continue
        by_slug[p.slug], by_prefix[p.prefix] = p, p
        unique.append(p)
    return unique, errors


def find_project(slug: str, vaults: list[Vault] | None = None) -> Project:
    if not SLUG_RE.match(slug or ""):
        raise CaseError(f"'{slug}' is not a valid project slug")
    projects, errors = scan(vaults if vaults is not None else load_vaults())
    for p in projects:
        if p.slug == slug:
            return p
    detail = next((m for _, m in errors if f"'{slug}'" in m or f"/{slug}/" in m), "")
    known = ", ".join(p.slug for p in projects) or "none"
    raise CaseError(f"Unknown project '{slug}'. " + (f"{detail} " if detail else "") + f"Known projects: {known}.")


# --- helpers -----------------------------------------------------------------------------------------

def fold_path(path: Path | str) -> str:
    """The same text for every spelling of a path. macOS also ignores case, and normcase does not know."""
    text = os.path.normcase(path)
    return text.lower() if sys.platform == "darwin" else text


def is_within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([fold_path(path), fold_path(root)]) == fold_path(root)
    except ValueError:  # different drives on Windows
        return False


def claude_memory_dir(project_dir: Path) -> Path:
    """Folder where Claude Code keeps the auto-memory of a session started in project_dir."""
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(project_dir)) / "memory"


# --- live status (read-only signal for TARS HUD) -----------------------------------------------------

LIVE_STATUS_DIR_NAME = "case-live"
AGENTS = ("pm", "developer", "git-manager", "code-reviewer", "researcher", "refuter",
          "red-team", "optimizer", "html-designer")


def live_status_path(slug: str) -> Path:
    """Ephemeral per-project live status JSON under the system temp folder (outside vaults and repos)."""
    return Path(tempfile.gettempdir()).resolve() / LIVE_STATUS_DIR_NAME / f"{slug}.json"


def write_live_status(slug: str, agent: str, phase: str, message: str, *, active: bool = True,
                      task: str | None = None, model: str | None = None, started_at: str | None = None,
                      pid: bool = True) -> str | None:
    """Atomically write the project's live status for external viewers (e.g. TARS HUD). Never raises.

    Viewers drop a status whose process has ended: `pid=False` when the writer ends before the work does."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    start = started_at or now
    payload = {
        "schema_version": 1,
        "project": slug,
        "agent": agent,
        "phase": phase,
        "message": message,
        "task": task,
        "model": model,
        "active": active,
        "pid": os.getpid() if pid else None,
        "started_at": start,
        "updated_at": now,
    }
    target = live_status_path(slug)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return start


def clear_live_status(slug: str, *, agent: str = "", message: str = "", task: str | None = None,
                      model: str | None = None, started_at: str | None = None) -> None:
    """Mark the project's live status as idle/inactive. Never raises."""
    write_live_status(slug, agent, "idle", message, active=False, task=task, model=model, started_at=started_at)
