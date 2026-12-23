"""`case.py board`, on the made-up world and on real (temporary) git repos."""

from __future__ import annotations

import case
import gates
from board import board
from case_core import load_vaults
from conftest import task, write
from test_gates import ready_repo, seal, shop  # noqa: F401


def test_open_tasks_of_every_project_and_only_a_count_of_the_done_ones(world):
    text = board(load_vaults(), width=100)
    assert "Shop  [personal/shop]" in text and "no open tasks" in text
    lines = text.splitlines()
    assert next(i for i, x in enumerate(lines) if "BIL-002" in x) < next(i for i, x in enumerate(lines) if "BIL-001" in x)
    assert "pull request 42 open" in text and "BIL-003" not in text and "1 done" in text
    assert "1 file(s) could not be read" in text and max(map(len, lines)) <= 100


def test_it_says_what_the_code_of_now_has_passed(shop):  # noqa: F811
    project, repo = shop["project"], shop["project"].repos[0]
    assert "seal none" in board(load_vaults(), "billing")
    seal(shop)
    start, files = gates.current_state(project, "BIL-020", repo)
    gates.keep_sabotage(project, "BIL-020", repo, gates.fingerprint(start, files), 0, "ok")
    assert "seal valid · sabotage passed" in board(load_vaults(), "billing")
    write(shop["repo"] / "app.py", "changed = 1\n")
    assert "seal EXPIRED · sabotage of an older version" in board(load_vaults(), "billing")


def test_it_shows_the_project_you_are_in(world, capsys, monkeypatch):
    task(world["shop"], "SHOP-001", "backlog", "2026-12-11")
    monkeypatch.delenv("CASE_PROJECT", raising=False)
    monkeypatch.chdir(world["root"])
    assert case.main(["board"]) == 0
    out = capsys.readouterr().out
    assert "SHOP-001" in out and "BIL-001" in out
    monkeypatch.chdir(world["shop"])
    assert case.main(["board"]) == 0
    out = capsys.readouterr().out
    assert "SHOP-001" in out and "BIL-001" not in out
    monkeypatch.setenv("CASE_PROJECT", "gone")
    assert case.main(["board"]) == 2
