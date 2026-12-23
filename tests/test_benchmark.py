"""The review pilot, without calling any model."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from conftest import ENGINE

sys.path.insert(0, str(ENGINE / "benchmarks" / "review"))
import run as bench  # noqa: E402

SPEAK = "import json,sys; sys.stdin.read(); print(json.dumps({'result': sys.argv[1], 'total_cost_usd': 0.5, 'usage': {}}))"


def test_every_planted_fault_is_real_and_the_clean_cases_are_clean():
    assert bench.check() == []


def test_the_project_of_a_case_works(tmp_path):
    case = bench.CASES[1]
    repo, project, env = bench.build(case, tmp_path)
    tool = [sys.executable, str(ENGINE / "scripts" / "case.py")]
    res = subprocess.run([*tool, "seal", "--task", "BEN-001"], cwd=project, env=env, capture_output=True, text=True)
    assert "2 changed file(s)" in res.stdout and "seal: none" in res.stdout, res.stderr
    assert subprocess.run([*tool, "verify", "--task", "BEN-001"], cwd=project, env=env, capture_output=True).returncode == 0
    seen = "".join(p.read_text(encoding="utf-8") for f in (repo, project) for p in f.glob("**/*")
                   if p.is_file() and not {".git", "__pycache__"} & set(p.parts))
    assert not any(word in seen.lower() for word in ("planted", "fault", "pilot"))


def test_a_review_is_kept_and_scored(tmp_path, monkeypatch, capsys):
    case = bench.CASES[1]
    answer = "Text\n```json\n" + json.dumps([
        {"file": "checkout.py", "line": bench.line_of(case, case.faults[0]), "severity": "blocker", "problem": "last day"},
        {"file": "checkout.py", "line": 1, "severity": "should fix", "problem": "something else"}]) + "\n```"
    monkeypatch.setattr(bench, "command", lambda arm, c, repo, *_: ([sys.executable, "-c", SPEAK, answer], repo, "x"))
    monkeypatch.setattr(sys, "argv", ["run.py", "run", str(tmp_path / "out"), "--yes-spend", "--only", "coupon", "--arms", "plain"])
    assert bench.main() == 0
    out = capsys.readouterr().out
    assert "1/2" in out and "0.50" in out and "missed: the shipping counts" in out and "something else" in out


@pytest.mark.parametrize("arm", bench.ARMS)
@pytest.mark.parametrize("case", bench.CASES, ids=lambda c: c.name)
def test_the_request_of_each_arm(tmp_path, arm, case):
    args, cwd, text = bench.command(arm, case, tmp_path / "repo", tmp_path / "project", "m", 1.5)
    asked = " ".join(args) + text
    assert bench.LIST in asked and (case.spec in text) == (arm == "plain") and "BEN-001" in asked or arm == "plain"
    assert cwd.name == ("repo" if arm == "plain" else "project")


def test_nothing_is_spent_without_the_flag(monkeypatch, capsys):
    monkeypatch.setattr(bench, "review", lambda *a: pytest.fail("it called a model"))
    monkeypatch.setattr(sys, "argv", ["run.py", "run"])
    assert bench.main() == 1 and "Nothing run" in capsys.readouterr().out


@pytest.mark.parametrize("answer,number", [("no list", None), ("```json\n[]\n```", 0), ("```json\n[{\"file\": \"a\"}]\n```\nDone", 1), ("```json\n[oops]\n```", None)])
def test_reading_the_list(answer, number):
    given = bench.findings(answer)
    assert (given if given is None else len(given)) == number
