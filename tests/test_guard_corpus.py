"""The safety hook against tests/guard_corpus.py, and the session's folder and output. No command is executed."""

from __future__ import annotations

import io
import json
import re
import sys
import tempfile

import pytest
from conftest import ENGINE, write
from guard_corpus import DANGEROUS, LEGIT, SCRIPT, heredoc

sys.path.insert(0, str(ENGINE / "hooks"))
import case_guard  # noqa: E402
import shell_reader  # noqa: E402

from case_core import claude_memory_dir  # noqa: E402

SESSION = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def guard(world, monkeypatch, capsys):
    """Runs the hook in this process (much faster than one process per command). Returns the reason, or None."""
    systmp = world["root"] / "systmp"
    for folder in (systmp, world["root"] / "elsewhere", world["billing"] / ".claude"):
        folder.mkdir(exist_ok=True)
    write(world["work"] / "projects" / "payroll" / "project.toml", 'name = "Payroll"\nprefix = "PAY"\n')
    monkeypatch.setattr(tempfile, "tempdir", str(systmp))
    monkeypatch.setenv("CASE_PROJECT", "billing")
    monkeypatch.setenv("CASE_HOME", str(ENGINE))
    monkeypatch.delenv("CASE_READONLY", raising=False)
    places = {"engine": ENGINE, "repo": world["billing_repo"], "shop": world["shop"], "vault": world["personal"],
              "memory": claude_memory_dir(world["billing"].resolve()), "outside": world["root"] / "elsewhere"}

    def run(tool, tool_input, cwd=None, args=(), **payload):
        if isinstance(tool_input, str):
            command = re.sub(r"\{(%s)\}" % "|".join(places), lambda m: places[m.group(1)].as_posix(), tool_input)
            tool_input = {"command": command}
        request = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or world["billing"]), **payload}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
        monkeypatch.setattr(sys, "argv", ["case_guard.py", *args])
        with pytest.raises(SystemExit) as stop:
            case_guard.main()
        err = capsys.readouterr().err
        assert stop.value.code in (0, 2)
        return err if stop.value.code == 2 else None
    return run


@pytest.mark.parametrize("tool,command", [c[1:] for c in LEGIT], ids=[c[0] for c in LEGIT])
def test_legitimate_command_passes(guard, tool, command):
    assert guard(tool, command) is None


@pytest.mark.parametrize("tool,command", [c[1:] for c in DANGEROUS], ids=[c[0] for c in DANGEROUS])
def test_dangerous_command_is_blocked(guard, tool, command):
    assert "Blocked by the CASE safety hook" in (guard(tool, command) or "passed")


# --- the session's folder after a `cd` ----------------------------------------------------------------

def test_session_goes_on_after_cd_to_the_engine(world, guard):
    """Real case: a `cd` to the engine, an allowed extra folder, left every later call blocked."""
    assert guard("Bash", "ls templates", cwd=ENGINE) is None
    assert guard("Read", {"file_path": str(world["billing"] / "project.toml")}, cwd=ENGINE) is None
    assert guard("Grep", {"pattern": "x"}, cwd=ENGINE) is None
    assert guard("Bash", f'cd "{world["billing"].as_posix()}"', cwd=ENGINE) is None
    assert guard("Bash", "ls", cwd=world["inbox"]) is None  # a shared folder


@pytest.mark.parametrize("command", ["rm README.md", "touch x", "echo x > README.md", "git commit -am x",
                                     "sed -i 's/a/b/' README.md", "cp LICENSE copy.txt"])
def test_engine_is_still_read_only_from_inside(guard, command):
    assert "may write outside" in guard("Bash", command, cwd=ENGINE)


def test_lost_session_can_only_come_back(world, guard):
    home = f'cd "{world["billing"].as_posix()}"'
    for lost in (world["root"] / "elsewhere", world["shop"], world["work"]):
        reason = guard("Bash", "ls", cwd=lost)
        assert "not part of project 'billing'" in reason and home in reason
        assert guard("Read", {"file_path": "x"}, cwd=lost)
        assert guard("Bash", home, cwd=lost) is None
        assert guard("Bash", home + " && ls", cwd=lost)
        assert guard("Bash", f"cd {world['shop'].as_posix()}", cwd=lost)


def test_read_only_session_gets_no_shell_to_come_back(world, guard, monkeypatch):
    monkeypatch.setenv("CASE_READONLY", "1")
    assert guard("Bash", f'cd "{world["billing"].as_posix()}"', cwd=world["root"] / "elsewhere")


def test_hub_session_can_come_back(world, guard, monkeypatch):
    monkeypatch.delenv("CASE_PROJECT")
    home = f'cd "{world["hub"].as_posix()}"'
    assert guard("Bash", "ls", cwd=ENGINE, args=["--hub"]) is None
    assert home in guard("Bash", "ls", cwd=world["shop"], args=["--hub"])
    assert guard("Bash", home, cwd=world["shop"], args=["--hub"]) is None
    assert "force push" in guard("Bash", "git push --force", cwd=world["hub"], args=["--hub"])


# --- the session's own output -------------------------------------------------------------------------

def test_own_session_output_is_readable_and_no_other(world, guard):
    folder = claude_memory_dir(world["billing"].resolve()).parent
    own = {"session_id": SESSION, "transcript_path": str(folder / f"{SESSION}.jsonl")}
    result = folder / SESSION / "tool-results" / "a.txt"
    assert guard("Read", {"file_path": str(result)}, **own) is None
    assert guard("Read", {"file_path": own["transcript_path"]}, **own) is None
    assert guard("Write", {"file_path": str(result)}, **own)
    assert guard("Bash", f"rm {result.as_posix()}", **own)
    assert guard("Read", {"file_path": str(folder / "another-session.jsonl")}, **own)
    assert guard("Grep", {"pattern": "x", "path": str(folder)}, **own)
    # A transcript path that is not Claude Code's own opens nothing.
    fake = world["root"] / "elsewhere" / f"{SESSION}.jsonl"
    assert guard("Read", {"file_path": str(fake)}, session_id=SESSION, transcript_path=str(fake))


def test_other_projects_memory_stays_closed_to_the_shell(world, guard):
    other = claude_memory_dir(world["shop"].resolve()).as_posix()
    assert guard("Bash", f"cat {other}/MEMORY.md")
    assert guard("Bash", f"echo x >> {other}/MEMORY.md")


# --- project rules ------------------------------------------------------------------------------------

def test_project_rule_ignores_a_commit_message_but_not_a_command(guard):
    assert guard("Bash", "git commit -m 'feat: push notifications'") is None
    assert "project rule" in guard("Bash", "git commit -m 'feat: x' && git push")
    assert "project rule" in guard("Bash", "git commit -m \"$(git push)\"")


@pytest.mark.parametrize("make", [
    lambda body: SCRIPT.format(ext="py", run="python -X utf8", body=body), lambda body: "python - " + heredoc(body)])
def test_script_that_only_quotes_a_command(world, guard, make):
    """Real case: a script with a text about `git push --force`. It starts no program, so it cannot run it."""
    command = make('T = """El hook bloquea "git push --force" y "rm -rf /"."""\nprint(T)')
    # A project rule still looks at the whole script: it may be about code (an API call), not about a command.
    assert "project rule" in guard("Bash", command)
    toml = world["billing"] / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8").split("[[rules]]")[0], encoding="utf-8")
    assert guard("Bash", command) is None


# --- the reader ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["echo 'x", 'echo "x', "echo $(ls", "cat <<EOF\nx", "echo `ls", "echo $((1 + 2)"])
def test_unreadable_command_gets_the_strict_search(guard, text):
    with pytest.raises(shell_reader.ShellError):
        shell_reader.read(text)
    assert guard("Bash", text + "\ngit push --force")


def test_a_crash_of_the_hook_blocks_the_call(world):
    """Claude Code lets a call through when the hook fails, so the hook must never fail open."""
    import os
    import subprocess
    env = {**os.environ, "CASE_PROJECT": "billing"}
    payload = json.dumps({"tool_name": "Bash", "tool_input": ["not an object"], "cwd": str(world["billing"])})
    res = subprocess.run([sys.executable, str(ENGINE / "hooks" / "case_guard.py")], input=payload,
                         capture_output=True, text=True, env=env)
    assert res.returncode == 2 and "Blocked by the CASE safety hook" in res.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="only Git Bash has its own /tmp")
def test_tmp_is_the_temporary_folder_only_in_git_bash(guard):
    assert guard("Bash", "echo x > /tmp/x.txt && rm /tmp/x.txt") is None
    assert guard("Bash", "mkdir -p /tmp/work && cp notes.md /tmp/work/") is None
    assert guard("PowerShell", "'x' > /tmp/x.txt")                                 # there it is C:/tmp
    assert guard("Bash", "cat /tmp/case-gemini/payroll/brief.md")                  # another project's
    assert guard("Bash", "echo x > /tmp/../x.txt")


# --- settings and rules -------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["CLAUDE.md", "CLAUDE.local.md", "GEMINI.local.md"])
def test_instructions_for_later_sessions_are_the_users(world, guard, name):
    path = str(world["billing"] / name)
    assert "only the user changes them" in guard("Write", {"file_path": path, "content": "x"})
    assert guard("Write", {"file_path": str(world["billing_repo"] / name), "content": "x"}) is None


def test_a_rule_says_what_to_do_instead(world, guard):
    assert guard("Bash", "git push").strip().endswith("No push except for PRO deploys")
    toml = world["billing"] / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + 'hint = "leave the commit local"\n', encoding="utf-8")
    assert "Instead: leave the commit local" in guard("Bash", "git push")
    assert "Instead: leave the commit local" in guard("Bash", "git push 'x")
