"""CASE PreToolUse hook: keeps a session inside its project.

The project comes from CASE_PROJECT (set by the workspace settings and by TARS). Allowed:
  - read and write: the project folder, its repos, the system temp folder and the session's Claude memory;
  - read only: the CASE engine.
Everything else is blocked, as are shell commands that name other projects, dangerous commands and the
project's own `deny` rules. Exit code 2 blocks the call; the reason goes to stderr, where the agent reads it.
With CASE_READONLY=1 (external reviewers run by `case.py gemini`) nothing may be written and no shell runs.

It is a guard rail, not a sandbox: a shell command can still reach paths it does not spell out.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from case_core import (  # noqa: E402
    AGENTS, ENGINE, LIVE_STATUS_DIR_NAME, CaseError, claude_memory_dir, find_project, hub_dir, is_within,
    load_shared, load_vaults, scan, write_live_status,
)

READ_TOOLS = {"Read", "Glob", "Grep", "NotebookRead"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}

ALWAYS = [
    (r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)[a-z]*\s+(/|~|\$home|[a-z]:/?)(\s|$)", "deleting a whole drive or home folder"),
    (r"\bgit\b[^|;&]*?\bpush\b[^|;&]*\s(--force\b|-f\b|--force-with-lease\b)", "force push"),
    (r"\b(curl|wget|iwr|invoke-webrequest)\b[^|]*\|\s*(sh|bash|zsh|iex|invoke-expression|python)\b", "running a script downloaded from the internet"),
    (r"\b(mkfs|format\s+[a-z]:|diskpart|shutdown|reboot)\b", "system-level command"),
    (r"(^|[\s;|&])(cat|type|get-content|gc)\s+[^\n]*(\.env\b|id_rsa|\.ssh/|credentials)", "reading secrets"),
]
WRITE_VERBS = re.compile(
    r"(^|[\s;|&(])(rm|del|erase|rmdir|rd|mv|move|ren|rename|cp|copy|remove-item|move-item|rename-item|set-content"
    r"|add-content|out-file|clear-content|new-item|copy-item|robocopy|xcopy|truncate|tee|touch|mkdir|md)(\s|$)"
    r"|sed\s+-i|>{1,2}(?!&)",  # a redirection to a file; 2>&1 and >&2 only join streams
    re.I,
)
# Absolute paths in a shell command: drive paths, ~/..., and POSIX paths with at least two segments (so that
# Windows switches like /E are not taken for paths). /dev/null and NUL are always fine.
ABS_PATH = re.compile(r"(?<![\w.])(?:[a-zA-Z]:/|~/|/[\w.-]+/)[^\s\"'|;&<>()]*")
HARMLESS = {"/dev/null", "/dev/stdout", "/dev/stderr"}
# Words of a shell command, split on blanks and shell operators; quoted words are kept whole.
PATH_WORD = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s|;&<>()=]+")


PROTECTED_REASON = ("project.toml, CLAUDE.md, GEMINI.md, .claude/ and .agents/ are the project's settings and only "
                    "the user changes them. Show the user the exact change instead (for project.toml, the TOML to add).")
READONLY_REASON = ("this is a read-only session (CASE_READONLY): no writing and no shell. Read files with your file "
                   "tools; what needs a command (diffs, git log, test results) is in your brief; put what you would "
                   "write in your answer instead")


def block(reason: str) -> None:
    sys.stderr.write(f"Blocked by the CASE safety hook: {reason}\n")
    sys.exit(2)


FOLD = str.lower if os.name == "nt" else (lambda s: s)


def norm(text: str) -> str:
    """Forward slashes, Git Bash /c/... turned into c:/..., and lower case on Windows."""
    text = str(text).replace("\\", "/")
    if os.name == "nt":
        text = re.sub(r"(^|[\s\"'=(])/([a-zA-Z])/", r"\1\2:/", text)
    return FOLD(text)


def resolve(raw: str, cwd: Path) -> Path:
    s = str(raw).replace("\\", "/")
    m = re.match(r"^/([a-zA-Z])/(.*)$", s)
    if m and os.name == "nt":
        s = f"{m.group(1)}:/{m.group(2)}"
    p = Path(os.path.expanduser(s))
    return (p if p.is_absolute() else cwd / p).resolve()


def glob_base(pattern: str) -> str | None:
    """The fixed folder at the start of an absolute glob pattern, if any."""
    s = str(pattern).replace("\\", "/")
    if not re.match(r"^([a-zA-Z]:/|/|~/)", s):
        return None
    cut = re.search(r"[*?\[{]", s)
    return s[: cut.start()] if cut else s


def main() -> None:
    try:
        req = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        block("the hook could not read the tool call")
    tool = req.get("tool_name", "")
    data = req.get("tool_input") or {}
    cwd = Path(req.get("cwd") or os.getcwd()).resolve()

    if "--engine-root" in sys.argv:
        # Installed in the engine's own settings. Developing CASE itself is fine; a project session is not:
        # it must run in the project's workspace, where the full guard and the project's folders apply.
        if os.environ.get("CASE_PROJECT", "").strip():
            block("project sessions must start in the project's workspace, not in the CASE engine folder. "
                  "Use the folder printed by: python scripts/case.py workspace --project <slug>")
        sys.exit(0)

    try:
        vaults = load_vaults()
        shared = load_shared()
        hub = hub_dir()
    except CaseError as exc:
        block(str(exc))
    temp = Path(tempfile.gettempdir()).resolve()
    shared_read = [s.path for s in shared]
    shared_write = [s.path for s in shared if s.access == "write"]
    projects, _ = scan(vaults)

    if "--hub" in sys.argv:
        # The hub reads every project and writes only in its own folder.
        project, slug = None, "the hub"
        if not is_within(cwd, hub):
            block("hub sessions must start in the hub folder (python scripts/case.py hub).")
        write_roots = [hub, temp, claude_memory_dir(hub), *shared_write]
        read_roots = [*write_roots, ENGINE, *[v.path for v in vaults], *shared_read]
        foreign = []
        protected = [hub / ".claude", hub / ".agents", hub / "CLAUDE.md"]
    else:
        slug = os.environ.get("CASE_PROJECT", "").strip()
        if not slug:  # fall back to the workspace the session runs in
            here = next((p for p in projects if is_within(cwd, p.dir)), None)
            if here is None:
                block("CASE_PROJECT is not set and this folder is not a project workspace. "
                      "Open the session from the project's workspace (case.py workspace --project <slug>).")
            slug = here.slug
        try:
            project = find_project(slug, vaults)
        except CaseError as exc:
            block(str(exc))
        repos = [r.path for r in project.repos]
        if not any(is_within(cwd, root) for root in [project.dir, *repos]):
            block(f"this session's folder is not part of project '{slug}'. Start it from the project's workspace.")
        write_roots = [project.dir, *repos, temp, claude_memory_dir(project.dir), *shared_write]
        read_roots = [*write_roots, ENGINE, *shared_read]
        # Other projects, their repos, other vaults and the hub are always off limits, even inside an allowed
        # root (for example, a vault kept under the temp folder).
        own = [project.dir, *repos]
        # The engine stays readable even when it is also another project's repo (the project that develops
        # CASE): it is never a write root, so leaving it out of `foreign` only lets sessions read and run it.
        foreign = [d for p in projects if p.slug != slug for d in (p.dir, *(r.path for r in p.repos))
                   if not any(is_within(o, d) or is_within(d, o) for o in own) and not is_within(d, ENGINE)]
        foreign += [v.path for v in vaults if not is_within(project.dir, v.path)]
        foreign += [claude_memory_dir(p.dir) for p in projects if p.slug != slug]
        foreign += [hub]
        # Briefs that case.py gemini leaves for other projects' Gemini sessions, and other projects' live status.
        foreign += [temp / "case-gemini" / p.slug for p in projects if p.slug != slug]
        foreign += [temp / LIVE_STATUS_DIR_NAME / f"{p.slug}.json" for p in projects if p.slug != slug]
        # The project's settings are the user's: an agent that could edit them could remove this hook or plant
        # a command that `case.py verify` would later run outside it.
        protected = [project.dir / ".claude", project.dir / ".agents", project.dir / "CLAUDE.md",
                     project.dir / "GEMINI.md", project.dir / "project.toml"]
    where = f"project '{slug}'" if project else slug
    readonly = os.environ.get("CASE_READONLY", "").strip() == "1"

    def check_path(raw: str | None, roots: list[Path], verb: str) -> None:
        if not raw:
            return
        path = resolve(raw, cwd)
        # A folder that contains another project (the temp folder holding its Gemini briefs, a vault root) is
        # off limits too: a search or a listing there would reach into it.
        if (any(is_within(path, other) or is_within(other, path) for other in foreign)
                or not any(is_within(path, root) for root in roots)):
            block(f"{verb} outside {where} is not allowed: {raw}")

    def is_protected(path: Path) -> bool:
        return any(is_within(path, p) for p in protected)

    def names(cmd: str, path: Path) -> bool:
        return re.search(re.escape(norm(path).rstrip("/")) + r"(?=$|[/\s\"';|&)])", cmd) is not None

    if tool in READ_TOOLS:
        check_path(data.get("file_path") or data.get("notebook_path") or data.get("path"), read_roots, "reading")
        if tool == "Glob":
            check_path(glob_base(data.get("pattern", "")), read_roots, "reading")
    elif tool in WRITE_TOOLS:
        if readonly:
            block(READONLY_REASON)
        raw = data.get("file_path") or data.get("notebook_path")
        check_path(raw, write_roots, "writing")
        if raw and is_protected(resolve(raw, cwd)):
            block(PROTECTED_REASON)
    elif tool in SHELL_TOOLS:
        cmd = norm(data.get("command", ""))
        if readonly:  # no allowlist makes a shell read-only: read-only sessions get no shell at all
            block(READONLY_REASON)
        if WRITE_VERBS.search(cmd) or re.search(r"\bgit\b[^|;&]*\b(checkout|restore|reset|mv|rm)\b", cmd):
            for token in PATH_WORD.findall(data.get("command", "")):
                token = token.strip("\"'")
                if token and is_protected(resolve(token, cwd)):
                    block(PROTECTED_REASON)
            if re.search(r"(^|[\s/\"'])(\.claude|\.agents|claude\.md|gemini\.md|project\.toml)([\s/\"';|&)]|$)", cmd):
                block(PROTECTED_REASON)
        for pattern, reason in ALWAYS:
            if re.search(pattern, cmd, re.I):
                block(reason)
        for rule in (project.rules if project else []):
            for pattern in rule.deny:
                if re.search(pattern, cmd, re.I):
                    block(f"project rule: {rule.text}")
        for other in foreign:
            if names(cmd, other):
                block(f"the command names another project or vault ({other.name}); stay inside {where}")
        # Relative and absolute path-like words: none may point into another project, nor to a folder that
        # contains one (`..`, the vault root, a drive), since the command could then reach it.
        for token in PATH_WORD.findall(data.get("command", "")):
            token = token.strip("\"'")
            if not token or token in HARMLESS or not re.search(r"[/\\~]|^\.\.?$", token):
                continue
            path = resolve(token, cwd)
            if any(is_within(path, other) or is_within(other, path) for other in foreign):
                block(f"the command reaches outside {where} ({token}); stay inside it")
        if WRITE_VERBS.search(cmd):
            # Any path-like word of a writing command must be writable, except read-only paths that are not the
            # target of a redirection (a script run from the engine, for example). A copy or move into a
            # read-only folder is a known gap: the engine is a git repo, so it can be undone.
            raw_cmd = data.get("command", "")
            targets = {m.group(2) for m in re.finditer(r">{1,2}(?!&)\s*([\"']?)([^\s\"';|&<>]+)", raw_cmd)}
            for token in PATH_WORD.findall(raw_cmd):
                token = token.strip("\"'")
                if (not token or token in HARMLESS or token.startswith("-") or re.fullmatch(r"/[A-Za-z]{1,4}", token)
                        or not (re.search(r"[/\\~]|^\.\.?$", token) or token in targets)):
                    continue
                path = resolve(token, cwd)
                if any(is_within(path, other) for other in foreign):
                    block(f"this command may write outside {where}: {token}")
                if any(is_within(path, root) for root in write_roots):
                    continue
                if token in targets or not any(is_within(path, root) for root in read_roots):
                    block(f"this command may write outside {where}: {token}")
    elif tool in ("Skill", "Agent") and project and not readonly:
        _record_delegation_live_status(project.slug, tool, data)
    sys.exit(0)


TASK_ID_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d{3})\b")
SKILL_LIVE_MESSAGES = {
    "pm": "Coordinando el proyecto…",
    "developer": "Implementando cambios…",
    "git-manager": "Gestionando git…",
    "code-reviewer": "Revisando cambios…",
    "researcher": "Investigando…",
    "refuter": "Refutando propuestas…",
    "red-team": "Auditando seguridad (red-team)…",
    "optimizer": "Analizando latencia y costes…",
    "html-designer": "Diseñando entregable HTML…",
}


def _record_delegation_live_status(slug: str, tool: str, data: dict) -> None:
    """Emit a safe, path-free Spanish status line when Skill or Agent delegates inside a project."""
    text = f"{data.get('args', '')} {data.get('description', '')}"
    m = TASK_ID_RE.search(text)
    task = m.group(1) if m else None
    if tool == "Skill":
        raw = str(data.get("skill", "")).strip()
        agent = raw.split(":", 1)[-1]
        if agent not in AGENTS:
            return
        msg = SKILL_LIVE_MESSAGES.get(agent, f"Trabajando con {agent}…")
        if task and agent in ("developer", "code-reviewer", "red-team", "optimizer"):
            verb = {"developer": "Implementando", "code-reviewer": "Revisando",
                    "red-team": "Auditando seguridad de", "optimizer": "Optimizando"}[agent]
            msg = f"{verb} {task}…"
        write_live_status(slug, agent, "skill", msg, task=task)
    elif tool == "Agent":
        hint = f"{data.get('subagent_type', '')} {data.get('description', '')}".lower()
        agent = ""
        if "code-review" in hint or "code review" in hint:
            agent, msg = "code-reviewer", f"Revisando {task}…" if task else "Revisando cambios…"
        elif "refut" in hint:
            agent, msg = "refuter", f"Refutando {task}…" if task else "Refutando propuestas…"
        elif "red-team" in hint or "red_team" in hint:
            agent, msg = "red-team", f"Auditando seguridad de {task}…" if task else "Auditando seguridad (red-team)…"
        elif "optim" in hint:
            agent, msg = "optimizer", f"Optimizando {task}…" if task else "Analizando latencia y costes…"
        elif "explore" in hint or "research" in hint:
            agent, msg = "researcher", "Explorando el repositorio…"
        else:
            return
        write_live_status(slug, agent, "subagent", msg, task=task)


if __name__ == "__main__":
    main()
