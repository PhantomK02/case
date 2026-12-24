"""Tests agents do not see: who runs them, what an agent learns and what the hook keeps from it."""

from __future__ import annotations

import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

import case
import checks
import gates
from case_core import CaseError, find_project, validate_project_data
from conftest import write
from test_case_guard import allowed, blocked
from test_gates import ready_repo, seal, shop  # noqa: F401


RUN = f'"{Path(sys.executable).as_posix()}" -m pytest -q {{holdout}}'


@pytest.fixture
def hidden(shop, world):  # noqa: F811
    toml = world["billing"] / "project.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(text.replace("test_command =", f"holdout_command = '{RUN}'\ntest_command ="), encoding="utf-8")
    test = write(world["work"] / "holdout" / "billing" / "billing" / "test_secret_case.py",
                 "import app\n\ndef test_limit():\n    assert app.A == 2, 'SECRET detail'\n")
    return {**shop, "project": find_project("billing"), "test": test}


def test_an_agent_only_learns_pass_or_fail(hidden, monkeypatch, capfd):
    code, text = checks.verify(hidden["project"], "BIL-020")
    assert code == 0 and "PASS the hidden tests of 'billing' pass" in text
    write(hidden["test"], hidden["test"].read_text().replace("== 2", "== 3"))
    code, text = checks.verify(hidden["project"], "BIL-020")
    seen = text + "".join(capfd.readouterr())
    assert code == 1 and "FAIL the hidden tests of 'billing' fail" in seen
    assert not [word for word in ("SECRET", "test_secret_case", "test_limit") if word in seen]
    assert not [f for f in hidden["repo"].rglob("*") if "secret" in f.name or f.name == ".pytest_cache"]
    monkeypatch.setenv("CASE_PROJECT", "billing")
    assert case.main(["holdout"]) == 1 and "SECRET detail" in capfd.readouterr().out  # the user does see it


def test_it_leaves_no_trace_where_an_agent_can_look(hidden, world, tmp_path, monkeypatch):
    temp = tmp_path / "systemp"
    temp.mkdir()
    for name in ("TMP", "TEMP", "TMPDIR"):
        monkeypatch.setenv(name, str(temp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    vault = replace(hidden["project"].vault, path=tmp_path / "O'Connor vault")  # a quote and a space in the path
    (vault.path / "holdout").parent.mkdir()
    (world["work"] / "holdout").rename(vault.path / "holdout")
    hidden["project"].vault, hidden["test"] = vault, vault.path / "holdout" / "billing" / "billing" / "test_secret_case.py"
    write(hidden["repo"] / "pytest.ini", "[pytest]\naddopts = --ff\n")  # needs the cache that would name the tests
    write(hidden["test"], "def test_refund_twice(tmp_path):\n    (tmp_path / 'data').write_text('x')\n")
    assert gates.run_holdout(hidden["project"], hidden["project"].repos[0])[0]
    left = [*temp.rglob("*"), *hidden["repo"].rglob("*"), *(vault.path / "holdout").rglob("*")]
    assert not [f for f in left if "refund" in f.name or ".pytest_cache" in f.name or "pytest-of" in f.name]


def test_the_user_is_told_what_is_wrong(hidden, monkeypatch, capfd):
    monkeypatch.setenv("CASE_PROJECT", "billing")
    hidden["test"].unlink()
    assert case.main(["holdout"]) == 1 and "no hidden tests" in capfd.readouterr().out
    hidden["repo"].rename(hidden["repo"].with_name("moved"))
    assert case.main(["holdout"]) == 1 and "repo folder not found" in capfd.readouterr().out


def test_no_seal_without_the_hidden_tests(hidden):
    assert [c["exit"] for c in seal(hidden)["checks"]] == [0, 0]
    good = hidden["test"].read_text()
    write(hidden["test"], good.replace("== 2", "== 3"))
    with pytest.raises(CaseError, match="not sealed: the hidden tests of 'billing' fail"):
        seal(hidden)
    hidden["test"].unlink()
    for cache in hidden["test"].parent.iterdir():
        raise AssertionError(f"left behind: {cache}")
    with pytest.raises(CaseError, match="no hidden tests"):
        seal(hidden)


def test_the_hook_keeps_them_from_every_project(hidden, world):
    folder, file = hidden["test"].parent.as_posix(), hidden["test"].as_posix()
    for project in ("billing", "shop"):
        blocked(world, "Read", {"file_path": file}, project=project)
        blocked(world, "Grep", {"pattern": "x", "path": folder}, project=project)
        blocked(world, "Write", {"file_path": file, "content": ""}, project=project)
        for command in (f"cat {file}", f"python -m pytest {folder}", f"echo x > {file}", f"ls {world['work'].as_posix()}"):
            blocked(world, "Bash", {"command": command}, project=project)
    blocked(world, "Bash", {"command": "cat ../../holdout/billing/billing/test_secret_case.py"})
    allowed(world, "Grep", {"pattern": "x"})
    allowed(world, "Bash", {"command": "python -m pytest -q"}, cwd=hidden["repo"])


def test_the_hook_also_covers_a_folder_not_made_yet_and_glob(world):
    for pattern in ("../../holdout/**/*.py", "../shop/**", "tasks/*/../../../../holdout/*", "**/../../../holdout/*", "{tasks,../../holdout}/*",
                    "${a/b/c,}/../../../holdout/*"):
        blocked(world, "Glob", {"pattern": pattern})
    blocked(world, "Glob", {"pattern": "../../holdout/**", "path": str(world["billing"] / "tasks" / "..")})
    allowed(world, "Glob", {"pattern": "tasks/../*.md"})
    allowed(world, "Glob", {"pattern": "../*.md", "path": str(world["billing"] / "tasks")})
    blocked(world, "Bash", {"command": "cat ../../holdout/billing/billing/test_a.py"})
    blocked(world, "Bash", {"command": f"ls {world['work'].as_posix()}/holdout"})


@pytest.mark.skipif(sys.platform not in ("win32", "darwin"), reason="folders whose names ignore case")
def test_another_spelling_of_the_folder_is_the_same_folder(hidden, world):
    blocked(world, "Bash", {"command": "cat ../../HOLDOUT/billing/billing/test_secret_case.py"})
    allowed(world, "Bash", {"command": f"find {world['work'].as_posix()}/Projects/BILLING/notes -name '*.tmp' -delete"})
    blocked(world, "Read", {"file_path": str(world["personal"] / "Projects" / "SHOP" / "project.toml")})


def test_the_command_says_where_the_folder_goes():
    def problems(command):
        data = {"name": "A", "prefix": "A", "repos": [{"name": "a", "path": "a", "holdout_command": command}]}
        return validate_project_data(data, "a")
    assert not problems("pytest {holdout}") and not problems("")
    assert "{holdout}" in problems("pytest")[0] and problems(3)
    assert "without quotes" in problems('pytest "{holdout}"')[0] and problems("pytest '{holdout}/unit'")
