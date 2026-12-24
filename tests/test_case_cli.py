from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import pytest
from conftest import ENGINE, write

import case
import case_core
import checks
import plugin_setup
import status
import workspace
from case_core import CaseError, find_project, load_vaults, scan

SCHEMA = json.loads((ENGINE / "schemas" / "status.schema.json").read_text(encoding="utf-8"))


def run(capsys, *argv):
    code = case.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


# --- configuration and projects ----------------------------------------------------------------------

def test_loads_both_vaults_with_relative_and_absolute_paths(world):
    vaults = load_vaults()
    assert [v.id for v in vaults] == ["personal", "work"]
    assert vaults[1].path == world["work"].resolve()


def test_missing_config_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_CONFIG", str(tmp_path / "nope.toml"))
    with pytest.raises(CaseError, match="config.example.toml"):
        load_vaults()


def test_repo_path_relative_to_project_folder(world):
    p = find_project("billing")
    assert p.repos[0].path == world["billing_repo"].resolve()
    assert p.vault.id == "work"


def test_unknown_project_lists_the_known_ones(world):
    with pytest.raises(CaseError, match="Known projects: shop, billing|Known projects: billing, shop"):
        find_project("nope")


def test_invalid_project_toml_is_reported_not_fatal(world):
    write(world["personal"] / "projects" / "broken" / "project.toml", 'name = "B"\nprefix = "lower"\nstate = "weird"\n')
    projects, errors = scan(load_vaults())
    assert {p.slug for p in projects} == {"shop", "billing"}
    assert any("broken" in m and "prefix" in m and "state" in m for _, m in errors)


def test_duplicate_slug_and_prefix_across_vaults(world):
    write(world["work"] / "projects" / "shop" / "project.toml", 'name = "Shop 2"\nprefix = "SHOP2"\n')
    write(world["work"] / "projects" / "other" / "project.toml", 'name = "Other"\nprefix = "BIL"\n')
    projects, errors = scan(load_vaults())
    assert [p.slug for p in projects].count("shop") == 1
    assert any("also exists" in m for _, m in errors)
    assert any("reuses prefix BIL" in m for _, m in errors)


# --- status ------------------------------------------------------------------------------------------

def test_status_matches_schema_and_has_no_local_paths(world, capsys):
    code, out, _ = run(capsys, "status", "--json")
    assert code == 0
    data = json.loads(out)
    jsonschema.validate(data, SCHEMA)
    root = str(world["root"])
    assert root not in out and root.replace("\\", "/") not in out and root.replace("\\", "\\\\") not in out
    assert str(ENGINE).replace("\\", "\\\\") not in out


def test_status_content(world, capsys):
    data = json.loads(run(capsys, "status", "--json", "--project", "billing")[1])
    [p] = data["projects"]
    assert p["vault"] == "work" and p["git_provider"] == "bitbucket"
    assert p["current_task"] == "BIL-002"  # in_progress, most recently updated
    t1 = next(t for t in p["tasks"] if t["id"] == "BIL-001")
    assert t1["pr"] == {"number": 42, "url": "https://bitbucket.org/acme/billing/pull-requests/42", "state": "open"}
    assert next(t for t in p["tasks"] if t["id"] == "BIL-002")["pr"] is None
    assert p["repos"] == [{"name": "billing", "provider": "bitbucket", "branch": "develop",
                           "url": "https://bitbucket.org/acme/billing"}]
    assert p["rules"] == [{"text": "No push except for PRO deploys", "level": "block"}]
    assert p["journal"] == [{"date": "2026-12-12", "summary": "retries in the importer"}]
    assert p["research"] == [{"title": "Queue options", "date": "2026-12-10"}]
    assert any("BIL-004" in e["message"] or "bad" in e["message"] for e in data["errors"])


def test_ssh_remote_becomes_https(world, capsys):
    data = json.loads(run(capsys, "status", "--json", "--project", "shop")[1])
    assert data["projects"][0]["repos"][0]["url"] == "https://github.com/someone/shop"
    assert data["projects"][0]["repos"][0]["branch"] == "feature/cart"


@pytest.mark.parametrize("url,expected", [
    ("https://jane@bitbucket.org/acme/billing.git", "https://bitbucket.org/acme/billing"),
    ("git@bitbucket.org:acme/billing.git", "https://bitbucket.org/acme/billing"),
    ("ssh://git@bitbucket.corp.example:7999/bil/billing.git", "https://bitbucket.corp.example/projects/BIL/repos/billing"),
    ("https://bitbucket.corp.example/scm/BIL/billing.git", "https://bitbucket.corp.example/scm/BIL/billing"),
])
def test_public_url(url, expected):
    assert status.public_url(url) == expected


def test_status_unknown_project_exit_2(world, capsys):
    code, out, _ = run(capsys, "status", "--json", "--project", "nope")
    assert code == 2
    assert json.loads(out) == {"schema_version": 1, "error": "unknown project: nope"}


def test_status_reports_unreadable_vault(world, capsys):
    import shutil
    shutil.rmtree(world["personal"])
    data = json.loads(run(capsys, "status", "--json")[1])
    jsonschema.validate(data, SCHEMA)
    assert any(e["vault"] == "personal" for e in data["errors"])
    assert [p["slug"] for p in data["projects"]] == ["billing"]


def test_status_is_fast(world):
    t0 = time.perf_counter()
    res = subprocess.run([sys.executable, str(ENGINE / "scripts" / "case.py"), "status", "--json"],
                         capture_output=True, text=True)
    elapsed = time.perf_counter() - t0
    assert res.returncode == 0, res.stderr
    limit = 3.0 if os.environ.get("CI") else 0.5  # shared CI machines are slow and uneven
    assert elapsed < limit, f"status took {elapsed:.2f}s"


# --- workspace, sync, project new, check -------------------------------------------------------------

def test_workspace_prints_folder(world, capsys):
    code, out, _ = run(capsys, "workspace", "--project", "billing")
    assert code == 0 and out.strip() == str(world["billing"].resolve())
    assert run(capsys, "workspace", "--project", "nope")[0] == 2


def test_sync_writes_settings_and_claude_md(world, capsys):
    assert run(capsys, "sync", "--project", "billing")[0] == 0
    settings = json.loads((world["billing"] / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings["env"]["CASE_PROJECT"] == "billing"
    assert settings["permissions"]["additionalDirectories"][0] == str(world["billing_repo"].resolve())
    # the engine is readable without a prompt (unattended sessions); the hook still blocks writing it
    assert str(case_core.ENGINE) in settings["permissions"]["additionalDirectories"]
    assert "case_guard.py" in settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    md = (world["billing"] / "CLAUDE.md").read_text(encoding="utf-8")
    assert "Generated by CASE" in md and "No push except for PRO deploys" in md
    assert "STATUS: DONE" in md and "never change them" in md


def test_workspaces_carry_the_shared_rules(world, capsys, monkeypatch):
    """An @import outside the project is not loaded in sessions that cannot approve it: the rules go inside."""
    run(capsys, "sync")
    for folder in (world["billing"], world["hub"]):
        md = (folder / "CLAUDE.md").read_text(encoding="utf-8")
        assert "**Nothing crosses projects.**" in md and "## Security" in md
        assert "<!-- solo-claude" not in md and not [line for line in md.splitlines() if line.startswith("@")]
    assert "out of date" not in run(capsys, "check")[1]
    # new rules in the engine ask for a sync
    monkeypatch.setattr(workspace, "shared_rules", lambda: "## Rules\n\n- A new rule.")
    assert "billing: workspace out of date" in run(capsys, "check")[1]


def test_sync_keeps_hand_written_claude_md(world, capsys):
    write(world["shop"] / "CLAUDE.md", "# mine\n")
    _, _, err = run(capsys, "sync", "--project", "shop")
    assert (world["shop"] / "CLAUDE.md").read_text(encoding="utf-8") == "# mine\n"
    assert "left untouched" in err


def test_project_new(world, capsys):
    code, out, _ = run(capsys, "project", "new", "blog", "--vault", "personal", "--name", 'My "Blog"', "--prefix", "BLOG")
    assert code == 0, out
    p = find_project("blog")
    assert p.name == 'My "Blog"' and p.vault.id == "personal"
    assert (p.dir / ".claude" / "settings.json").exists()
    assert {d.name for d in p.dir.iterdir()} >= {"tasks", "research", "journal", "project.md", "project.toml"}


def test_project_new_starts_with_the_gates_of_its_vault(world, capsys):
    config = Path(os.environ["CASE_CONFIG"])
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace('id = "personal"\n', 'id = "personal"\ngates = ["seal"]\n', 1), encoding="utf-8")
    before = {p.slug: p.gates for p in scan(load_vaults())[0]}
    code, out, _ = run(capsys, "project", "new", "blog", "--vault", "personal", "--name", "Blog", "--prefix", "BLOG")
    assert code == 0, out
    after = {p.slug: p.gates for p in scan(load_vaults())[0]}
    assert after.pop("blog") == {"seal"} and after == before
    config.write_text(text.replace('id = "personal"\n', 'id = "personal"\ngates = ["nope"]\n', 1), encoding="utf-8")
    with pytest.raises(CaseError, match="gates of vault 'personal'"):
        load_vaults()


@pytest.mark.parametrize("args,msg", [
    (["shop", "--vault", "personal", "--name", "x", "--prefix", "NEW"], "already exists"),
    (["new1", "--vault", "personal", "--name", "x", "--prefix", "BIL"], "already used"),
    (["new1", "--vault", "nope", "--name", "x", "--prefix", "NEW"], "unknown vault"),
    (["Bad_Slug", "--vault", "personal", "--name", "x", "--prefix", "NEW"], "not a valid slug"),
])
def test_project_new_rejects(world, capsys, args, msg):
    code, _, err = run(capsys, "project", "new", *args)
    assert code == 2 and msg in err


def test_check(world, capsys):
    code, out, _ = run(capsys, "check")
    assert code == 1
    assert "workspace out of date" in out and "BIL-004" in out or "bad" in out
    run(capsys, "sync")
    (world["billing"] / "tasks" / "BIL-004-bad.md").unlink()
    fake_install(world["home"])
    code, out, _ = run(capsys, "check")
    assert code == 0, out


# --- plugin and trust --------------------------------------------------------------------------------

def fake_install(home, skills_src=None):
    import shutil
    install = home / ".claude" / "plugins" / "cache" / "case-local" / "case" / "0.1.0"
    shutil.copytree(skills_src or (ENGINE / "plugin" / "skills"), install / "skills")
    shutil.copytree(ENGINE / "plugin" / "agents", install / "agents")
    write(home / ".claude" / "plugins" / "installed_plugins.json", json.dumps(
        {"version": 2, "plugins": {"case@case-local": [{"scope": "user", "installPath": str(install)}]}}))
    return install


def test_settings_enable_the_plugin(world, capsys):
    run(capsys, "sync", "--project", "shop")
    settings = json.loads((world["shop"] / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings["enabledPlugins"] == {"case@case-local": True}


def test_check_reports_missing_and_stale_plugin(world, capsys):
    run(capsys, "sync")
    (world["billing"] / "tasks" / "BIL-004-bad.md").unlink()
    assert "plugin is not installed" in run(capsys, "check")[1]
    install = fake_install(world["home"])
    assert run(capsys, "check")[0] == 0
    (install / "skills" / "pm" / "SKILL.md").write_text("old", encoding="utf-8")
    assert "older than plugin/" in run(capsys, "check")[1]


def test_setup_adds_marketplace_then_updates(world):
    calls = []

    class R:
        returncode, stdout, stderr = 0, "ok", ""

    plugin_setup.setup(lambda args: calls.append(args) or R())
    assert calls[0][:3] == ["plugin", "marketplace", "add"] and calls[1][:2] == ["plugin", "install"]
    assert calls[-1] == ["plugin", "disable", "case@case-local", "--scope", "user"]
    write(world["home"] / ".claude" / "plugins" / "known_marketplaces.json", '{"case-local": {}}')
    fake_install(world["home"])
    calls.clear()
    plugin_setup.setup(lambda args: calls.append(args) or R())
    assert calls[0] == ["plugin", "marketplace", "update", "case-local"] and calls[1][:2] == ["plugin", "update"]


def test_trust_needs_yes_and_keeps_a_backup(world, capsys):
    config = world["home"] / ".claude.json"
    config.write_text(json.dumps({"numStartups": 3, "projects": {"x": {"a": 1}}}), encoding="utf-8")
    assert run(capsys, "trust", "--project", "shop")[0] == 1
    assert json.loads(config.read_text(encoding="utf-8"))["projects"] == {"x": {"a": 1}}
    assert run(capsys, "trust", "--project", "shop", "--yes")[0] == 0
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["numStartups"] == 3 and data["projects"]["x"] == {"a": 1}
    assert data["projects"][world["shop"].resolve().as_posix()]["hasTrustDialogAccepted"] is True
    assert (world["home"] / ".claude.json.case-backup").exists()


# --- next-id and task validation ---------------------------------------------------------------------

def test_next_id_by_flag_env_and_folder(world, capsys, monkeypatch):
    assert run(capsys, "next-id", "--project", "billing")[1].strip() == "BIL-005"
    assert run(capsys, "next-id", "--project", "shop")[1].strip() == "SHOP-001"
    monkeypatch.setenv("CASE_PROJECT", "shop")
    assert run(capsys, "next-id")[1].strip() == "SHOP-001"
    monkeypatch.delenv("CASE_PROJECT")
    monkeypatch.chdir(world["billing"] / "tasks")
    assert run(capsys, "next-id")[1].strip() == "BIL-005"


def test_next_id_without_project_fails(world, capsys, monkeypatch):
    monkeypatch.delenv("CASE_PROJECT", raising=False)
    monkeypatch.chdir(world["root"])
    code, _, err = run(capsys, "next-id")
    assert code == 2 and "no project given" in err


def test_task_problems(world):
    from conftest import task
    billing = world["billing"]
    task(billing, "BIL-010", "superseded", "2026-12-01")
    task(billing, "BIL-011", "done", "yesterday")
    write(billing / "tasks" / "BIL-012-x.md", "---\nid: BIL-099\nstatus: done\ncreated: 2026-12-01\nupdated: 2026-12-01\n---\n")
    task(billing, "BIL-013", "done", "2026-12-01", repo="nope")
    problems = "\n".join(checks.task_problems(find_project("billing")))
    assert "BIL-010-x.md: superseded tasks need superseded_by" in problems
    assert "BIL-011-x.md: updated is not a YYYY-MM-DD date" in problems
    assert "BIL-012-x.md: file name does not start with its id BIL-099" in problems
    assert "status 'pending'" in problems
    assert "repo 'nope' is not in project.toml" in problems


def test_check_one_project(world, capsys):
    out = run(capsys, "check", "--project", "shop")[1]
    assert "billing" not in out and "shop: workspace out of date" in out


def test_project_new_uses_template(world, capsys):
    run(capsys, "project", "new", "blog", "--vault", "personal", "--name", "Blog", "--prefix", "BLOG")
    md = (find_project("blog").dir / "project.md").read_text(encoding="utf-8")
    assert md.startswith("---\ndate: 20") and "# Blog\n" in md and "YYYY-MM-DD" not in md.split("## Decisions")[0]


# --- verify ------------------------------------------------------------------------------------------

def add_test_command(world, command):
    toml = world["billing"] / "project.toml"
    lines = toml.read_text(encoding="utf-8").splitlines()
    text = "\n".join(line for line in lines if not line.startswith("test_command"))
    text = text.replace('path = "../../../repos/billing"',
                                                    f'path = "../../../repos/billing"\ntest_command = {json.dumps(command)}')
    toml.write_text(text, encoding="utf-8")


def test_verify_without_test_command_skips(world, capsys):
    code, out, _ = run(capsys, "verify", "--project", "billing")
    assert code == 0 and "SKIP billing (develop): no test_command" in out


def test_verify_pass_and_fail(world, capsys):
    add_test_command(world, f'"{sys.executable}" -c "print(1)"')
    code, out, _ = run(capsys, "verify", "--project", "billing")
    assert code == 0 and out.startswith("PASS billing (develop)")
    add_test_command(world, f'"{sys.executable}" -c "import sys; print(\'boom\'); sys.exit(3)"')
    code, out, _ = run(capsys, "verify", "--project", "billing")
    assert code == 1 and "FAIL billing" in out and "boom" in out


def test_verify_task_and_unknowns(world, capsys):
    assert run(capsys, "verify", "--project", "nope")[0] == 2
    assert run(capsys, "verify", "--project", "billing", "--task", "BIL-404")[0] == 2
    from conftest import task
    task(world["billing"], "BIL-020", "review", "2026-12-13", repo="ghost")
    code, out, _ = run(capsys, "verify", "--project", "billing", "--task", "BIL-020")
    assert code == 1 and "repo 'ghost' is not in project.toml" in out


def test_verify_output_is_short(world, capsys):
    add_test_command(world, f'"{sys.executable}" -c "import sys; print(\'x\' * 5000); sys.exit(1)"')
    out = run(capsys, "verify", "--project", "billing")[1]
    assert len(out) <= 1500


def test_setup_registers_the_marketplace_again_after_the_engine_moves(world):
    calls = []

    class R:
        returncode, stdout, stderr = 0, "ok", ""

    old = json.dumps({"case-local": {"source": {"source": "directory", "path": str(world["home"] / "OldEngine")}}})
    write(world["home"] / ".claude" / "plugins" / "known_marketplaces.json", old)
    fake_install(world["home"])
    plugin_setup.setup(lambda args: calls.append(args) or R())
    assert calls[0] == ["plugin", "marketplace", "remove", "case-local"]
    assert calls[1][:3] == ["plugin", "marketplace", "add"] and calls[2][:2] == ["plugin", "install"]


# --- what every session carries -----------------------------------------------------------------------

def test_the_text_of_every_session_stays_short():
    import re
    rules = (ENGINE / "CLAUDE.md").read_text(encoding="utf-8")
    assert len(rules) < 7800, "every session of every project loads it: move what is seldom needed elsewhere"
    for skill in (ENGINE / "plugin" / "skills").glob("*/SKILL.md"):
        text = skill.read_text(encoding="utf-8")
        described = re.search(r"(?m)^description: (.*)$", text).group(1)
        assert len(described) <= workspace.SKILL_DESCRIPTION, f"{skill.parent.name}: Claude Code would cut its description"
        assert len(text) < 11000, skill.parent.name


def test_settings_that_save_tokens(world):
    project = find_project("billing")
    settings = workspace.settings_for(project)
    assert settings["skillListingMaxDescChars"] == 200 and settings["env"]["BASH_MAX_OUTPUT_LENGTH"] == "16000"
    assert "disableClaudeAiConnectors" not in settings
    toml = world["billing"] / "project.toml"
    before = toml.read_text(encoding="utf-8")
    toml.write_text("claude_ai_connectors = false\n" + before, encoding="utf-8")
    assert workspace.settings_for(find_project("billing"))["disableClaudeAiConnectors"] is True
    toml.write_text('claude_ai_connectors = "no"\n' + before, encoding="utf-8")
    with pytest.raises(CaseError, match="must be true or false"):
        find_project("billing")
