"""Installing CASE without cloning it by hand (case_install.py) and keeping it up to date."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import case
import plugin_setup
import workspace
import case_core
from conftest import ENGINE, write
from test_gates import git

sys.path.insert(0, str(ENGINE))
import case_install  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "me"
    folder.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(folder))
    return folder


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / "source"
    write(repo / "scripts" / "case.py", "import sys\nopen(sys.argv[1], 'w').write(' '.join(sys.argv[2:]))\nsys.exit(7)\n")
    git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.email", "dev@example.com"), ("user.name", "Dev")):
        git(repo, "config", key, value)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "first")
    return repo


def test_it_clones_once_and_hands_the_command_over(home, source, tmp_path, monkeypatch):
    monkeypatch.setattr(case_install.install, "__defaults__", (str(source),))
    monkeypatch.setattr(sys, "argv", ["casectl", str(tmp_path / "seen"), "init", "a b"])
    assert case_install.main() == 7 and (tmp_path / "seen").read_text() == "init a b"
    assert [p.name for p in (home / ".case").iterdir()] == ["engine"]
    shutil.move(source, tmp_path / "gone")  # the second time it needs no download
    assert case_install.main() == 7


def test_a_failed_download_leaves_nothing_and_a_folder_of_yours_is_kept(home, tmp_path):
    with pytest.raises(SystemExit, match="nothing was installed"):
        case_install.install(str(tmp_path / "nowhere"))
    assert not list((home / ".case").iterdir())
    mine = write(home / ".case" / "engine" / "notes.txt", "mine")
    with pytest.raises(SystemExit, match="is not CASE"):
        case_install.install(str(tmp_path / "nowhere"))
    assert mine.read_text() == "mine"


def test_the_configuration_of_an_installed_engine_is_outside_it(tmp_path, monkeypatch):
    monkeypatch.delenv("CASE_CONFIG", raising=False)
    engine = tmp_path / ".case" / "engine"
    monkeypatch.setattr(case_core, "ENGINE", engine)
    assert case_core.config_path() == tmp_path / ".case" / "config.toml"
    write(engine / "config.toml", "")
    assert case_core.config_path() == engine / "config.toml"
    monkeypatch.setattr(case_core, "ENGINE", tmp_path / "CASE")
    assert case_core.config_path() == tmp_path / "CASE" / "config.toml"


def test_update_brings_the_engine_forward(home, source, monkeypatch):
    case_install.install(str(source))
    engine = case_install.engine()
    monkeypatch.setattr(plugin_setup, "ENGINE", engine)
    monkeypatch.setattr(plugin_setup, "config_path", lambda: engine / "none.toml")
    write(source / "scripts" / "case.py", "import sys\nopen(sys.argv[0] + '.ran', 'w').write(sys.argv[1])\n")
    git(source, "commit", "-qam", "second")
    assert plugin_setup.update() == 0 and (engine / "scripts" / "case.py.ran").read_text() == "setup"
    git(engine, "remote", "set-url", "origin", str(source / "nowhere"))
    with pytest.raises(case.CaseError, match="not updated"):
        plugin_setup.update()


def test_hooks_start_on_a_machine_that_only_has_python3(world, monkeypatch):
    find = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None if name == "python" else find(name, *a, **k))
    project = case.find_project("shop")
    commands = [h["command"] for entries in workspace.settings_for(project)["hooks"].values() for e in entries for h in e["hooks"]]
    assert commands and all(c.startswith('"') and os.path.isfile(c.split('"')[1]) for c in commands)


def test_a_marketplace_added_from_github_is_replaced_by_the_engine(world):
    class R:
        returncode, stdout, stderr = 0, "ok", ""

    known = {"case-local": {"source": {"source": "github", "repo": "someone/case"}}}
    write(world["home"] / ".claude" / "plugins" / "known_marketplaces.json", json.dumps(known))
    calls = []
    plugin_setup.setup(lambda args: calls.append(args) or R())
    assert [c[:3] for c in calls[:2]] == [["plugin", "marketplace", "remove"], ["plugin", "marketplace", "add"]]


def git_bash() -> str | None:
    """The bash Claude Code uses. On Windows, the one of Git: plain `bash` may be the one of WSL, even with no Linux installed."""
    if os.name != "nt":
        return shutil.which("bash")
    root = subprocess.run(["git", "--exec-path"], capture_output=True, text=True).stdout.strip()  # <Git>/mingw64/libexec/git-core
    return next((str(p / "bin" / "bash.exe") for p in Path(root).parents if (p / "bin" / "bash.exe").is_file()), None)


@pytest.mark.skipif(not git_bash(), reason="Claude Code runs it with bash")
def test_the_plugin_alone_says_that_nothing_is_protected():
    hooks = json.loads((ENGINE / "plugin" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    command = hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    env = {k: v for k, v in os.environ.items() if k != "CASE_HOME"}
    alone = subprocess.run([git_bash(), "-c", command], capture_output=True, text=True, env=env)
    assert alone.returncode == 0 and "NOT active" in alone.stdout
    assert subprocess.run([git_bash(), "-c", command], capture_output=True, text=True, env={**env, "CASE_HOME": "x"}).stdout == ""
