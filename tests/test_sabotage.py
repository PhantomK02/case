from __future__ import annotations

import subprocess
import sys

import pytest
from case_core import CaseError, Repo
from conftest import write
from sabotage import Fault, command_for_copy, faults, is_test, pick, sabotage
from test_gates import git, make_repo

APP = "def fee(n):\n    if n > 10:\n        return 0\n    return 5\n"
RUN = f'"{sys.executable}" test_check.py'


def repo_with(tmp_path, app, check, command=RUN):
    path = make_repo(tmp_path / "shop", {"app.py": "def fee(n):\n    return 5\n", "test_check.py": "import app\n"})
    write(path / "app.py", app)
    write(path / "test_check.py", check)
    return Repo("shop", path, command)


def test_weak_tests_are_exposed_and_the_repo_is_not_touched(tmp_path):
    repo = repo_with(tmp_path, APP, "from app import fee\nassert fee(1) == 5\nassert fee(50) == 0\n")
    before = git(repo.path, "status", "--porcelain"), (repo.path / "app.py").read_bytes()
    code, text = sabotage(repo)
    assert code == 1, text
    assert "app.py:2: `>` → `>=`, in: if n > 10:" in text  # nobody tests the limit itself
    assert "app.py:3" not in text
    assert (git(repo.path, "status", "--porcelain"), (repo.path / "app.py").read_bytes()) == before


def test_good_tests_notice_every_fault(tmp_path):
    repo = repo_with(tmp_path, APP, "from app import fee\nassert [fee(n) for n in (1, 10, 11, 12)] == [5, 5, 0, 0]\n")
    code, text = sabotage(repo)
    assert code == 0 and " 0 not" in text, text


def test_code_the_tests_never_load_is_said_apart(tmp_path):
    code, text = sabotage(repo_with(tmp_path, APP, "print('ok')\n"))
    assert code == 1 and "never load these files" in text and "0 fault(s) tried" in text


def test_failing_tests_prove_nothing(tmp_path):
    code, text = sabotage(repo_with(tmp_path, APP, "raise SystemExit(1)\n"))
    assert code == 2 and "do not pass in a clean copy" in text


def test_endless_loop_counts_as_noticed_and_time_is_limited(tmp_path):
    loop = "def fee(n):\n    while n < 3:\n        n += 1\n    return n\n"
    repo = repo_with(tmp_path, loop, "from app import fee\nassert fee(0) == 3\nassert fee(3) == 3\nassert fee(9) == 9\n")
    code, text = sabotage(repo, seconds=25)
    assert code in (0, 1) and "tried" in text


def test_nothing_to_do_and_no_tests(tmp_path):
    repo = repo_with(tmp_path, "def fee(n):\n    return 5\n", "import app\nassert True\n")
    assert sabotage(repo)[0] == 2
    with pytest.raises(CaseError, match="no test_command"):
        sabotage(Repo("shop", repo.path, ""))


def test_faults_stay_in_the_changed_lines_and_compile():
    source = "ñ = 'é' if 1 < 2 else 'ü'\n\n\ndef f(a, b):\n    return a and not b == 1\n".encode()
    assert {f.line for f in faults(source, "x.py", {5})} == {5}
    every = faults(source, "x.py", None)
    assert {"`<` → `<=`", "`and` → `or`", "`==` → `!=`", "returns `None`"} <= {f.what for f in every}
    bom = faults(b"\xef\xbb\xbfA = 1 < 2\n", "x.py", None)
    assert [source for source in bom if source.what.startswith("`<`")][0].start == 9
    assert faults(b"def broken(:\n", "x.py", None) == []


def test_pick_spreads_and_repeats():
    many = [Fault("a.py", i, i, i + 1, b"x", "") for i in range(50)]
    few = [Fault("b.py", 1, 1, 2, b"x", "")]
    chosen = pick([many, few], 6)
    assert len(chosen) == 6 and few[0] in chosen and chosen == pick([many, few], 6)
    assert max(f.line for f in chosen if f.path == "a.py") > 30


def test_helpers(tmp_path):
    assert is_test("tests/x.py") and is_test("src/test_a.py") and not is_test("src/contest.py")
    write(tmp_path / ".venv" / "bin" / "python", "")
    assert command_for_copy(".venv/bin/python -m pytest", tmp_path) == f'"{tmp_path / ".venv/bin/python"}" -m pytest'
    assert command_for_copy("python -m pytest", tmp_path) == "python -m pytest"
