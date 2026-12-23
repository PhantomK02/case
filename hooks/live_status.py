"""Tells external viewers which agent is working (`<temp>/case-live/<project>.json`).

At the end of a turn it also saves the project's history, if its vault has one (`case.py history`).

A Claude Code hook that only informs: it runs in the background, apart from the safety hook, and never blocks a call.
It writes when a Skill or an Agent starts and clears when the Agent or the turn ends. If the end is never seen (an
interrupted turn), viewers let the status expire.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from case_core import AGENTS, clear_live_status, find_project, live_status_path, write_live_status  # noqa: E402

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


def record(slug: str, tool: str, data: dict) -> None:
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
        write_live_status(slug, agent, "skill", msg, task=task, pid=False)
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
        write_live_status(slug, agent, "subagent", msg, task=task, pid=False)


def clear(slug: str) -> None:
    """Clear what this hook wrote, never the status of a `case.py verify` or a Gemini turn still running."""
    try:
        now = json.loads(live_status_path(slug).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if now.get("active") and now.get("phase") in ("skill", "subagent"):
        clear_live_status(slug, agent=now.get("agent") or "", task=now.get("task"), started_at=now.get("started_at"))


def main() -> None:
    slug = os.environ.get("CASE_PROJECT", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", slug) or os.environ.get("CASE_READONLY", "").strip() == "1":
        return
    req = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    if req.get("hook_event_name") == "PreToolUse":
        record(slug, req.get("tool_name", ""), req.get("tool_input") or {})
    elif (req.get("tool_response") or {}).get("status") != "async_launched":  # that agent is still working
        clear(slug)
    if req.get("hook_event_name") == "Stop":
        import history
        project = find_project(slug)
        if project.vault.history:
            history.save(project)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # it only informs
        pass
