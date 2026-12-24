"""`case.py worktree`: a task's own folder, what looks at it and when it may go. Real (temporary) git repos."""

from __future__ import annotations

import sys

import case
import checks
import reviewers
import gates
import pytest
import worktrees
from case_core import CaseError, find_project
from conftest import write
from test_gates import git, ready_repo, shop  # noqa: F401  (fixtures)
from test_guard_corpus import guard  # noqa: F401  (fixture)


@pytest.fixture
def busy(shop):  # noqa: F811
    """The repo's folder is on main with its own unfinished work; BIL-020 is on another branch."""
    git(shop["repo"], "add", "-A")
    git(shop["repo"], "commit", "-q", "-m", "all")
    git(shop["repo"], "checkout", "-q", "main")
    write(shop["repo"] / "mine.py", "M = 1\n")
    write(shop["dir"] / "tasks" / "BIL-022-fees.md", "---\nid: BIL-022\nstatus: in_progress\nrepo: billing\nbranch: \"\"\n---\n\nbranch: only text\n")
    return shop


def make(shop, task="BIL-020", **kw):  # noqa: F811
    from pathlib import Path
    return Path(worktrees.create(shop["project"], task, **kw)[0])


def publish(shop, tmp_path):  # noqa: F811
    git(shop["repo"], "init", "-q", "--bare", str(tmp_path / "remote.git"))
    git(shop["repo"], "remote", "add", "origin", str(tmp_path / "remote.git"))
    git(shop["repo"], "push", "-q", "origin", "main", "feature/retry")


def test_it_leaves_the_repo_folder_as_it_was(busy, capsys):
    before = git(busy["repo"], "status", "--porcelain"), git(busy["repo"], "branch", "--show-current")
    assert case.main(["worktree", "BIL-020", "--project", "billing"]) == 0
    folder = busy["repo"] / ".claude" / "worktrees" / "BIL-020"
    assert capsys.readouterr().out.splitlines()[0] == str(folder)
    assert (folder / "app.py").read_text(encoding="utf-8") == "A = 2\n" and not (folder / "mine.py").exists()
    assert (git(busy["repo"], "status", "--porcelain"), git(busy["repo"], "branch", "--show-current")) == before
    assert make(busy) == folder  # asking again changes nothing
    case.main(["worktree", "--project", "billing"])
    assert "BIL-020  feature/retry" in capsys.readouterr().out


def test_a_new_branch_starts_from_the_base_and_is_written_in_the_task(busy):
    folder = make(busy, "BIL-022", branch="feature/fees")
    assert git(folder, "branch", "--show-current") == "feature/fees"
    assert git(folder, "rev-parse", "HEAD") == git(busy["repo"], "rev-parse", "main")
    text = (busy["dir"] / "tasks" / "BIL-022-fees.md").read_text(encoding="utf-8")
    assert "\nbranch: feature/fees\n---" in text and "\nbranch: only text\n" in text


def test_a_branch_that_is_only_in_the_remote_is_followed(busy, tmp_path):
    publish(busy, tmp_path)
    git(busy["repo"], "branch", "-D", "feature/retry")
    assert git(make(busy), "rev-parse", "--abbrev-ref", "@{u}") == "origin/feature/retry"


@pytest.mark.parametrize("task,options,error", [
    ("BIL-022", {}, "names no branch"),
    ("BIL-022", {"branch": "feature/BIL-022-fees"}, "has a task id"),
    ("BIL-022", {"branch": "a..b"}, "not a valid branch"),
    ("BIL-022", {"branch": "--force"}, "not a valid branch"),
    ("BIL-022", {"branch": "main"}, "one folder only"),
    ("BIL-020", {"branch": "feature/other"}, "is 'feature/retry'"),
])
def test_what_it_refuses(busy, task, options, error):
    with pytest.raises(CaseError, match=error):
        make(busy, task, **options)
    assert not (busy["repo"] / ".claude").exists()


def test_tests_seal_and_review_look_at_the_tasks_folder(busy):
    write(busy["repo"] / "check.py", "raise SystemExit(1)\n")  # the main folder is broken, the task is not
    folder = make(busy)
    write(folder / "new.py", "B = 5\n")
    project = busy["project"]
    assert checks.verify(project, "BIL-020")[0] == 0 and checks.verify(project)[0] == 1
    start, files = gates.current_state(project, "BIL-020", gates.task_repo(project, "BIL-020")[0])
    gates.approve(project, "BIL-020", gates.fingerprint(start, files), "Reviewer (model)")
    assert gates.seal_report(project, "BIL-020")[0] == 0
    context = reviewers.review_context(project, "BIL-020")
    assert "B = 5" in context and "mine.py" not in context


def test_the_hook_lets_agents_edit_there_and_still_asks_for_the_seal(busy, guard):  # noqa: F811
    folder = make(busy)
    assert guard("Write", {"file_path": str(folder / "new.py"), "content": "B = 5\n"}) is None
    assert guard("Bash", "python -m pytest -q", cwd=folder) is None
    write(folder / "new.py", "B = 5\n")
    assert "no review seal covers this content: new.py" in guard("Bash", "git add new.py && git commit -m x", cwd=folder)


def test_a_program_of_the_main_folder_runs_the_tests(busy):
    toml = busy["dir"] / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace(f"'\"{sys.executable}\" check.py'", "'.venv/python check.py'"), encoding="utf-8")
    program = write(busy["repo"] / ".venv" / "python", "")
    make(busy)
    repo = gates.task_repo(find_project("billing"), "BIL-020")[0]
    assert repo.test_command == f'"{program}" check.py'


@pytest.mark.parametrize("change,reason", [
    (lambda f: write(f / "new.py", "B = 9\n"), "1 change\\(s\\) without a commit"),
    (lambda f: write(f / "extra.py", "x\n"), "1 change\\(s\\) without a commit"),
    (lambda f: git(f, "commit", "-q", "--allow-empty", "-m", "local"), "1 commit\\(s\\) not pushed"),
    (lambda f: write(f / "run.log", "x\n"), "only here: run.log"),
    (lambda f: write(f / "__pycache__" / ".env", "x\n"), "only here: __pycache__/.env"),
])
def test_it_stays_if_something_would_be_lost(busy, tmp_path, change, reason):
    publish(busy, tmp_path)
    folder = make(busy)
    change(folder)
    with pytest.raises(CaseError, match=reason):
        worktrees.remove(busy["project"], "BIL-020")
    assert folder.is_dir()


def test_without_a_remote_its_commits_are_not_pushed(busy):
    folder = make(busy)
    with pytest.raises(CaseError, match="2 commit\\(s\\) not pushed"):
        worktrees.remove(busy["project"], "BIL-020")
    git(busy["repo"], "merge", "-q", "feature/retry")  # now they are in main
    worktrees.remove(busy["project"], "BIL-020")
    assert not folder.exists()


def test_accept_removes_it_only_when_nothing_is_lost(busy, tmp_path, capsys):
    publish(busy, tmp_path)
    task = busy["dir"] / "tasks" / "BIL-020-retry.md"
    task.write_text(task.read_text(encoding="utf-8") + "\n- [x] it retries\n", encoding="utf-8")
    text, folder = task.read_text(encoding="utf-8"), make(busy)
    write(folder / "__pycache__" / "x.pyc", "made again")
    extra = write(folder / "extra.py", "x\n")
    assert case.main(["accept", "BIL-020", "--project", "billing", "--yes"]) == 0
    assert "stays: it has 1 change(s)" in capsys.readouterr().out and folder.is_dir()
    task.write_text(text, encoding="utf-8")
    extra.unlink()
    assert case.main(["accept", "BIL-020", "--project", "billing", "--yes"]) == 0
    assert "its branch stays" in capsys.readouterr().out and not folder.exists()
    assert git(busy["repo"], "branch", "--list", "feature/retry")
