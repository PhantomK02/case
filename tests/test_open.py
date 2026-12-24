"""`casectl open`: which project it opens, how, and when it refuses. With a made-up `claude`."""

from __future__ import annotations

import json
import os
import subprocess

import case
import pytest
from conftest import write

FAKE = """import json, os, pathlib, sys
pathlib.Path(os.environ["FAKE_LOG"]).write_text(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ)}))
sys.exit(7)
"""


@pytest.fixture
def opened(world, monkeypatch):
    log = world["root"] / "claude-log.json"
    monkeypatch.setenv("CASE_CLAUDE", str(write(world["root"] / "fake_claude.py", FAKE)))
    monkeypatch.setenv("FAKE_LOG", str(log))
    for name in ("CLAUDECODE", "CASE_PROJECT"):
        monkeypatch.delenv(name, raising=False)
    write(world["billing"] / "tasks" / "BIL-020-retry.md", "---\nid: BIL-020\nstatus: backlog\n---\n")
    assert case.main(["sync"]) == 0

    def run(*args, at=None):
        monkeypatch.chdir(at or world["root"])
        code = case.main(["open", *args])
        return code, json.loads(log.read_text()) if log.exists() else None
    return run


def test_from_the_repo_it_opens_the_projects_folder_and_writes_nothing(world, opened, monkeypatch):
    monkeypatch.setenv("CASE_READONLY", "1")  # left by another session
    inside = world["billing_repo"] / "src"
    inside.mkdir(exist_ok=True)
    before = sorted(world["billing_repo"].rglob("*"))
    code, seen = opened(at=inside)
    assert code == 7 and seen["args"] == []
    assert os.path.samefile(seen["cwd"], world["billing"])
    assert seen["env"]["CASE_PROJECT"] == "billing" and "CASE_READONLY" not in seen["env"]
    assert sorted(world["billing_repo"].rglob("*")) == before


def test_another_worktree_of_the_repo_is_the_same_project(world, opened):
    repo, other = world["billing_repo"], world["root"] / "elsewhere-tree"
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x"],
                 ["worktree", "add", "-q", "-b", "other", str(other)]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    assert opened(at=other)[1]["env"]["CASE_PROJECT"] == "billing"


@pytest.mark.parametrize("args,project,passed", [
    (["billing"], "billing", []), (["bil-020"], "billing", ["--name", "BIL-020"]),
    (["billing", "--", "--continue", "-p", "x y"], "billing", ["--continue", "-p", "x y"]),
])
def test_a_project_or_a_task_by_name(opened, args, project, passed):
    _, seen = opened(*args)
    assert seen["env"]["CASE_PROJECT"] == project and seen["args"] == passed


def test_arguments_without_a_project_go_to_claude(world, opened):
    assert opened("--", "--continue", at=world["billing"])[1]["args"] == ["--continue"]


@pytest.mark.parametrize("args,error", [([], "not a project nor a repo"), (["BIL-999"], "unknown task"), (["nope"], "nope")])
def test_what_it_does_not_know(opened, capsys, args, error):
    assert opened(*args) == (2, None)
    assert error in capsys.readouterr().err


def test_it_does_not_open_a_session_without_its_hook(world, opened, capsys):
    (world["billing"] / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    assert opened("billing") == (2, None)
    assert "casectl sync" in capsys.readouterr().err


def test_an_agent_cannot_open_sessions(opened, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDECODE", "1")
    assert opened("billing") == (2, None)
    assert "your own terminal" in capsys.readouterr().err


def test_ctrl_c_is_left_to_claude(world, opened, monkeypatch):
    import open_session
    real, calls = open_session.subprocess.Popen.wait, []

    def wait(self, *a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise KeyboardInterrupt
        return real(self, *a, **kw)
    monkeypatch.setattr(open_session.subprocess.Popen, "wait", wait)
    assert opened("billing")[0] == 7 and len(calls) == 2
