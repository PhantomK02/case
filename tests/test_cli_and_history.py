"""Short commands, `init`, evaluations before a seal and the local history. No model is called."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import case
import checks
import plugin_setup
import case_core
import evals
import gates
import history
import init_repo
import pytest
from case_core import CaseError, find_project
from conftest import ENGINE, write
from test_gates import TASK, git, ready_repo, shop  # noqa: F401  (fixtures)
from test_hardening import ask, sh


@pytest.fixture
def answers(monkeypatch):
    """Types these answers, in order, in a terminal."""
    def give(*lines):
        left = list(lines)
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr("builtins.input", lambda question="": left.pop(0))
        return left
    return give


# --- short commands ------------------------------------------------------------------------------------

def test_the_task_id_is_enough(shop, monkeypatch, capsys):
    monkeypatch.chdir(shop["repo"])
    monkeypatch.delenv("CASE_PROJECT", raising=False)
    assert case.main(["seal", "bil-020"]) == 1 and "BIL-020 in 'billing'" in capsys.readouterr().out
    assert case.main(["seal", "--task", "BIL-020", "--project", "billing"]) == 1
    assert case.main(["seal", "SHOP-001", "--project", "billing"]) == 2
    monkeypatch.setenv("CASE_PROJECT", "billing")
    assert case.main(["seal", "SHOP-001"]) == 2 and "not a task of 'billing'" in capsys.readouterr().err
    for wrong in (["seal"], ["seal", "BIL-020", "--task", "BIL-021"]):
        with pytest.raises(SystemExit):
            case.main(wrong)


def test_launchers(tmp_path):
    folder = tmp_path / "with space"
    assert "casectl" in plugin_setup.write_launchers(folder)[0]
    name = "casectl.cmd" if os.name == "nt" else "casectl"
    res = subprocess.run([str(folder / name), "seal", "--help"], capture_output=True, text=True)
    assert res.returncode == 0 and "SHOP-012" in res.stdout, res.stderr
    write(folder / "casectl", "#!/bin/sh\necho mine\n")
    assert "not installed" in plugin_setup.write_launchers(folder)[0] and "mine" in (folder / "casectl").read_text()


@pytest.mark.parametrize("command", [
    "casectl accept BIL-020", "casectl.cmd accept BIL-020", "~/.local/bin/casectl accept BIL-020", "casectl init", "casectl update", "casectl holdout", "casectl evaluate BIL-020",
    "casectl trust --project billing --yes", "python scripts/case.py trust --project billing --yes", "casectl history --on work",
    "casectl history tasks --restore", "casectl history --project billing --restore tasks", "echo y | casectl accept BIL-020",
    "bash -c 'casectl evaluate BIL-020'", "python -c \"import os; os.system('casectl init')\"",
])
def test_what_only_the_user_runs(shop, command):
    assert not ask(shop, *sh(command))[0]


@pytest.mark.parametrize("command", [
    "casectl seal BIL-020", "casectl ready BIL-020", "casectl history", "casectl history tasks", "casectl history --save",
    "grep -rn 'casectl accept' .", "git commit -m 'docs: explain casectl evaluate'",
])
def test_what_agents_may_run(shop, command):
    toml = shop["dir"] / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8").split("[gates]")[0], encoding="utf-8")
    ok, why = ask(shop, *sh(command))
    assert ok, why


# --- base branch ---------------------------------------------------------------------------------------

def test_the_base_of_a_repo(shop):
    repo = shop["repo"]
    git(repo, "stash", "-u")
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "develop")
    write(repo / "others.py", "Z = 1\n")
    git(repo, "add", "others.py")
    git(repo, "commit", "-qm", "work of others")
    git(repo, "checkout", "-q", "feature/retry")
    git(repo, "merge", "-q", "develop")
    toml = shop["dir"] / "project.toml"
    state = gates.current_state(shop["project"], "BIL-020", shop["project"].repos[0])[1]
    assert "others.py" in state  # against main, the work of others looks like part of the change
    toml.write_text(toml.read_text(encoding="utf-8").replace("test_command", 'base = "develop"\ntest_command', 1), encoding="utf-8")
    project = find_project("billing")
    assert "others.py" not in gates.current_state(project, "BIL-020", project.repos[0])[1]


# --- evaluations ---------------------------------------------------------------------------------------

@pytest.fixture
def pilot(shop):
    """The made-up repo of examples/, as the repo of the project, with a change under way."""
    repo = shop["repo"]
    git(repo, "stash", "-u")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-D", "feature/retry")
    shutil.copytree(ENGINE / "examples" / "support-triage", repo, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    write(repo / ".gitignore", "__pycache__/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "pilot")
    git(repo, "checkout", "-q", "-b", "feature/retry")
    toml = shop["dir"] / "project.toml"
    text = toml.read_text(encoding="utf-8")
    python = f'"{Path(sys.executable).as_posix()}"' if os.name != "nt" else sys.executable
    table = (f"[repos.eval]\ncommand = '{python} evals/run.py'\npaths = [\"prompts/**\", \"triage.py\", \"evals/**\"]\n"
             "min_score = 0.85\nmax_usd = 0.5\n\n")
    toml.write_text(text.replace("[gates]", table + "[gates]"), encoding="utf-8")
    shop["project"] = find_project("billing")
    return shop


def fingerprint(shop):
    return gates.fingerprint(*gates.current_state(shop["project"], "BIL-020", shop["project"].repos[0]))


def seal(shop):
    return gates.approve(shop["project"], "BIL-020", fingerprint(shop), "Reviewer (model)")


def test_a_worse_prompt_is_not_sealed(pilot, answers, capsys):
    prompt = pilot["repo"] / "prompts" / "triage.md"
    good = prompt.read_text(encoding="utf-8")
    write(pilot["repo"] / "notes.txt", "x\n")
    seal(pilot)  # nothing in `paths` changed: no evaluation is asked for
    prompt.write_text(good.replace("billing:", "money:"), encoding="utf-8")
    with pytest.raises(CaseError, match="no evaluation of this version"):
        seal(pilot)
    answers("y")
    assert case.main(["evaluate", "BIL-020"]) == 1
    assert "below the minimum" in capsys.readouterr().out
    with pytest.raises(CaseError, match="below the minimum"):
        seal(pilot)
    prompt.write_text(good + "\nBe brief.\n", encoding="utf-8")
    with pytest.raises(CaseError, match="no evaluation of this version"):
        seal(pilot)
    answers("y")
    assert case.main(["evaluate", "BIL-020"]) == 0
    out = capsys.readouterr().out
    assert "as the last run" in out and "Previous run" in out and "chance alone" in out
    assert seal(pilot)["eval"]["cases"] == 20
    assert "over 20 cases" in gates.seal_report(pilot["project"], "BIL-020")[1]
    write(pilot["repo"] / "notes.txt", "y\n")
    seal(pilot)  # a change elsewhere does not ask to pay again
    write(pilot["repo"] / "evals" / "cases.jsonl", '{"message": "refund", "team": "billing"}\n')
    with pytest.raises(CaseError, match="no evaluation of this version"):
        seal(pilot)


def test_an_evaluation_asks_before_spending(pilot, answers, monkeypatch, capsys):
    repo = pilot["project"].repos[0]
    monkeypatch.setattr(evals, "run_quietly", lambda *a, **k: pytest.fail("it ran"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    with pytest.raises(CaseError, match="your own terminal"):
        evals.evaluate(pilot["project"], repo)
    answers("")
    assert evals.evaluate(pilot["project"], repo) == 1
    assert "Cost not known" in capsys.readouterr().out
    write(evals._file(pilot["project"], repo), json.dumps({"schema": 1, "runs": [{"key": "old", "score": 1, "cases": 1, "cost_usd": 2}]}))
    with pytest.raises(CaseError, match="more than the max_usd"):
        evals.evaluate(pilot["project"], repo)


@pytest.mark.parametrize("result", ["", "[]", "{}", '{"score": NaN, "cases": 3, "cost_usd": 0}', '{"score": 1, "cases": 0, "cost_usd": 0}',
                                    '{"score": 1, "cases": true, "cost_usd": 0}', '{"score": true, "cases": 3, "cost_usd": 0}',
                                    '{"score": 1, "cases": 3}', '{"score": 1, "cases": 3, "cost_usd": -1}'])
def test_a_bad_result_is_not_kept(tmp_path, result):
    with pytest.raises(CaseError):
        evals.read_result(write(tmp_path / "r.json", result))
    with pytest.raises(CaseError, match="wrote no result"):
        evals.read_result(tmp_path / "none.json")


@pytest.mark.parametrize("pattern,yes,no", [
    ("prompts/**", ["prompts/a.md", "prompts/x/b.md"], ["prompts.md", "x/prompts/a.md"]),
    ("prompts/", ["prompts/x/b.md"], ["prompts.md"]), ("**/*.prompt", ["a.prompt", "x/y/a.prompt"], ["a.prompt.md"]), ("rag/*.py", ["rag/a.py"], ["rag/x/a.py"]),
])
def test_patterns(pattern, yes, no):
    assert all(evals._pattern(pattern).match(p) for p in yes) and not any(evals._pattern(pattern).match(p) for p in no)


def test_agents_do_not_start_the_evaluation(pilot):
    command = pilot["project"].repos[0].eval.command
    ok, why = ask(pilot, *sh(command.replace("\\", "/")))
    assert not ok and "only the user starts it" in why
    toml = pilot["dir"] / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace(command, 'python "evals/run.py"'), encoding="utf-8")
    assert ask(pilot, *sh("python evals/run.py.bak"))[0]
    for form in ("python evals/run.py", "cd . && python 'evals/run.py' | tail -3", "bash -c 'python evals/run.py'"):
        assert not ask(pilot, *sh(form))[0], form
    assert ask(pilot, *sh("cat evals/run.py"))[0]
    toml.write_text(toml.read_text(encoding="utf-8").replace('python "evals/run.py"', 'python e.py "two words"'), encoding="utf-8")
    assert not ask(pilot, *sh('python e.py "two words"'))[0] and ask(pilot, *sh('python e.py "other words"'))[0]


def test_an_evaluation_in_a_folder_of_a_bigger_repo(pilot, answers):
    repo = pilot["repo"]
    shutil.copytree(repo, repo / "service", ignore=shutil.ignore_patterns(".git", "service"))
    toml = pilot["dir"] / "project.toml"
    text = toml.read_text(encoding="utf-8").replace('repos/billing"', 'repos/billing/service"').replace("prompts/**", "prompts/")
    toml.write_text(text, encoding="utf-8")
    pilot["project"] = find_project("billing")
    with pytest.raises(CaseError, match="no evaluation of this version"):
        seal(pilot)
    answers("y")
    assert evals.evaluate(pilot["project"], pilot["project"].repos[0]) == 0
    seal(pilot)
    write(repo / "prompts" / "triage.md", "another service\n")  # not the prompts of this one
    seal(pilot)


def test_a_wrong_eval_table_is_explained(pilot):
    toml = pilot["dir"] / "project.toml"
    text = toml.read_text(encoding="utf-8")
    for old, new, word in (("min_score = 0.85", 'min_score = "high"', "min_score"), ("max_usd = 0.5", "", "max_usd"),
                           ('paths = ["prompts/**", "triage.py", "evals/**"]', "paths = []", "paths"), ("max_usd", "limit = 1\nmax_usd", "limit")):
        assert old in text
        toml.write_text(text.replace(old, new), encoding="utf-8")
        with pytest.raises(CaseError, match=word):
            find_project("billing")


# --- history -------------------------------------------------------------------------------------------

@pytest.fixture
def kept(world, monkeypatch):
    monkeypatch.delenv("CASE_PROJECT", raising=False)
    config = Path(os.environ["CASE_CONFIG"])
    before = config.read_text(encoding="utf-8")
    assert case.main(["history", "--on", "work"]) == 0
    text = config.read_text(encoding="utf-8")
    assert text.count("history = ") == 1 and "".join(x for x in text.splitlines(True) if "history = " not in x) == before
    return {**world, "project": find_project("billing"), "store": find_project("billing").vault.history}


def test_history_brings_back_what_was_deleted(kept, capsys):
    project, tasks = kept["project"], kept["billing"] / "tasks"
    names = sorted(p.name for p in tasks.iterdir())
    task = tasks / names[0]
    first = task.read_bytes()
    task.write_bytes(first + b"more\r\n")
    assert history.save(project) and not history.save(project)
    assert case.main(["history", "tasks/" + names[0], "--restore", "--project", "billing"]) == 0
    assert task.read_bytes() == first
    shutil.rmtree(tasks)
    assert history.save(project)
    assert case.main(["history", "tasks", "--restore", "--project", "billing"]) == 0
    assert sorted(p.name for p in tasks.iterdir()) == names and task.read_bytes() == first
    capsys.readouterr()
    assert case.main(["history", "--project", "billing"]) == 0
    assert "restored tasks" in capsys.readouterr().out
    for bad in (["../payroll"], ["."], ["tasks", "--at", "HEAD:x"], ["tasks", "--at", "--output=x"]):
        assert case.main(["history", "--project", "billing", "--restore", bad[0], *([f"--at={bad[2]}"] if len(bad) > 1 else [])]) == 2


def test_history_leaves_out_secrets_big_files_and_repos(kept):
    folder = kept["billing"]
    write(folder / ".env", "K=1\n")
    write(folder / "artifacts" / "video.mp4", "x" * 1_000_001)
    write(folder / "artifacts" / "ñ 'raro'.md", "x\n")
    write(folder / "artifacts" / "code" / ".git" / "HEAD", "x\n")
    write(folder / "artifacts" / "code" / "a.py", "x\n")
    write(kept["root"] / "elsewhere" / "private.md", "x\n")
    link = folder / "notes-elsewhere"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(kept["root"] / "elsewhere")], check=True, capture_output=True)
    else:
        link.symlink_to(kept["root"] / "elsewhere")
    history.save(kept["project"])
    names = history._git(kept["project"], "ls-files", "-z").split("\0")
    assert "artifacts/ñ 'raro'.md" in names and "project.toml" in names
    assert not {".env", "artifacts/video.mp4", "artifacts/code/a.py", "notes-elsewhere/private.md"} & set(names)
    assert not (folder / ".git").exists()


def test_history_is_out_of_reach_of_agents(kept, monkeypatch):
    shop = {"dir": kept["billing"], "repo": kept["billing"]}
    where = kept["store"].as_posix()
    for command in (f"git --git-dir={where}/billing.git log", f"rm -rf {where}", f"ls {where}", f"git -C {where}/billing.git push"):
        assert not ask(shop, *sh(command))[0], command
    assert not ask(shop, "Read", {"file_path": f"{where}/billing.git/HEAD"})[0]


def test_the_end_of_a_turn_saves_and_errors_are_seen(kept, monkeypatch):
    write(kept["billing"] / "notes" / "n.md", "x\n")
    env = {**os.environ, "CASE_PROJECT": "billing"}
    def stop():
        subprocess.run([sys.executable, str(ENGINE / "hooks" / "live_status.py")], input='{"hook_event_name": "Stop"}', text=True, env=env)
    stop()
    assert "notes/n.md" in history._git(kept["project"], "ls-files")
    assert not any("history" in p for p in checks.check(case_core.load_vaults()))
    write(kept["store"] / "billing.git" / "index.lock", "")
    write(kept["billing"] / "notes" / "n.md", "y\n")
    stop()
    assert any("history: " in p and "billing" in p for p in checks.check(case_core.load_vaults()))
    os.utime(kept["store"] / "billing.git" / "index.lock", (1, 1))  # left by a run that was cut off long ago
    stop()
    assert not any("history" in p for p in checks.check(case_core.load_vaults()))


def test_saves_wait_for_each_other(kept):
    script = [sys.executable, str(ENGINE / "scripts" / "case.py"), "history", "--save", "--project", "billing"]
    write(kept["billing"] / "notes" / "n.md", "x\n")
    runs = [subprocess.Popen(script, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(4)]
    answers = sorted(r.communicate()[0].strip() for r in runs)
    assert answers == ["nothing new to save"] * 3 + ["saved"]


def test_the_history_cannot_be_inside_the_vault(world):
    assert case.main(["history", "--on", "work", "--folder", str(world["work"] / "h")]) == 2
    assert "history = " not in Path(os.environ["CASE_CONFIG"]).read_text(encoding="utf-8")
    assert case.main(["history", "--project", "billing"]) == 2  # it says how to turn it on


# --- init ----------------------------------------------------------------------------------------------

@pytest.fixture
def new_repo(tmp_path, monkeypatch):
    home = tmp_path / "user"  # `init` installs casectl there: never in the real one
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    repo = tmp_path / "code" / "My Web.Shop"
    write(repo / "package.json", '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}')
    write(repo / "tests" / "test_a.py", "def test_a():\n    pass\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "dev@example.com")
    git(repo, "config", "user.name", "Dev")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "first")
    git(repo, "branch", "develop")
    git(repo, "remote", "add", "origin", "git@github.com:someone/web.git")
    return repo


def test_init_without_any_configuration(new_repo, answers, monkeypatch, tmp_path, capsys):
    config = tmp_path / "fresh" / "config.toml"
    config.parent.mkdir()
    home = Path.home()
    monkeypatch.setenv("CASE_CONFIG", str(config))
    monkeypatch.chdir(new_repo / "tests")
    vault = tmp_path / "fresh" / "vault ñ"
    answers(str(vault), "", "", "", "", "", "n")
    assert init_repo.init(Path.cwd()) == 1 and not config.exists() and not vault.exists()
    left = answers(str(vault), "", "", "", "develop", "", "y", "n", "n", "n")
    assert init_repo.init(Path.cwd()) == 0 and not left
    project = find_project("my-web-shop")
    repo = project.repos[0]
    assert (repo.path, repo.base, repo.test_command) == (new_repo.resolve(), "develop", "python -m pytest -q")
    assert (project.prefix, project.git_provider, project.commit_email) == ("MWS", "github", "dev@example.com")
    assert (project.dir / ".claude" / "settings.json").exists() and not (home / ".claude.json").exists()
    assert not [p for p in checks.check(case_core.load_vaults()) if "plugin" not in p]


def test_init_refuses_a_repo_already_taken(shop, new_repo, answers, tmp_path):
    answers()
    with pytest.raises(CaseError, match="already belongs to project 'billing'"):
        init_repo.init(shop["repo"])
    git(shop["repo"], "worktree", "add", "-q", str(tmp_path / "other"), "main")
    with pytest.raises(CaseError, match="already belongs"):
        init_repo.init(tmp_path / "other")
    with pytest.raises(CaseError, match="inside a git repo"):
        init_repo.init(tmp_path)


def test_init_in_a_repo_without_commits_and_with_a_wrong_prefix(new_repo, answers, monkeypatch, tmp_path):
    shutil.rmtree(new_repo / ".git", onerror=lambda f, p, _: (os.chmod(p, 0o700), f(p)))
    git(new_repo, "init", "-q", "-b", "main")
    config = tmp_path / "fresh" / "config.toml"
    config.parent.mkdir()
    monkeypatch.setenv("CASE_CONFIG", str(config))
    vault = str(tmp_path / "fresh" / "vault")
    answers(vault, "", "1BAD")
    with pytest.raises(CaseError, match="not valid"):
        init_repo.init(new_repo)
    assert not config.exists()
    answers(vault, 'A "quoted" name', "AQ", "", "", "dev@example.com", "y", "n", "n", "n")
    assert init_repo.init(new_repo) == 0
    assert find_project("a-quoted-name").name == 'A "quoted" name'


def test_init_only_guesses_tests_that_exist(tmp_path):
    assert init_repo.test_commands(tmp_path) == []
    write(tmp_path / "package.json", '{"scripts": {"test": "vitest"}}')
    write(tmp_path / "pnpm-lock.yaml", "")
    write(tmp_path / "Makefile", "build:\n\ntest:\n\tx\n")
    assert init_repo.test_commands(tmp_path) == ["pnpm test", "make test"]
