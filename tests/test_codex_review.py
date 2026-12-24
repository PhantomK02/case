"""Codex as the other model family: the `[codex]` table, the check of its sandbox and `case.py ask`."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

import pytest
from conftest import write

import case
import reviewers
import codex_review
from case_core import CaseError, load_codex

# A codex whose sandbox and answer depend on FAKE_CODEX_MODE. Like the real one, `sandbox` runs the command it is given.
FAKE_CODEX = r'''
import json, os, sys, pathlib
args, mode = sys.argv[1:], os.environ.get("FAKE_CODEX_MODE", "ok")
log = pathlib.Path(os.environ["FAKE_CODEX_LOG"])
seen = json.loads(log.read_text(encoding="utf-8")) if log.exists() else []
prompt = sys.stdin.buffer.read().decode("utf-8").replace("\r\n", "\n") if args[0] == "exec" else ""
seen.append({"args": args, "cwd": os.getcwd(), "readonly": os.environ.get("CASE_READONLY"), "prompt": prompt})
log.write_text(json.dumps(seen), encoding="utf-8")
if args[0] == "sandbox":
    if mode == "no_sandbox":
        print("windows sandbox failed: not available", file=sys.stderr); sys.exit(1)
    if mode == "real_shell":
        import subprocess
        sys.exit(subprocess.call(args[args.index("--") + 1:]))
    print({"leaks": "READS\nLEAKS", "writes": "READS\nWRITES", "secrets": "READS\nSECRETS", "blind": ""}.get(mode, "READS")); print("END"); sys.exit(0)
def say(**event): print(json.dumps(event))
say(type="thread.started", thread_id="t")
if mode == "quota":
    say(type="turn.failed", error={"message": "usage limit\nreached"}); sys.exit(1)
say(type="item.completed", item={"type": "agent_message", "text": "Let me look."})
if mode == "cut": sys.exit(0)
say(type="item.completed", item={"type": "agent_message", "text": "No refutation stands: ñ."})
say(type="turn.completed", usage=["?"] if mode == "odd_usage" else {"input_tokens": 1200, "output_tokens": 34})
'''


def configure(world, table, body):
    cfg = world["root"] / "config.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + f"\n[{table}]\n{body}", encoding="utf-8")


@pytest.fixture
def fake_codex(world, monkeypatch):
    script, log = write(world["root"] / "fake_codex.py", FAKE_CODEX), world["root"] / "codex-log.json"
    monkeypatch.setenv("CASE_CODEX", str(script))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("PYTHONUTF8", "1")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    configure(world, "codex", 'refuter = "gpt-test"\nresearch = "gpt-test"\n')
    return log


def ask(*extra, role="refuter", command="ask"):
    return case.main([command, "--role", role, "--project", "billing", "--brief", "Refute it, señor.", *extra])


def calls(log):
    return json.loads(log.read_text(encoding="utf-8")) if log.exists() else []


def settings(args):
    """The -c options as the TOML they are."""
    out = {}
    for flag, value in zip(args, args[1:]):
        if flag == "-c":
            key, _ = value.split("=", 1)
            node = tomllib.loads(value)
            for part in key.split("."):
                node = node[part]
            out[key] = node
    return out


def test_ask_runs_codex_read_only_after_checking_its_sandbox(world, fake_codex, capsys):
    assert ask() == 0
    out, err = capsys.readouterr()
    assert out.strip() == "No refutation stands: ñ."  # the last message, not the first
    assert "codex: model=gpt-test role=refuter tokens=1234" in err
    check, turn = calls(fake_codex)
    assert check["args"][0] == "sandbox" and turn["args"][0] == "exec" and turn["readonly"] == "1"
    assert os.path.samefile(turn["cwd"], world["billing"])
    for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules", "--json"):
        assert flag in turn["args"]
    assert "Refute it, señor." in turn["prompt"] and "# refuter" in turn["prompt"] and "You are Codex" in turn["prompt"]
    assert not any(reviewers.brief_folder(case.find_project("billing")).iterdir())  # nothing is left behind


def test_the_profile_reads_the_project_and_nothing_else(world, fake_codex):
    assert ask() == 0
    check, turn = calls(fake_codex)
    options = settings(turn["args"])
    assert settings(check["args"]) == options  # what was checked is what runs
    files = options["permissions.case.filesystem"]
    assert files[":root"] == "deny" and options["default_permissions"] == "case"
    assert options["permissions.case.network.enabled"] is False and options["approval_policy"] == "never"
    assert options["web_search"] == "disabled" and options["shell_environment_policy.inherit"] == "core"
    repo = files[world["billing_repo"].as_posix()]
    assert repo["."] == files[":workspace_roots"]["."] == "read" and repo["**/.[eE][nN][vV]"] == repo["**/*.[pP][eE][mM]"] == "deny"
    assert "write" not in json.dumps(files)
    assert not [p for p in files if "shop" in Path(p).parts or "holdout" in p]


def test_only_the_research_role_searches_the_web(world, fake_codex):
    assert ask(role="research") == 0
    assert settings(calls(fake_codex)[-1]["args"])["web_search"] == "live"


@pytest.mark.parametrize("mode,reason", [
    ("leaks", "read outside the project"), ("writes", "write"), ("secrets", "files that hold secrets"),
    ("blind", "does not let it read the project"),
    ("no_sandbox", "did not start: windows sandbox failed"),
])
def test_without_a_sandbox_that_works_the_model_is_never_called(world, fake_codex, monkeypatch, capsys, mode, reason):
    monkeypatch.setenv("FAKE_CODEX_MODE", mode)
    assert ask() == reviewers.GEMINI_UNAVAILABLE
    assert reason in capsys.readouterr().err
    assert [c["args"][0] for c in calls(fake_codex)] == ["sandbox"]


def test_the_check_notices_that_nothing_is_enforced(world, fake_codex, monkeypatch, capsys):
    """The real script of the check, run with no sandbox around it: it reads the outside file and it writes."""
    monkeypatch.setenv("FAKE_CODEX_MODE", "real_shell")
    assert ask() == reviewers.GEMINI_UNAVAILABLE
    assert "read outside the project and read files that hold secrets and write" in capsys.readouterr().err


@pytest.mark.parametrize("mode,reason", [("quota", "usage limit reached"), ("cut", "error=")])
def test_a_turn_that_does_not_finish_is_not_an_answer(world, fake_codex, monkeypatch, capsys, mode, reason):
    monkeypatch.setenv("FAKE_CODEX_MODE", mode)
    assert ask() == reviewers.GEMINI_UNAVAILABLE
    out, err = capsys.readouterr()
    assert out == "" and reason in err


def test_attached_files_are_copied_where_codex_may_read_them(world, fake_codex):
    page = write(world["root"] / "page.txt", "x")
    assert ask("--attach", str(page)) == 0
    turn = calls(fake_codex)[-1]
    copy = turn["prompt"].split("## Attached files\n\n- `", 1)[1].split("`", 1)[0]
    assert Path(copy).parent.as_posix() in settings(turn["args"])["permissions.case.filesystem"]
    assert not Path(copy).exists()


def test_a_file_with_secrets_is_not_attached(world, fake_codex, capsys):
    """Its copy has a number in front, so the names that the sandbox denies would not catch it."""
    assert ask("--attach", str(write(world["root"] / ".env.local", "x"))) == reviewers.GEMINI_UNAVAILABLE
    assert ".env.local was not attached" in capsys.readouterr().err and not calls(fake_codex)


def test_a_link_to_a_secret_is_not_attached(world, fake_codex, capsys):
    link = world["root"] / "note.txt"
    try:
        link.symlink_to(write(world["root"] / ".env.local", "x"))
    except OSError:
        pytest.skip("links need a permission here")
    assert ask("--attach", str(link)) == reviewers.GEMINI_UNAVAILABLE and not calls(fake_codex)


def test_codex_does_not_review_codex(world, fake_codex, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_THREAD_ID", "t")
    assert ask() == reviewers.GEMINI_UNAVAILABLE
    assert "same model family" in capsys.readouterr().err and not calls(fake_codex)


def test_odd_usage_does_not_lose_the_answer(world, fake_codex, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_CODEX_MODE", "odd_usage")
    assert ask() == 0 and "tokens=?" in capsys.readouterr().err


@pytest.mark.parametrize("step", ["sandbox", "exec"])
def test_a_timeout_falls_back(world, fake_codex, monkeypatch, capsys, step):
    real = codex_review.subprocess.run

    def slow(args, **kw):
        if step in args:
            raise codex_review.subprocess.TimeoutExpired(args, 1)
        return real(args, **kw)
    monkeypatch.setattr(codex_review.subprocess, "run", slow)
    assert ask() == reviewers.GEMINI_UNAVAILABLE and "did not answer" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["with space", "a & b (1)", "it's ñ", "a&b"])
def test_the_check_works_in_folders_with_odd_names(tmp_path, name):
    folder = tmp_path / name / "run"
    folder.mkdir(parents=True)
    inside = write(tmp_path / name / "in.txt", "x")
    out = codex_review.subprocess.run(codex_review._probe_script(folder, inside, tmp_path / "missing"),
                                      capture_output=True, text=True)
    assert out.stdout.split() == ["READS", "WRITES", "END"], out


def test_a_folder_appears_once_in_the_profile(tmp_path):
    """Twice would be invalid, or would lose the denied names: the shared folder may hold the codex program."""
    program = write(tmp_path / "@openai" / "codex.js", "")
    files = settings(codex_review.overrides([str(program)], [program.parent, tmp_path / "x" / ".." / "@openai"]))
    assert files["permissions.case.filesystem"][program.parent.resolve().as_posix()]["."] == "read"


def test_ask_takes_the_task_and_the_shared_folders(world, fake_codex, monkeypatch):
    shared = world["root"] / "library"
    monkeypatch.setattr(case, "review_context", lambda project, task, base=None, tests=True: f"CONTEXT FOR {task}")
    assert ask("--task", "BIL-001") == 0
    turn = calls(fake_codex)[-1]
    assert "CONTEXT FOR BIL-001" in turn["prompt"]
    assert shared.resolve().as_posix() in settings(turn["args"])["permissions.case.filesystem"]


def test_inside_antigravity_gemini_does_not_review_gemini(world, fake_codex, monkeypatch, capsys):
    configure(world, "gemini", 'code_review = "g"\n')
    monkeypatch.setenv("CASE_HOST", "gemini")
    assert ask(role="code_review") == reviewers.GEMINI_UNAVAILABLE
    assert "same model family" in capsys.readouterr().err
    assert ask() == 0  # Codex is another family


def test_gemini_stays_gemini_and_other_roles_fall_back(world, fake_codex, capsys):
    assert ask(command="gemini") == reviewers.GEMINI_UNAVAILABLE  # the old command never spends Codex quota
    assert ask(role="cheap") == reviewers.GEMINI_UNAVAILABLE  # in neither table
    assert "codex" not in capsys.readouterr().err and not calls(fake_codex)


@pytest.mark.parametrize("body,error", [('image = "x"\n', "unknown \\[codex\\] role"), ('refuter = ""\n', "must be a model name")])
def test_codex_config_errors(world, body, error):
    configure(world, "codex", body)
    with pytest.raises(CaseError, match=error):
        load_codex()


def test_a_role_belongs_to_one_family(world):
    configure(world, "codex", 'refuter = "a"\n')
    configure(world, "gemini", 'refuter = "b"\n')
    with pytest.raises(CaseError, match="refuter in both"):
        load_codex()


def test_check_says_when_codex_is_missing(world, monkeypatch, capsys):
    configure(world, "codex", 'refuter = "a"\n')
    monkeypatch.setattr(codex_review, "codex_command", lambda: None)
    case.main(["check"])
    assert "codex command was not found" in capsys.readouterr().out
    assert ask() == reviewers.GEMINI_UNAVAILABLE


def test_an_npm_install_runs_the_real_program(tmp_path, monkeypatch):
    """npm's codex.cmd goes through cmd.exe, which breaks the quotes of the profile; and Linux must see the program."""
    script = write(tmp_path / "node_modules" / "@openai" / "codex" / "bin" / "codex.js", "")
    shim = write(tmp_path / "codex.cmd", "")
    monkeypatch.delenv("CASE_CODEX", raising=False)
    monkeypatch.setattr(codex_review.shutil, "which", lambda name: str(shim) if name == "codex" else "node")
    if os.name == "nt":
        assert codex_review.codex_command() == ["node", str(script)]
    assert codex_review.own_files(["node", str(script)]) == [(tmp_path / "node_modules" / "@openai").resolve()]
    binary = write(tmp_path / "pkg" / "bin" / "codex", "")
    (tmp_path / "pkg" / "codex-resources").mkdir()
    assert codex_review.own_files([str(binary)]) == [binary.resolve(), (tmp_path / "pkg" / "codex-resources").resolve()]
