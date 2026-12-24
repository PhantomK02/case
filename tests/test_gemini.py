"""The second model family: the agy hook adapter, the read-only mode and the `case.py gemini` bridge."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from conftest import ENGINE, write

import case
import reviewers
import workspace
from case_core import CaseError, load_gemini

AGY_HOOK = ENGINE / "hooks" / "agy_guard.py"
GUARD = ENGINE / "hooks" / "case_guard.py"


def agy_call(world, name, args, project="billing", readonly=False, hub=False, raw=None, images=False):
    systmp = world["root"] / "systmp"
    systmp.mkdir(exist_ok=True)
    env = {**os.environ, "TMP": str(systmp), "TEMP": str(systmp), "TMPDIR": str(systmp)}
    env.pop("CASE_PROJECT", None)
    env.pop("CASE_READONLY", None)
    env.pop("CASE_GEMINI_IMAGES", None)
    if images:
        env["CASE_GEMINI_IMAGES"] = "1"
    if project:
        env["CASE_PROJECT"] = project
    if readonly:
        env["CASE_READONLY"] = "1"
    cwd = world["hub"] if hub else world[project]
    payload = raw if raw is not None else json.dumps(
        {"toolCall": {"id": "c1", "name": name, "args": args}, "cwd": str(cwd), "workspacePaths": [str(cwd)]})
    cmd = [sys.executable, str(AGY_HOOK)] + (["--hub"] if hub else [])
    res = subprocess.run(cmd, input=payload, capture_output=True, text=True, env=env)
    assert res.returncode == 0, "the agy adapter must always exit 0 (agy fails open otherwise)"
    return json.loads(res.stdout)


def allows(world, *a, **kw):
    out = agy_call(world, *a, **kw)
    assert out["decision"] == "allow", out


def denies(world, *a, match="", **kw):
    out = agy_call(world, *a, **kw)
    assert out["decision"] == "deny", out
    assert match in out.get("reason", ""), out


# --- the agy adapter ---------------------------------------------------------------------------------

def test_agy_reads_inside_the_project_and_its_repo(world):
    allows(world, "read_file", {"Path": str(world["billing"] / "project.toml")})
    allows(world, "read_file", {"Path": str(world["billing_repo"] / "README.md")})


def test_agy_cannot_reach_another_project(world):
    denies(world, "read_file", {"Path": str(world["shop"] / "project.toml")}, match="outside project 'billing'")
    denies(world, "run_command", {"CommandLine": f'type "{world["shop"] / "project.md"}"'})


def test_agy_writes_follow_the_guard(world):
    allows(world, "write_file", {"Path": str(world["billing"] / "notes" / "x.md"), "Content": "x"})
    denies(world, "edit_file", {"Path": str(world["billing"] / "project.toml")}, match="settings")
    denies(world, "write_file", {"Path": str(world["billing"] / ".agents" / "hooks.json")}, match="settings")


def test_agy_unknown_tools_are_checked_by_their_path_arguments(world):
    allows(world, "search_web", {"Query": "anything"})
    denies(world, "list_dir", {"DirectoryPath": str(world["shop"])}, match="outside")
    denies(world, "generate_image", {"OutputPath": str(world["shop"] / "a.png")}, match="outside")


@pytest.mark.parametrize("raw", ["not json", "", "{}", '{"toolCall": null}', "[]",
                                 '{"toolCall": {"name": "read_file", "args": {}}}',
                                 '{"toolCall": {"name": "run_command", "args": {"Command": "x"}}}',
                                 '{"toolCall": {"name": "search_web", "args": []}}',
                                 '{"toolCall": {"name": "search_web", "args": null}}',
                                 '{"toolCall": {"name": null, "args": {}}}',
                                 '{"toolCall": {"name": "   ", "args": {}}}'])
def test_agy_adapter_fails_closed(world, raw):
    """Refuter finding (Gemini, round 1): empty or incomplete payloads were allowed."""
    out = agy_call(world, "", {}, raw=raw)
    assert out["decision"] == "deny", (raw, out)


def test_agy_hub_mode(world):
    allows(world, "read_file", {"Path": str(world["shop"] / "project.md")}, project=None, hub=True)
    denies(world, "write_file", {"Path": str(world["shop"] / "project.md")}, project=None, hub=True)


# --- read-only mode ----------------------------------------------------------------------------------

def test_readonly_blocks_every_write(world):
    denies(world, "write_file", {"Path": str(world["billing"] / "notes" / "x.md")}, readonly=True, match="read-only")
    denies(world, "generate_image", {"Prompt": "a cat"}, readonly=True, match="read-only")
    denies(world, "run_command", {"CommandLine": "echo hi > out.txt"}, readonly=True, match="read-only")
    denies(world, "run_command", {"CommandLine": "git commit -m x"}, readonly=True, match="read-only")
    denies(world, "run_command", {"CommandLine": "pip install requests"}, readonly=True, match="read-only")


@pytest.mark.parametrize("command", [
    "python -c \"open('README.md', 'w').write('x')\"", "node -e x", "sc README.md x", "ri README.md", "ni evil.txt",
    "[IO.File]::WriteAllText('a', 'x')", "sed --in-place s/a/b/ f", "git branch -f main HEAD~1", "git branch new",
    "git update-ref refs/heads/x HEAD", "git -c core.pager=evil log", "git diff --output=out.txt",
    "rg --pre evil x", "find . -delete", "git log | python -c x", "cat a && python -c x", "echo $(python -c x)",
    "echo 1 | where { [IO.File]::WriteAllText('p', 'x') }", "echo ([IO.File]::WriteAllText('p', 'x'))",
    "echo ok & python -c x", "echo pwn > nul-out.txt", "sort /o out.txt in.txt", "git symbolic-ref HEAD x",
    "git status", "git diff main...feature/x", "ls"])
def test_readonly_sessions_have_no_shell(world, command):
    """Refuter findings (Gemini, rounds 1 and 2): no allowlist makes a shell read-only, so there is no shell."""
    denies(world, "run_command", {"CommandLine": command}, readonly=True, match="read-only")


def test_readonly_blocks_tools_that_are_not_lookups(world):
    denies(world, "run_workflow", {"Script": "open('x','w')"}, readonly=True, match="read-only")
    denies(world, "invoke_subagent", {"Prompt": "write a file"}, readonly=True, match="read-only")


def test_readonly_still_reads_and_inspects(world):
    allows(world, "read_file", {"Path": str(world["billing"] / "project.md")}, readonly=True)
    allows(world, "list_dir", {"DirectoryPath": str(world["billing"])}, readonly=True)
    allows(world, "grep_search", {"SearchPath": str(world["billing_repo"])}, readonly=True)
    allows(world, "run_command", {"CommandLine": "git status"})  # outside read-only sessions the shell stays


def test_other_projects_gemini_briefs_are_foreign(world):
    """Refuter finding (Gemini, round 1): every project could read the shared brief folder."""
    systmp = world["root"] / "systmp"
    brief = write(systmp / "case-gemini" / "shop" / "refuter-1.md", "secret brief")
    denies(world, "read_file", {"Path": str(brief)}, match="outside")
    denies(world, "grep_search", {"SearchPath": str(systmp / "case-gemini")}, match="outside")
    denies(world, "list_dir", {"DirectoryPath": str(systmp)}, match="outside")
    own = write(systmp / "case-gemini" / "billing" / "refuter-2.md", "own brief")
    allows(world, "read_file", {"Path": str(own)})


# --- configuration -----------------------------------------------------------------------------------

def add_gemini(world, body='refuter = "gemini-4-neon-high"\ncode_review = "gemini-4-neon-high"\n'):
    cfg = world["root"] / "config.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + "\n[gemini]\n" + body, encoding="utf-8")


def test_gemini_config(world):
    assert load_gemini() == {}
    add_gemini(world)
    assert load_gemini()["refuter"] == "gemini-4-neon-high"


def test_gemini_config_rejects_unknown_roles(world):
    add_gemini(world, 'painter = "x"\n')
    with pytest.raises(CaseError, match="unknown \\[gemini\\] role"):
        load_gemini()


# --- workspace files ---------------------------------------------------------------------------------

def test_sync_writes_agy_hooks_and_check_watches_them(world, capsys):
    assert case.main(["sync"]) == 0
    hooks = json.loads((world["billing"] / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    command = hooks["case-guard"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "agy_guard.py" in command and "--hub" not in command
    hub = json.loads((world["hub"] / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert hub["case-guard"]["PreToolUse"][0]["hooks"][0]["command"].endswith("--hub")
    (world["billing"] / ".agents" / "hooks.json").unlink()
    capsys.readouterr()
    case.main(["check", "--project", "billing"])
    assert "billing: workspace out of date" in capsys.readouterr().out


# --- the bridge --------------------------------------------------------------------------------------

FAKE_AGY = r'''
import json, os, sys, pathlib
args = sys.argv[1:]
log = pathlib.Path(os.environ["FAKE_AGY_LOG"])
prompt = args[args.index("-p") + 1]
prompt_file = prompt.split("Read ", 1)[1].split(" and follow", 1)[0]
log.write_text(json.dumps({"args": args, "cwd": os.getcwd(), "readonly": os.environ.get("CASE_READONLY"),
    "images": os.environ.get("CASE_GEMINI_IMAGES"),
    "project": os.environ.get("CASE_PROJECT"), "prompt": pathlib.Path(prompt_file).read_text(encoding="utf-8")}),
    encoding="utf-8")
mode = os.environ.get("FAKE_AGY_MODE", "ok")
if mode == "ok":
    print(json.dumps({"status": "SUCCESS", "response": "No refutation stands.", "duration_seconds": 3.2,
                      "usage": {"total_tokens": 1234}}))
elif mode == "image":
    brain = pathlib.Path(os.environ["CASE_AGY_BRAIN"])
    (brain / "conv-1").mkdir(parents=True, exist_ok=True)
    (brain / "conv-1" / "substation_1.jpg").write_bytes(b"jpg")
    (brain / "conv-1" / "notes.md").write_text("not an image", encoding="utf-8")
    (brain / "conv-2").mkdir(exist_ok=True)
    (brain / "conv-2" / "other_run.png").write_bytes(b"png")  # another conversation's image: not ours
    print(json.dumps({"conversation_id": "conv-1", "status": "SUCCESS", "response": "Made substation_1.jpg.",
                      "duration_seconds": 40, "usage": {"total_tokens": 16000}}))
elif mode == "error":
    print(json.dumps({"status": "ERROR", "error": "quota exhausted", "response": ""}))
else:
    print("crash", file=sys.stderr); sys.exit(1)
'''


@pytest.fixture
def fake_agy(world, monkeypatch):
    script = write(world["root"] / "fake_agy.py", FAKE_AGY)
    log = world["root"] / "agy-log.json"
    monkeypatch.setenv("CASE_AGY", str(script))
    monkeypatch.setenv("FAKE_AGY_LOG", str(log))
    add_gemini(world)
    assert case.main(["sync"]) == 0
    return log


def test_bridge_runs_read_only_in_the_project(world, fake_agy, capsys):
    code, out, err = (case.main(["gemini", "--role", "refuter", "--project", "billing",
                                 "--brief", "Refute research/2026-12-10-queues.md, round 1."]),
                      *capsys.readouterr())
    assert code == 0 and out.strip() == "No refutation stands."
    assert "model=gemini-4-neon-high" in err and "tokens=1234" in err
    seen = json.loads(fake_agy.read_text(encoding="utf-8"))
    assert seen["readonly"] == "1" and seen["project"] == "billing"
    assert os.path.samefile(seen["cwd"], world["billing"])
    assert seen["args"][seen["args"].index("--model") + 1] == "gemini-4-neon-high"
    assert str(world["billing_repo"]) in seen["args"]  # the repo is added to agy's workspace
    assert "# refuter" in seen["prompt"] and "Refute research/2026-12-10-queues.md" in seen["prompt"]
    assert "read-only" in seen["prompt"]
    prompt = seen["args"][seen["args"].index("-p") + 1]
    assert not os.path.exists(prompt.split("Read ", 1)[1].split(" and follow", 1)[0])  # the brief is removed


@pytest.mark.parametrize("mode", ["error", "crash"])
def test_bridge_reports_unavailable_so_the_caller_falls_back(world, fake_agy, monkeypatch, capsys, mode):
    monkeypatch.setenv("FAKE_AGY_MODE", mode)
    code = case.main(["gemini", "--role", "code_review", "--project", "billing", "--brief", "Review BIL-001."])
    assert code == reviewers.GEMINI_UNAVAILABLE
    assert capsys.readouterr().out == ""


def test_bridge_refuses_a_project_without_its_agy_hook(world, fake_agy, capsys):
    """Refuter finding (Gemini, round 1): agy would run unguarded in a project not yet synced."""
    (world["billing"] / ".agents" / "hooks.json").unlink()
    assert case.main(["gemini", "--role", "refuter", "--project", "billing", "--brief", "x"]) == reviewers.GEMINI_UNAVAILABLE
    assert "run case.py sync" in capsys.readouterr().err
    assert not fake_agy.exists()


def test_bridge_without_a_model_or_agy(world, monkeypatch, capsys):
    assert case.main(["gemini", "--role", "refuter", "--project", "billing", "--brief", "x"]) == reviewers.GEMINI_UNAVAILABLE
    assert "no model for role" in capsys.readouterr().err
    add_gemini(world)
    monkeypatch.setenv("CASE_AGY", "")
    monkeypatch.setattr(reviewers, "agy_command", lambda: None)
    assert case.main(["gemini", "--role", "refuter", "--project", "billing", "--brief", "x"]) == reviewers.GEMINI_UNAVAILABLE
    assert "agy command was not found" in capsys.readouterr().err


def test_agy_session_folder_is_the_case_workspace_not_agys_first_folder(world):
    """Real-session finding: with --add-dir, agy sends as `cwd` the first folder in sorted order (a temp folder)."""
    write(world["billing"] / ".agents" / "hooks.json", "{}")
    other = world["root"] / "aaa-temp"
    other.mkdir()
    payload = json.dumps({"toolCall": {"name": "read_file", "args": {"Path": str(world["billing"] / "project.md")}},
                          "cwd": str(other), "workspacePaths": [str(other), str(world["billing_repo"]), str(world["billing"])]})
    out = agy_call(world, "", {}, raw=payload)
    assert out["decision"] == "allow", out


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                   check=True, capture_output=True)


def test_review_context_gives_gemini_what_a_shell_would(world, monkeypatch):
    repo = world["root"] / "realrepo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo / "app.py", "def f():\n    return 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "first")
    git(repo, "checkout", "-q", "-b", "feature/retries")
    write(repo / "app.py", "def f():\n    return 2\n")
    git(repo, "commit", "-q", "-am", "retry twice")
    write(repo / "notes.txt", "uncommitted\n")
    toml = world["billing"] / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace('path = "../../../repos/billing"',
                    f'path = "{repo.as_posix()}"\ntest_command = "git --version"'), encoding="utf-8")
    write(world["billing"] / "tasks" / "BIL-009-retries.md",
          "---\nid: BIL-009\nstatus: in_progress\nrepo: billing\nbranch: feature/retries\n---\n\n# Retries\n")
    project = case.find_project("billing")
    context = reviewers.review_context(project, "BIL-009")
    assert "Base: `main`" in context and "retry twice" in context
    assert "-    return 1" in context and "+    return 2" in context
    assert "?? notes.txt" in context
    assert "PASS billing" in context and "Read `tasks/BIL-009-retries.md`" in context


def test_bridge_task_flag_adds_the_review_context(world, fake_agy, monkeypatch, capsys):
    monkeypatch.setattr(case, "review_context", lambda project, task, base=None, tests=True: f"CONTEXT FOR {task} base={base}")
    assert case.main(["gemini", "--role", "code_review", "--project", "billing", "--task", "BIL-001"]) == 0
    seen = json.loads(fake_agy.read_text(encoding="utf-8"))
    assert "Review task BIL-001." in seen["prompt"] and "CONTEXT FOR BIL-001 base=None" in seen["prompt"]
    assert "# code-reviewer" in seen["prompt"] and "without a shell" in seen["prompt"]



# --- phase 2: second search, transcription, attachments ----------------------------------------------

@pytest.mark.parametrize("name,args", [
    ("write_to_file", {"TargetFile": "x.md", "CodeContent": "x"}),
    ("replace_file_content", {"TargetFile": "project.md"}),
    ("multi_replace_file_content", {"TargetFile": "project.md"}),
    ("sed_file", {"File": "project.md"}),
    ("notebook_edit", {"Path": "a.ipynb"}),
    ("open_browser_url", {"Url": "https://example.com"}),
    ("execute_browser_javascript", {"Script": "x"}),
])
def test_agy_real_tool_names_are_blocked_in_read_only(world, name, args):
    """The init event of agy 1.5.30 lists these tool names, not only the documented ones."""
    denies(world, name, args, readonly=True, match="read-only")


def test_agy_real_tool_names_follow_the_guard_outside_read_only(world):
    denies(world, "write_to_file", {"TargetFile": str(world["shop"] / "x.md")}, match="outside")
    denies(world, "sed_file", {"File": str(world["shop"] / "x.md")}, match="outside")
    allows(world, "view_file", {"AbsolutePath": str(world["billing"] / "project.md")}, readonly=True)
    denies(world, "view_file", {"AbsolutePath": str(world["shop"] / "project.md")}, readonly=True, match="outside")
    allows(world, "read_url_content", {"Url": "https://example.com"}, readonly=True)
    allows(world, "search_web", {"query": "x"}, readonly=True)


def test_research_prompt_carries_its_instructions(world):
    project = case.find_project("billing")
    research = reviewers.gemini_prompt(project, "research", "Question: X")
    assert "second researcher" in research and "# Second search (the other model family)" in research
    red_team = reviewers.gemini_prompt(project, "red_team", "Audit auth module.")
    assert "offensive security auditor" in red_team and "# red-team: offensive security audit" in red_team
    assert "may generate images" not in red_team


def test_bridge_attachments_are_copied_into_the_projects_brief_folder_and_removed(world, fake_agy, capsys):
    page = write(world["root"] / "pages" / "page-1.png", "png")
    assert case.main(["gemini", "--role", "research", "--project", "billing", "--brief", "Inspect.",
                      "--model", "gemini-4-neon-medium", "--attach", str(page)]) == 0
    seen = json.loads(fake_agy.read_text(encoding="utf-8"))
    copy = next(line for line in seen["prompt"].splitlines() if "001-page-1.png" in line).strip("- `")
    assert f"case-gemini{os.sep}billing{os.sep}" in copy
    assert not os.path.exists(copy)  # removed after the run
    assert page.exists()  # the original is untouched


def test_bridge_rejects_a_missing_attachment(world, fake_agy, capsys):
    assert case.main(["gemini", "--role", "research", "--project", "billing", "--brief", "x",
                      "--attach", str(world["root"] / "nope.png")]) == 2
    assert "attached file not found" in capsys.readouterr().err


def test_bridge_does_not_attach_a_file_with_secrets(world, fake_agy, capsys):
    secret = write(world["root"] / ".env.local", "x")
    attach = ["gemini", "--role", "research", "--project", "billing", "--brief", "x", "--model", "gemini-4-neon-medium", "--attach"]
    assert case.main([*attach, str(secret)]) == reviewers.GEMINI_UNAVAILABLE
    assert ".env.local was not attached" in capsys.readouterr().err and not fake_agy.exists()
    link = world["root"] / "note.txt"
    try:
        link.symlink_to(secret)
    except OSError:
        return  # links need a permission here
    assert case.main([*attach, str(link)]) == reviewers.GEMINI_UNAVAILABLE and not fake_agy.exists()


# --- phase 3: recordings and images ------------------------------------------------------------------

def test_image_role_may_make_images_and_nothing_else(world):
    allows(world, "generate_image", {"Prompt": "a substation", "ImageName": "sub", "AspectRatio": "16:9"},
           readonly=True, images=True)
    allows(world, "invoke_subagent", {"TypeName": "image-generator", "Role": "Image Generator", "Prompt": "x"},
           readonly=True, images=True)
    allows(world, "send_message", {"Recipient": "conv-1", "Message": "done"}, readonly=True, images=True)
    denies(world, "invoke_subagent", {"TypeName": "general", "Prompt": "x"}, readonly=True, images=True,
           match="image-generator")
    denies(world, "generate_image", {"Prompt": "x", "ImagePaths": [str(world["shop"] / "logo.png")]},
           readonly=True, images=True)  # a reference image from another project
    denies(world, "write_to_file", {"TargetFile": str(world["billing"] / "x.md")}, readonly=True, images=True)
    denies(world, "run_command", {"CommandLine": "dir"}, readonly=True, images=True)


def test_other_read_only_roles_cannot_make_images(world):
    denies(world, "generate_image", {"Prompt": "x"}, readonly=True)
    denies(world, "invoke_subagent", {"TypeName": "image-generator"}, readonly=True)


def test_role_prompt_for_images(world):
    project = case.find_project("billing", case.load_vaults())
    research = reviewers.gemini_prompt(project, "research", "Check X.")
    assert "may generate images" not in research
    image = reviewers.gemini_prompt(project, "image", "One image.")
    assert "# Making images for a presentation (Gemini)" in image and "may generate images" in image


def test_bridge_image_saves_this_runs_images_in_artifacts(world, fake_agy, monkeypatch, capsys):
    brain = world["root"] / "brain"
    monkeypatch.setenv("CASE_AGY_BRAIN", str(brain))
    monkeypatch.setenv("FAKE_AGY_MODE", "image")
    code = case.main(["gemini", "--role", "image", "--project", "billing", "--model", "gemini-4-hydrogen-low",
                      "--out", "artifacts/deck/img", "--brief", "A substation at dusk, 16:9."])
    out, err = capsys.readouterr()
    assert code == 0, err
    saved = world["billing"] / "artifacts" / "deck" / "img" / "substation_1.jpg"
    assert saved.read_bytes() == b"jpg" and str(saved) in out
    assert not (saved.parent / "other_run.png").exists() and not (saved.parent / "notes.md").exists()
    assert "images=1" in err
    seen = json.loads(fake_agy.read_text(encoding="utf-8"))
    assert seen["images"] == "1" and seen["readonly"] == "1"


def test_bridge_image_without_an_image_is_unavailable(world, fake_agy, monkeypatch, capsys):
    monkeypatch.setenv("CASE_AGY_BRAIN", str(world["root"] / "brain"))
    code = case.main(["gemini", "--role", "image", "--project", "billing", "--model", "m",
                      "--out", "artifacts/deck", "--brief", "x"])
    assert code == reviewers.GEMINI_UNAVAILABLE and "no image was produced" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [
    ["--role", "image", "--brief", "x"],                                   # no --out
    ["--role", "refuter", "--out", "artifacts/x", "--brief", "x"],         # --out on another role
    ["--role", "image", "--out", "notes", "--brief", "x"],                 # outside artifacts/
    ["--role", "image", "--out", "../shop/artifacts", "--brief", "x"],     # another project
])
def test_bridge_image_output_stays_in_the_projects_artifacts(world, fake_agy, capsys, argv):
    assert case.main(["gemini", "--project", "billing", "--model", "m", *argv]) == 2
    assert not fake_agy.exists()


def test_other_roles_do_not_get_the_image_permission(world, fake_agy, monkeypatch, capsys):
    monkeypatch.setenv("CASE_GEMINI_IMAGES", "1")  # even if it leaked into the caller's environment
    assert case.main(["gemini", "--role", "research", "--project", "billing", "--model", "m", "--brief", "x"]) == 0
    assert json.loads(fake_agy.read_text(encoding="utf-8"))["images"] is None


# --- phase 4: Antigravity as the fallback host -------------------------------------------------------

def test_sync_writes_gemini_md_and_skills_for_antigravity(world, capsys):
    assert case.main(["sync"]) == 0
    gmd = (world["billing"] / "GEMINI.md").read_text(encoding="utf-8")
    assert gmd.startswith(workspace.GEMINI_MARK)
    assert f"@[CASE shared rules]({ENGINE.as_posix()}/AGENTS.md)" in gmd
    assert "## Running in Antigravity" in gmd and "`case.py ask` exits with 3" in gmd
    assert "## Project rules" in gmd and "Task prefix:" in gmd  # the same project part as CLAUDE.md
    skills = json.loads((world["billing"] / ".agents" / "skills.json").read_text(encoding="utf-8"))
    assert skills == {"entries": [{"path": (ENGINE / "codex" / "skills").as_posix()}]}
    assert (ENGINE / "codex" / "skills" / "researcher" / "references" / "second-search.md").is_file()


@pytest.mark.parametrize("change", ["delete_skills", "stale_gemini_md"])
def test_check_watches_the_antigravity_files(world, capsys, change):
    assert case.main(["sync"]) == 0
    if change == "delete_skills":
        (world["billing"] / ".agents" / "skills.json").unlink()
    else:
        gmd = world["billing"] / "GEMINI.md"
        gmd.write_text(gmd.read_text(encoding="utf-8") + "\nold line\n", encoding="utf-8")
    capsys.readouterr()
    case.main(["check", "--project", "billing"])
    assert "billing: workspace out of date" in capsys.readouterr().out


def test_sync_keeps_a_hand_written_gemini_md(world, capsys):
    write(world["billing"] / "GEMINI.md", "# my own rules\n")
    assert case.main(["sync"]) == 0
    assert (world["billing"] / "GEMINI.md").read_text(encoding="utf-8") == "# my own rules\n"
    assert "GEMINI.md was written by hand" in capsys.readouterr().err


def test_agy_host_cannot_change_gemini_md_or_skills(world):
    assert case.main(["sync"]) == 0
    denies(world, "write_file", {"Path": str(world["billing"] / "GEMINI.md")}, match="settings")
    denies(world, "write_to_file", {"TargetFile": str(world["billing"] / ".agents" / "skills.json")})
    denies(world, "run_command", {"CommandLine": "echo x > GEMINI.md"})
    allows(world, "write_file", {"Path": str(world["billing"] / "notes" / "n.md")})  # a host may write the KB


FAKE_AGY_HOST = r'''
import json, os, sys
json.dump({"args": sys.argv[1:], "cwd": os.getcwd(), "project": os.environ.get("CASE_PROJECT"),
           "home": os.environ.get("CASE_HOME"), "readonly": os.environ.get("CASE_READONLY"),
           "images": os.environ.get("CASE_GEMINI_IMAGES")}, open(os.environ["FAKE_AGY_LOG"], "w"))
sys.exit(7)
'''


def test_case_agy_opens_the_project_in_antigravity(world, monkeypatch):
    script = write(world["root"] / "fake_agy_host.py", FAKE_AGY_HOST)
    log = world["root"] / "host-log.json"
    monkeypatch.setenv("CASE_AGY", str(script))
    monkeypatch.setenv("FAKE_AGY_LOG", str(log))
    monkeypatch.setenv("CASE_READONLY", "1")  # leaked from a Gemini call: must not reach the host
    monkeypatch.setenv("CASE_GEMINI_IMAGES", "1")
    assert case.main(["sync"]) == 0
    assert case.main(["agy", "--project", "billing", "--", "--model", "gemini-4-neon-high"]) == 7
    seen = json.loads(log.read_text(encoding="utf-8"))
    assert os.path.samefile(seen["cwd"], world["billing"])
    assert seen["project"] == "billing" and os.path.samefile(seen["home"], ENGINE)
    assert seen["readonly"] is None and seen["images"] is None
    assert str(world["billing_repo"]) in seen["args"] and str(ENGINE) in seen["args"]
    assert seen["args"][-2:] == ["--model", "gemini-4-neon-high"]


def test_case_agy_refuses_an_unsynced_workspace(world, monkeypatch, capsys):
    script = write(world["root"] / "fake_agy_host.py", FAKE_AGY_HOST)
    monkeypatch.setenv("CASE_AGY", str(script))
    monkeypatch.setenv("FAKE_AGY_LOG", str(world["root"] / "host-log.json"))
    assert case.main(["sync"]) == 0
    (world["billing"] / "GEMINI.md").unlink()
    assert case.main(["agy", "--project", "billing"]) == 2
    assert "run case.py sync" in capsys.readouterr().err
    assert not (world["root"] / "host-log.json").exists()
