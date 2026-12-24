"""`case.py retro`: counts and proposals from the records of one project."""

from __future__ import annotations

import json
from datetime import date

import case
from case_core import load_vaults, scan
from conftest import write
from retro import retro

TODAY = date(2026, 3, 31)


def project(slug="billing"):
    return next(p for p in scan(load_vaults())[0] if p.slug == slug)


def blocked(where, *entries):
    write(where / ".case" / "blocks.jsonl", "".join(json.dumps({"date": d, "rule": r}) + "\n" for d, r in entries))


def sabotaged(where, task, report, code=1):
    write(where / ".case" / "sabotage" / f"{task}.json",
          json.dumps({"schema": 1, "task": task, "repos": {"api": {"fingerprint": "x", "exit": code, "report": report}}}))


def test_without_records_there_is_nothing_to_propose(world):
    text = retro(project(), today=TODAY)
    assert "blocked since 2026-03-01: 0" in text and "No proposals" in text


def test_a_proposal_needs_two_cases_and_says_which(world):
    blocked(world["billing"], ("2026-03-10", "secrets"), ("2026-03-12", "secrets"), ("2026-03-12", "force push"))
    text = retro(project(), today=TODAY)
    assert "1  force push" in text and "2  secrets (last: 2026-03-12)" in text
    ideas = text.partition("Proposals")[2]
    assert "secrets: say in" in ideas and "2 blocked calls, on 2026-03-10, 2026-03-12" in ideas and "force push" not in ideas


def test_old_blocks_and_broken_lines_do_not_count(world):
    blocked(world["billing"], ("2026-01-10", "secrets"), ("2026-03-12", "secrets"))
    with (world["billing"] / ".case" / "blocks.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"date": "2026-03-13", "ru\n[]\n{"date": 3, "rule": "secrets"}\n')
    assert "No proposals" in retro(project(), today=TODAY)
    assert "2 blocked calls" in retro(project(), days=90, today=TODAY)


def test_it_never_proposes_to_relax_a_control(world):
    from case_guard import RULE_STARTS, RULES
    names = {n for _, n in (*RULE_STARTS, *RULES)} | {"project rule: No deploys", "other"}
    blocked(world["billing"], *((d, n) for n in names for d in ("2026-03-10", "2026-03-11")))
    ideas = retro(project(), today=TODAY).partition("Proposals")[2]
    assert "project rule: No deploys: agents keep" in ideas
    for word in ("remove", "relax", "disable", "allow", "turn off", "[gates]"):
        assert word not in ideas


def test_a_file_whose_tests_miss_faults_in_two_tasks(world):
    gap = "3 fault(s) tried\nThe tests still pass with these faults:\n  src/a.py:{}: `<` to `<=`, in: if x < 1:"
    sabotaged(world["billing"], "BIL-001", gap.format(4) + "\n  src/b.py:2: x, in: y")
    sabotaged(world["billing"], "BIL-002", gap.format(9))
    sabotaged(world["billing"], "BIL-003", "2 fault(s) tried\nThe types of these files could not be checked:\n  src/b.py", 0)
    text = retro(project(), today=TODAY)
    assert "`sabotage`: 3; their tests missed something in 2: BIL-001, BIL-002" in text
    assert "api: src/a.py: open a task" in text and "missed faults in BIL-001, BIL-002" in text and "src/b.py" not in text


def test_it_reads_one_project_and_changes_nothing(world, capsys):
    blocked(world["shop"], ("2026-03-10", "force push"), ("2026-03-11", "force push"))
    write(world["billing"] / ".case" / "reviews" / "BIL-001.json", json.dumps({"repos": {"api": {"verdict": "changes requested"}}}))
    before = {p: p.read_bytes() for p in world["root"].rglob("*") if p.is_file()}
    assert case.main(["retro", "--project", "billing", "--days", "3650"]) == 0
    out = capsys.readouterr().out
    assert "force push" not in out and "asks for changes: BIL-001" in out
    assert before == {p: p.read_bytes() for p in world["root"].rglob("*") if p.is_file()}
