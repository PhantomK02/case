"""The state of projects, tasks, journals and research, as `case.py status` prints it. Read only."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from _vault import parse_frontmatter, read_text, split_frontmatter
from case_core import TASK_STATUSES, CaseError, Project, Vault, scan

SCHEMA_VERSION = 1
RECENT = 5
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _git_dir(repo: Path) -> Path | None:
    dot = repo / ".git"
    if dot.is_dir():
        return dot
    if dot.is_file():  # worktree or submodule: "gitdir: <path>"
        m = re.match(r"gitdir:\s*(.+)", dot.read_text(encoding="utf-8").strip())
        if m:
            p = Path(m.group(1))
            return p if p.is_absolute() else (repo / p).resolve()
    return None



def git_branch(repo: Path) -> str | None:
    gd = _git_dir(repo)
    try:
        head = (gd / "HEAD").read_text(encoding="utf-8").strip() if gd else ""
    except OSError:
        return None
    return head[len("ref: refs/heads/"):] if head.startswith("ref: refs/heads/") else None



def git_remote_url(repo: Path) -> str | None:
    gd = _git_dir(repo)
    if gd and not (gd / "config").exists() and (gd / "commondir").exists():
        gd = (gd / (gd / "commondir").read_text(encoding="utf-8").strip()).resolve()
    try:
        text = (gd / "config").read_text(encoding="utf-8") if gd else ""
    except OSError:
        return None
    m = re.search(r'\[remote "origin"\][^\[]*?\burl\s*=\s*(\S+)', text)
    return public_url(m.group(1)) if m else None



def public_url(url: str) -> str | None:
    """https URL without credentials, also for SSH remotes. None if it is not a web host URL."""
    url = url.strip()
    m = re.match(r"^(?:ssh://)?[^@/\s]+@([^:/\s]+)(?::\d+)?[:/](.+?)(?:\.git)?/?$", url)
    if m and not url.startswith("http"):
        host, path = m.groups()
        if host != "bitbucket.org" and "github" not in host:  # Data Center SSH uses /<project>/<repo>
            return f"https://{host}/projects/{path.split('/')[0].upper()}/repos/{path.split('/')[-1]}"
        return f"https://{host}/{path}"
    m = re.match(r"^(https?)://(?:[^@/]+@)?([^/]+)(/.*?)(?:\.git)?/?$", url)
    return f"{m.group(1)}://{m.group(2)}{m.group(3)}" if m else None


def _pr(fm: dict) -> dict | None:
    url = (fm.get("pr") or "").strip()
    if not url:
        return None
    m = re.search(r"/(?:pull-requests|pull|merge_requests)/(\d+)", url)
    state = fm.get("pr_state", "unknown")
    return {
        "number": int(m.group(1)) if m else None,
        "url": public_url(url) or url,
        "state": state if state in ("open", "merged", "declined") else "unknown",
    }



def _tasks(project: Project, errors: list) -> list[dict]:
    tasks = []
    folder = project.dir / "tasks"
    for f in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        fm = parse_frontmatter(read_text(f)) or {}
        status = fm.get("status", "")
        if status not in TASK_STATUSES or not fm.get("id"):
            errors.append({"vault": project.vault.id, "message": f"{project.slug}: task {f.stem} has no id or an invalid status"})
            continue
        updated = fm.get("updated", "")
        tasks.append({
            "id": fm["id"], "title": fm.get("title", ""), "status": status,
            "priority": fm.get("priority") if fm.get("priority") in ("low", "medium", "high") else "medium",
            "agent": fm.get("agent") or None, "updated": updated if DATE_RE.match(updated) else None,
            "branch": fm.get("branch") or None, "pr": _pr(fm),
        })
    return tasks



def _journal(project: Project) -> list[dict]:
    folder = project.dir / "journal"
    files = sorted((f for f in folder.glob("*.md") if DATE_RE.match(f.stem)), reverse=True) if folder.is_dir() else []
    out = []
    for f in files[:RECENT]:
        _, body = split_frontmatter(read_text(f))
        closing = body.split("## Cierre", 1)[1] if "## Cierre" in body else body
        lines = [re.sub(r"^[-*]\s*(\*\*[^*]+\*\*:?)?\s*", "", ln).strip() for ln in closing.split("\n")]
        summary = next((ln for ln in lines if ln and not ln.startswith(("<!--", "#"))), "")
        out.append({"date": f.stem, "summary": summary[:200]})
    return out



def _research(project: Project) -> list[dict]:
    folder = project.dir / "research"
    items = []
    for f in folder.glob("*.md") if folder.is_dir() else []:
        text = read_text(f)
        fm = parse_frontmatter(text) or {}
        h1 = re.search(r"^# (.+)$", text, re.M)
        date = fm.get("updated") or fm.get("date") or f.stem[:10]
        items.append({"title": fm.get("topic") or (h1.group(1).strip() if h1 else f.stem),
                      "date": date if DATE_RE.match(date) else None})
    items.sort(key=lambda r: r["date"] or "", reverse=True)
    return items[:RECENT]



def project_status(project: Project, errors: list) -> dict:
    tasks = _tasks(project, errors)
    in_progress = sorted((t for t in tasks if t["status"] == "in_progress"),
                         key=lambda t: (t["updated"] or "", t["id"]), reverse=True)
    return {
        "slug": project.slug, "name": project.name, "vault": project.vault.id, "prefix": project.prefix,
        "state": project.state, "git_provider": project.git_provider,
        "rules": [{"text": r.text, "level": r.level} for r in project.rules],
        "current_task": in_progress[0]["id"] if in_progress else None,
        "tasks": tasks,
        "repos": [{"name": r.name, "provider": project.git_provider, "branch": git_branch(r.path),
                   "url": git_remote_url(r.path)} for r in project.repos],
        "journal": _journal(project),
        "research": _research(project),
    }



def build_status(vaults: list[Vault], only: str | None = None) -> dict:
    projects, scan_errors = scan(vaults)
    errors = [{"vault": v, "message": m} for v, m in scan_errors]
    if only is not None:
        projects = [p for p in projects if p.slug == only]
        if not projects:
            raise CaseError(f"unknown project: {only}")
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "vaults": [{"id": v.id, "name": v.name} for v in vaults],
        "projects": [project_status(p, errors) for p in projects],
        "errors": errors,
    }
