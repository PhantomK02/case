"""The hub workspace and the shared folders (notes inbox, design library)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import case
from conftest import ENGINE
from test_case_guard import allowed, blocked

HOOK = ENGINE / "hooks" / "case_guard.py"


def hub_call(world, tool, tool_input, cwd=None):
    systmp = world["root"] / "systmp"
    systmp.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "CASE_PROJECT"}
    env.update({"CASE_HUB": "1", "TMP": str(systmp), "TEMP": str(systmp), "TMPDIR": str(systmp)})
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or world["hub"])}
    res = subprocess.run([sys.executable, str(HOOK), "--hub"], input=json.dumps(payload),
                         capture_output=True, text=True, env=env)
    return res.returncode, res.stderr


# --- shared folders in project sessions --------------------------------------------------------------

def test_shared_read_folder(world):
    allowed(world, "Read", {"file_path": str(world["inbox"] / "notes.pdf")})
    blocked(world, "Write", {"file_path": str(world["inbox"] / "x.md")}, "writing outside")


def test_shared_write_folder(world):
    allowed(world, "Write", {"file_path": str(world["library"] / "style-guide.md")})


def test_project_cannot_reach_the_hub(world):
    blocked(world, "Read", {"file_path": str(world["hub"] / "briefings" / "x.md")}, "reading outside")


def test_settings_list_shared_folders(world, capsys):
    case.main(["sync", "--project", "shop"])
    capsys.readouterr()
    settings = json.loads((world["shop"] / ".claude" / "settings.json").read_text(encoding="utf-8"))
    dirs = settings["permissions"]["additionalDirectories"]
    assert str(world["inbox"].resolve()) in dirs and str(world["library"].resolve()) in dirs


# --- hub ---------------------------------------------------------------------------------------------

def test_sync_creates_the_hub(world, capsys):
    case.main(["sync"])
    out = capsys.readouterr().out
    assert "synced hub" in out
    settings = json.loads((world["hub"] / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings["env"]["CASE_HUB"] == "1" and "--hub" in settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert str(world["personal"].resolve()) in settings["permissions"]["additionalDirectories"]
    assert (world["hub"] / "briefings").is_dir() and "CASE hub" in (world["hub"] / "CLAUDE.md").read_text(encoding="utf-8")


def test_hub_reads_every_project_and_writes_only_its_folder(world):
    assert hub_call(world, "Read", {"file_path": str(world["shop"] / "project.toml")})[0] == 0
    assert hub_call(world, "Grep", {"pattern": "x", "path": str(world["work"])})[0] == 0
    assert hub_call(world, "Write", {"file_path": "briefings/2026-12-14-daily.md"})[0] == 0
    code, err = hub_call(world, "Write", {"file_path": str(world["billing"] / "tasks" / "x.md")})
    assert code == 2 and "writing outside the hub" in err
    code, err = hub_call(world, "Bash", {"command": f"echo x > {str(world['billing']).replace(chr(92), '/')}/x.md"})
    assert code == 2 and "may write outside the hub" in err
    code, err = hub_call(world, "Edit", {"file_path": ".claude/settings.json"})
    assert code == 2 and "only the user changes them" in err


def test_hub_session_must_start_in_the_hub(world):
    code, err = hub_call(world, "Read", {"file_path": "x"}, cwd=world["billing"])
    assert code == 2 and "hub folder" in err


def test_hub_cli_prints_folder(world, capsys):
    case.main(["hub"])
    assert capsys.readouterr().out.strip() == str(world["hub"].resolve())


def test_shared_cli(world, capsys):
    assert case.main(["shared", "--id", "inbox"]) == 0
    assert capsys.readouterr().out.strip() == str(world["inbox"].resolve())
    assert case.main(["shared", "--id", "nope"]) == 2
    capsys.readouterr()
    case.main(["shared"])
    out = capsys.readouterr().out
    assert "inbox\tread\t" in out and "library\twrite\t" in out
