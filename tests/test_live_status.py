from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from conftest import ENGINE, write

import case
import checks
import reviewers
import workspace
import case_core

HOOK = ENGINE / "hooks" / "case_guard.py"
LIVE = ENGINE / "hooks" / "live_status.py"


def _iso_temp(monkeypatch, tmp_path: Path) -> Path:
    systmp = tmp_path / "systmp"
    systmp.mkdir(exist_ok=True)
    for k in ("TMP", "TEMP", "TMPDIR"):
        monkeypatch.setenv(k, str(systmp))
    monkeypatch.setattr(tempfile, "tempdir", str(systmp))
    return systmp


def test_write_and_clear_live_status_schema(monkeypatch, tmp_path):
    systmp = _iso_temp(monkeypatch, tmp_path)
    started = case_core.write_live_status(
        "shop", "code-reviewer", "gemini_code_review",
        "Revisando SHOP-014 con Gemini…", task="SHOP-014", model="gemini-4-neon-high",
    )
    path = systmp / "case-live" / "shop.json"
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["project"] == "shop"
    assert data["agent"] == "code-reviewer"
    assert data["phase"] == "gemini_code_review"
    assert data["message"] == "Revisando SHOP-014 con Gemini…"
    assert data["task"] == "SHOP-014"
    assert data["model"] == "gemini-4-neon-high"
    assert data["active"] is True
    assert data["pid"] == os.getpid()
    assert data["started_at"] == started and data["updated_at"]

    case_core.clear_live_status("shop", agent="code-reviewer", task="SHOP-014",
                                model="gemini-4-neon-high", started_at=started)
    cleared = json.loads(path.read_text(encoding="utf-8"))
    assert cleared["active"] is False
    assert cleared["phase"] == "idle"
    assert cleared["started_at"] == started


def test_guard_emits_live_status_on_skill_and_agent_and_blocks_other_projects(world):
    systmp = world["root"] / "systmp"
    systmp.mkdir(exist_ok=True)
    env = {**os.environ, "CASE_PROJECT": "billing", "TMP": str(systmp), "TEMP": str(systmp), "TMPDIR": str(systmp)}

    def run_hook(tool, tool_input, hook=LIVE, event="PreToolUse", **more):
        payload = {"hook_event_name": event, "tool_name": tool, "tool_input": tool_input, "cwd": str(world["billing"]), **more}
        return subprocess.run([sys.executable, str(hook)], input=json.dumps(payload),
                              capture_output=True, text=True, env=env)

    # Skill delegation updates live status
    res = run_hook("Skill", {"skill": "case:developer", "args": "BIL-001 — implement"})
    assert res.returncode == 0, res.stderr
    live = json.loads((systmp / "case-live" / "billing.json").read_text(encoding="utf-8"))
    assert live["agent"] == "developer" and live["phase"] == "skill"
    assert live["task"] == "BIL-001" and live["active"] is True
    assert "BIL-001" in live["message"]
    assert live["pid"] is None  # the hook has already ended: a viewer that looks for its process would drop the status

    # Subagent delegation updates live status
    res = run_hook("Agent", {"subagent_type": "general-purpose", "description": "BIL-001 — code review"})
    assert res.returncode == 0, res.stderr
    live = json.loads((systmp / "case-live" / "billing.json").read_text(encoding="utf-8"))
    assert live["agent"] == "code-reviewer" and live["phase"] == "subagent" and live["task"] == "BIL-001"

    # A background agent goes on after the call returns; one that has finished, or the end of the turn, clears it
    def active():
        return json.loads((systmp / "case-live" / "billing.json").read_text(encoding="utf-8"))["active"]
    run_hook("Agent", {}, event="PostToolUse", tool_response={"status": "async_launched"})
    assert active()
    run_hook("Agent", {}, event="PostToolUse", tool_response={"status": "completed"})
    assert not active()
    run_hook("Skill", {"skill": "case:pm"})
    assert active()
    run_hook("", {}, event="Stop")
    assert not active()

    # The status of a verify or a Gemini turn is not this hook's to clear, and it never blocks
    write(systmp / "case-live" / "billing.json", '{"active": true, "phase": "verify"}')
    run_hook("", {}, event="Stop")
    assert active()
    assert subprocess.run([sys.executable, str(LIVE)], input="not json", text=True, env=env).returncode == 0
    env["CASE_PROJECT"] = "../evil"
    run_hook("Skill", {"skill": "case:pm"})
    assert not list(systmp.glob("*.json"))
    env["CASE_PROJECT"] = "billing"

    # Isolation: another project's live status file is off limits
    other_live = write(systmp / "case-live" / "shop.json", '{"project":"shop"}\n')
    res = run_hook("Read", {"file_path": str(other_live)}, hook=HOOK)
    assert res.returncode == 2 and "reading outside" in res.stderr


def test_verify_writes_and_clears_live_status(world, monkeypatch):
    systmp = _iso_temp(monkeypatch, world["root"])
    toml = world["billing"] / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace(
        'path = "../../../repos/billing"',
        f'path = "../../../repos/billing"\ntest_command = "{sys.executable.replace(chr(92), "/")} -c \\"import pathlib, json; '
        f'd = json.loads(pathlib.Path(\'{(systmp / "case-live" / "billing.json").as_posix()}\').read_text(encoding=\'utf-8\')); '
        f'assert d[\'active\'] is True and d[\'phase\'] == \'verify\'\\""',
    ), encoding="utf-8")
    project = case.find_project("billing")
    code, out = checks.verify(project)
    assert code == 0, out
    after = json.loads((systmp / "case-live" / "billing.json").read_text(encoding="utf-8"))
    assert after["active"] is False and after["phase"] == "idle"


def test_gemini_live_meta_covers_all_roles():
    for role in case_core.GEMINI_ROLES:
        agent, phase, msg = reviewers._gemini_live_meta(role, "SHOP-014")
        assert phase.startswith("gemini_") and msg.endswith("…")
        assert "C:" not in msg and "/" not in msg
    assert reviewers._gemini_live_meta("code_review", "SHOP-014") == (
        "code-reviewer", "gemini_code_review", "Revisando SHOP-014 con Gemini…",
    )
    assert reviewers._gemini_live_meta("red_team", None) == (
        "red-team", "gemini_red_team", "Auditando seguridad con Gemini…",
    )


def test_the_live_hook_runs_in_the_background_and_apart_from_the_safety_hook(world):
    hooks = workspace.settings_for(case.find_project("billing"))["hooks"]
    guard, live = hooks["PreToolUse"]
    assert "case_guard.py" in guard["hooks"][0]["command"] and "Skill" not in guard["matcher"]
    assert live["matcher"] == "Skill|Agent"
    for entry in (live, *hooks["PostToolUse"], *hooks["Stop"]):
        hook = entry["hooks"][0]
        assert "live_status.py" in hook["command"] and hook["async"] is True and "onFailure" not in hook
