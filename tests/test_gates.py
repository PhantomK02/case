"""Review seals, the user's acceptance and the hook that enforces them, on real (temporary) git repos."""

from __future__ import annotations

import json
import subprocess
import sys

import case
import reviewers
import gates
import pytest
from case_core import CaseError, find_project
from conftest import ENGINE, write
from test_guard_corpus import guard  # noqa: F401  (fixture)

TEST = f'"{sys.executable}" check.py'


def git(repo, *args):
    res = subprocess.run(["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return res.stdout.strip()


def make_repo(path, files):
    import shutil
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    for name, text in files.items():
        write(path / name, text)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "start")
    return path


@pytest.fixture(scope="session")
def ready_repo(tmp_path_factory):
    repo = make_repo(tmp_path_factory.mktemp("ready") / "repo", {
        "app.py": "A = 1\n", "check.py": "import app\n", ".gitignore": "*.log\n__pycache__/\n"})
    git(repo, "checkout", "-q", "-b", "feature/retry")
    write(repo / "app.py", "A = 2\n")
    git(repo, "commit", "-q", "-am", "change")
    write(repo / "new.py", "B = 1\n")
    return repo


@pytest.fixture
def shop(world, ready_repo):
    """A task in review on its own branch, with one change committed and another one not."""
    import shutil
    repo = world["billing_repo"]
    shutil.rmtree(repo)
    shutil.copytree(ready_repo, repo)
    toml = world["billing"] / "project.toml"
    text = toml.read_text(encoding="utf-8").split("[[rules]]")[0]
    toml.write_text(text.replace('path = "../../../repos/billing"',
                                 f"path = \"../../../repos/billing\"\ntest_command = '{TEST}'")
                    + "[gates]\nseal = true\ndone = true\n", encoding="utf-8")
    write(world["billing"] / "tasks" / "BIL-020-retry.md",
          '---\nid: BIL-020\ntitle: "Retry"\nstatus: review\nupdated: 2026-01-01\nrepo: billing\nbranch: feature/retry\n---\n\n'
          "# BIL-020\n\nstatus: review is only text here\n")
    write(world["billing"] / "project.md", "# B\n\n| Task | What | State |\n|---|---|---|\n"
          "| [BIL-020](tasks/BIL-020-retry.md) | review of retries | review | high |\n"
          "| [BIL-021](tasks/BIL-021-x.md) | after BIL-020 | review | high |\n")
    return {"repo": repo, "dir": world["billing"], "project": find_project("billing")}


def seal(shop):
    start, files = gates.current_state(shop["project"], "BIL-020", shop["project"].repos[0])
    return gates.approve(shop["project"], "BIL-020", gates.fingerprint(start, files), "Reviewer (model)")


def state(shop):
    return gates.seal_report(shop["project"], "BIL-020")


# --- seal ---------------------------------------------------------------------------------------------

def test_seal_covers_committed_and_new_files_and_survives_the_commit(shop):
    assert state(shop)[0] == 1 and "seal: none" in state(shop)[1]
    before = git(shop["repo"], "status", "--porcelain")
    record = seal(shop)
    assert set(record["files"]) == {"app.py", "new.py"}
    assert record["checks"] == [{"command": TEST, "exit": 0}] and record["reviewer"] == "Reviewer (model)"
    assert git(shop["repo"], "status", "--porcelain") == before  # the repo's index is untouched
    assert state(shop)[0] == 0
    git(shop["repo"], "add", "new.py")
    assert state(shop)[0] == 0
    git(shop["repo"], "commit", "-q", "-m", "new")
    assert state(shop)[0] == 0


@pytest.mark.parametrize("change,message", [
    (lambda r: write(r / "app.py", "A = 3\n"), "changed after the review: app.py"),
    (lambda r: write(r / "other.py", "x\n"), "not in the review: other.py"),
    (lambda r: (r / "new.py").unlink(), "undone after the review: new.py"),
    (lambda r: (r / "check.py").unlink(), "not in the review: check.py"),
])
def test_any_later_change_expires_the_seal(shop, change, message):
    seal(shop)
    change(shop["repo"])
    code, text = state(shop)
    assert code == 1 and "EXPIRED" in text and message in text


def test_ignored_files_and_line_endings_do_not_expire_it(shop):
    git(shop["repo"], "config", "core.autocrlf", "true")
    seal(shop)
    write(shop["repo"] / "debug.log", "x")
    (shop["repo"] / "app.py").write_bytes(b"A = 2\r\n")
    assert state(shop)[0] == 0, state(shop)[1]


def test_only_what_was_reviewed_can_be_sealed(shop):
    start, files = gates.current_state(shop["project"], "BIL-020", shop["project"].repos[0])
    reviewed = gates.fingerprint(start, files)
    write(shop["repo"] / "app.py", "A = 9\n")
    with pytest.raises(CaseError, match="not the one that was reviewed"):
        gates.approve(shop["project"], "BIL-020", reviewed, "R")


def test_failing_or_dirty_tests_are_not_sealed(shop):
    write(shop["repo"] / "check.py", "raise SystemExit(3)\n")
    with pytest.raises(CaseError, match=r"fail \(exit 3\)"):
        seal(shop)
    write(shop["repo"] / "check.py", "open('report.txt', 'w').write('x')\n")
    with pytest.raises(CaseError, match="changed files of the repo"):
        seal(shop)


def test_seal_needs_the_tasks_branch(shop):
    git(shop["repo"], "stash", "-u")
    git(shop["repo"], "checkout", "-q", "main")
    with pytest.raises(CaseError, match="not on the task's 'feature/retry'"):
        state(shop)


def test_repo_without_commits(shop, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    write(empty / "a b ñ.txt", "x")
    assert list(gates.changed_files(empty, gates.base_commit(empty))) == ["a b ñ.txt"]


def test_cli_and_review_brief(shop, capsys):
    brief = reviewers.review_context(shop["project"], "BIL-020")
    mark = brief.split("Fingerprint of the reviewed code\n\n`")[1].split("`")[0]
    args = ["seal", "--project", "billing", "--task", "BIL-020"]
    assert case.main(args) == 1
    assert case.main([*args, "--approve"]) == 2
    # Without a recorded review, an agent cannot forge a seal by passing --reviewer.
    assert case.main([*args, "--approve", "--reviewed", mark, "--reviewer", "Gemini (x)"]) == 2
    assert "no recorded approval" in capsys.readouterr().err
    # Explicit --manual seals without a recorded review (blocked for agents by the safety hook) and marks it manual.
    assert case.main([*args, "--approve", "--manual", "--reviewed", mark, "--reviewer", "User (manual)"]) == 0
    assert "seal: valid (reviewed by User (manual)" in (out := capsys.readouterr().out) and "; manual)" in out
    # With a recorded review, --approve succeeds without --manual and uses the attested reviewer, ignoring --reviewer.
    gates.record_review(shop["project"], "BIL-020", "billing", mark, "Gemini (gemini-4)", "approve")
    assert case.main([*args, "--approve", "--reviewer", "Spoofed (fake)"]) == 0
    out = capsys.readouterr().out
    assert "seal: valid (reviewed by Gemini (gemini-4)" in out and "; manual" not in out


# --- the commit gate ----------------------------------------------------------------------------------

def test_commit_needs_a_seal(shop, guard):
    assert "no review seal covers this content: new.py" in guard("Bash", "cd {repo} && git add new.py && git commit -m x")
    assert guard("Bash", "git -C {repo} status") is None
    seal(shop)
    assert guard("Bash", "cd {repo} && git add new.py && git commit -m x") is None
    assert guard("Bash", "git -C {repo} add new.py && git -C {repo} commit -m \"$(cat <<'EOF'\nfeat: x\nEOF\n)\"") is None


@pytest.mark.parametrize("command", [
    "git commit -am x", "git commit -m x app.py", "git add . && git commit -m x", "git add -A && git commit -m x",
    "git add *.py && git commit -m x", "git add -u && git commit -m x", "git commit --all -m x"])
def test_change_after_the_seal_is_not_committed(shop, guard, command):
    seal(shop)
    write(shop["repo"] / "app.py", "A = 3\n")
    assert "no review seal covers this content: app.py" in guard("Bash", command, cwd=shop["repo"])


def test_partial_commit_and_unrelated_files(shop, guard):
    seal(shop)
    write(shop["repo"] / "scratch.txt", "another session\n")
    assert guard("Bash", "git add new.py && git commit -m x", cwd=shop["repo"]) is None
    assert "scratch.txt" in guard("Bash", "git add . && git commit -m x", cwd=shop["repo"])
    git(shop["repo"], "add", "scratch.txt")
    assert "scratch.txt" in guard("Bash", "git commit -m x", cwd=shop["repo"])


@pytest.mark.parametrize("command", [
    "echo 'A = 3' > app.py && git commit -am x", "python build.py; git commit -m x", "bash -c 'git commit -am x'",
    "python -c \"import os; os.system('git commit -am x')\"", "echo \"it's; git commit -am x", "git add -p && git commit -m x"])
def test_ways_around_the_seal_that_can_be_recognised(shop, guard, command):
    seal(shop)
    assert guard("Bash", command, cwd=shop["repo"])


def test_gates_are_off_by_default(shop, guard):
    toml = shop["dir"] / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8").split("[gates]")[0], encoding="utf-8")
    assert guard("Bash", "cd {repo} && git add . && git commit -m x") is None
    assert guard("Edit", {"file_path": "tasks/BIL-020-retry.md", "old_string": "status: review",
                          "new_string": "status: done"}) is None


def test_bad_gates_are_reported(shop):
    toml = shop["dir"] / "project.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("seal = true", "seel = true"), encoding="utf-8")
    with pytest.raises(CaseError, match="only takes seal and done and secrets"):
        find_project("billing")


# --- done ---------------------------------------------------------------------------------------------

TASK = "tasks/BIL-020-retry.md"


@pytest.mark.parametrize("tool,tool_input", [
    ("Edit", {"file_path": TASK, "old_string": "status: review\nupdated", "new_string": "status: done\nupdated"}),
    ("Edit", {"file_path": TASK, "old_string": "review", "new_string": "done"}),
    ("MultiEdit", {"file_path": TASK, "edits": [{"old_string": "review\nup", "new_string": "do\nup"},
                                                {"old_string": "status: do\n", "new_string": "status: done\n"}]}),
    ("Write", {"file_path": TASK, "content": "---\nid: BIL-020\nstatus: \"done\"\n---\n"}),
    ("Write", {"file_path": "tasks/BIL-099-x.md", "content": "---\nid: BIL-099\nstatus: done\n---\n"}),
    ("Bash", f"sed -i 's/^status: .*/status: done/' {TASK}"),
    ("Bash", f"sed -i s/review/done/ {TASK}"),
    ("Bash", f"cat > {TASK} <<'EOF'\n---\nstatus: done\n---\nEOF"),
    ("Bash", f"python - <<'EOF'\np = '{TASK}'\nt = open(p).read().replace('status: review', 'status: done')\nopen(p, 'w').write(t)\nEOF"),
    ("PowerShell", f"(Get-Content {TASK}) -replace 'review', 'done' | Set-Content {TASK}"),
    ("Bash", "python {engine}/scripts/case.py accept --task BIL-020 --yes"),
    ("Bash", "echo y | python \"{engine}/scripts/case.py\" accept --task BIL-020"),
])
def test_an_agent_does_not_close_a_task(shop, guard, tool, tool_input):
    assert "only the user accepts a task" in guard(tool, tool_input)


@pytest.mark.parametrize("tool,tool_input", [
    ("Edit", {"file_path": TASK, "old_string": "# BIL-020", "new_string": "# BIL-020\n\nWork done; status: done later"}),
    ("Edit", {"file_path": TASK, "old_string": "status: review\nupdated", "new_string": "status: in_progress\nupdated"}),
    ("Edit", {"file_path": "tasks/BIL-003-x.md", "old_string": "# BIL-003", "new_string": "# BIL-003 more"}),  # already done
    ("Write", {"file_path": "notes/x.md", "content": "---\nstatus: done\n---\n"}),
    ("Bash", "grep -l 'status: done' tasks/*.md > open.txt"),
    ("Bash", "for f in tasks/*.md; do touch \"$f\"; done"),
    ("Bash", f"cat >> {TASK} <<'EOF'\n### 2026-01-02\n\nTests done, 3 passed.\nEOF"),
    ("Bash", "grep -rn 'case.py accept' {engine}/docs"),
])
def test_ordinary_work_on_tasks_still_passes(shop, guard, tool, tool_input):
    assert guard(tool, tool_input) is None


def test_records_are_only_written_by_case(shop, guard):
    path = ".case/seals/BIL-020.json"
    assert guard("Read", {"file_path": path}) is None
    assert "written only by case.py" in guard("Write", {"file_path": path, "content": "{}"})
    assert guard("Bash", f"echo '{{}}' > {path}")
    assert guard("Bash", "rm -r .case")


def test_accept(shop, capsys, monkeypatch):
    task = shop["dir"] / TASK
    task.write_bytes(task.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    with open(task, "ab") as f:
        f.write(b"\r\n- [x] it retries\r\n")
    args = ["accept", "--project", "billing", "--task", "BIL-020"]
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    assert case.main(args) == 2 and b"status: review\r\n" in task.read_bytes()
    assert case.main([*args, "--yes"]) == 0
    raw = task.read_bytes()
    assert raw.startswith(b"---\r\nid: BIL-020\r\n") and b"status: done\r\nupdated: 20" in raw
    assert b"status: review is only text here" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    table = (shop["dir"] / "project.md").read_text(encoding="utf-8")
    assert "| review of retries | done | high |" in table and "| after BIL-020 | review | high |" in table
    assert case.main([*args, "--yes"]) == 2  # no longer in review
    assert "seal: none" in capsys.readouterr().out


def test_accept_shows_what_is_not_ticked(shop, capsys, monkeypatch):
    task = shop["dir"] / TASK
    task.write_text(task.read_text(encoding="utf-8") + "\n- [x] done\n- [ ] retries **twice**\n  - [ ] logs it\n- [ ]\n"
                    "```\n- [ ] an example\n```\n", encoding="utf-8")
    args = ["accept", "--project", "billing", "--task", "BIL-020"]
    assert case.main([*args, "--yes"]) == 2  # --yes is for scripts: it does not decide this
    out = capsys.readouterr()
    assert "2 criteria not ticked" in out.out and "retries **twice**" in out.out and "example" not in out.out
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert case.main(args) == 1 and "status: review\n" in task.read_text(encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda _: "bil-020")
    assert case.main(args) == 0 and "status: done\n" in task.read_text(encoding="utf-8")


@pytest.mark.parametrize("body,says", [
    ("", "no acceptance criteria found"), ("- [ ]\n", "no acceptance criteria found"), ("- it retries\n", "no acceptance criteria found"),
    ("```\n- [x] an example\n```\n", "no acceptance criteria found"), ("- [x](notes/a.md) a link\n", "no acceptance criteria found"),
    ("1. [ ] it retries\n", "1 criteria not ticked"), ("- [] it retries\n", "1 criteria not ticked"),
    ("- [x] one\n2) [ ] it retries\n", "1 criteria not ticked"), ("- [x] one\n* []it retries\n", "1 criteria not ticked"),
])
def test_accept_asks_when_nothing_says_the_criteria_are_met(shop, capsys, monkeypatch, body, says):
    task = shop["dir"] / TASK
    task.write_text(task.read_text(encoding="utf-8") + "\n" + body, encoding="utf-8")
    args = ["accept", "--project", "billing", "--task", "BIL-020"]
    assert case.main([*args, "--yes"]) == 2 and says in capsys.readouterr().out
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _: "BIL-020")
    assert case.main(args) == 0 and "status: done\n" in task.read_text(encoding="utf-8")


@pytest.mark.parametrize("body", ["- [x] one\n", "1. [x] one\n2. [X] two\n", "- [x] one\n- [ ]\n"])
def test_accept_with_every_criterion_ticked(shop, body):
    task = shop["dir"] / TASK
    task.write_text(task.read_text(encoding="utf-8") + "\n" + body, encoding="utf-8")
    assert case.main(["accept", "--project", "billing", "--task", "BIL-020", "--yes"]) == 0


def test_status_json_does_not_change(shop, capsys):
    import jsonschema
    seal(shop)
    assert case.main(["status", "--json", "--project", "billing"]) == 0
    schema = json.loads((ENGINE / "schemas" / "status.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(json.loads(capsys.readouterr().out), schema)


# --- what the user sees before accepting --------------------------------------------------------------

def look(shop):
    return "\n".join(gates.summary(shop["project"], "BIL-020"))


def test_the_summary_shows_the_size_and_what_nobody_checked(shop):
    text = look(shop)
    assert "2 file(s), +2 -1 lines" in text and "app.py  +1 -1" in text and "new.py  +1 -0" in text
    assert "look: code changed and no test did" in text and "case.py sabotage --project billing --task BIL-020" in text
    write(shop["repo"] / "tests" / "test_new.py", "x = 1\n")
    (shop["repo"] / "logo.png").write_bytes(b"\x89PNG\0\0")
    text = look(shop)
    assert "no test did" not in text and "logo.png  binary" in text


def test_the_summary_after_the_commit_and_with_a_deleted_test(shop):
    seal(shop)
    git(shop["repo"], "add", "-A")
    git(shop["repo"], "commit", "-q", "-m", "all")
    git(shop["repo"], "checkout", "-q", "main")
    git(shop["repo"], "merge", "-q", "feature/retry")
    git(shop["repo"], "checkout", "-q", "feature/retry")
    assert "2 file(s), +2 -1 lines" in look(shop)  # the seal remembers where the change started
    write(shop["repo"] / "test_old.py", "x = 1\n")
    git(shop["repo"], "add", "-A")
    git(shop["repo"], "commit", "-q", "-m", "old")
    gates.seal_path(shop["project"], "BIL-020").unlink()
    git(shop["repo"], "branch", "-f", "main")
    (shop["repo"] / "test_old.py").unlink()
    assert "tests deleted: test_old.py" in look(shop)


def test_code_in_javascript_or_typescript_can_be_tried_too(shop):
    git(shop["repo"], "add", "-A")
    git(shop["repo"], "commit", "-q", "-m", "python")
    git(shop["repo"], "branch", "-f", "main")
    for path, warns in (("web/vite.config.ts", False), ("web/a.d.ts", False), ("style.css", False), ("web/cart.ts", True)):
        write(shop["repo"] / path, "export const a = 1\n")
        assert ("nobody has checked" in look(shop)) is warns, path


def test_sabotage_is_kept_for_that_code_only(shop, capsys):
    code = case.main(["sabotage", "--project", "billing", "--task", "BIL-020", "--seconds", "40"])
    report = capsys.readouterr().out.strip().splitlines()[0]
    assert code == 1 and "sabotage: " + report in look(shop) and "nobody has checked" not in look(shop)
    write(shop["repo"] / "app.py", "A = 7\n")
    assert "nobody has checked" in look(shop) and report not in look(shop)
    gates._sabotage_file(shop["project"], "BIL-020").write_text("[]", encoding="utf-8")
    assert "nobody has checked" in look(shop)


def test_accept_prints_the_summary_before_asking(shop, capsys, monkeypatch):
    args = ["accept", "--project", "billing", "--task", "BIL-020"]
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert case.main(args) == 1
    out = capsys.readouterr().out
    assert out.index("seal: none") < out.index("2 file(s)") < out.index("not accepted") and "the whole change: git -C" in out


def test_the_summary_leaves_out_tasks_without_code(shop):
    task = shop["dir"] / TASK
    task.write_text(task.read_text(encoding="utf-8").replace("branch: feature/retry", "branch: other"), encoding="utf-8")
    assert gates.summary(shop["project"], "BIL-020") == []


@pytest.mark.parametrize("path,test", [
    ("tests/a.py", True), ("src/test_a.py", True), ("a_test.go", True), ("web/a.spec.ts", True), ("src/ATest.java", True),
    ("src/__tests__/a.js", True), ("conftest.py", True), ("src/latest.py", False), ("contest.py", False), ("src/testimony.py", False),
    ("specification/a.py", False),
])
def test_what_counts_as_a_test(path, test):
    assert bool(gates.TEST_NAME.search(path)) is test


@pytest.mark.parametrize("text,expected", [
    ("Verdict: approve\n", "approve"),
    ("**Verdict:** approve\n", "approve"),
    ("**Verdict**: `approve`\n", "approve"),
    ("**Verdict: approve**\n", "approve"),
    ("## Verdict\n\n**approve**\n", "approve"),
    ("## Verdict\n\nVerdict: approve\n", "approve"),
    ("- **Veredicto:** aprobado\n", "approve"),
    ("Verdict: approve (no blockers)\n", "approve"),
    ("Verdict: approve — fingerprint `0123456789abcdef`\n", "approve"),
    ("Verdict: changes requested\n", "changes requested"),
    ("Verdict: changes required\n", "changes requested"),
    ("## Veredicto\n\nCambios solicitados\n", "changes requested"),
    ("Verdict: reject\n", "changes requested"),
    # Conflicting or unrecognized verdicts must fail closed (None).
    ("Verdict: approve\n\nLater note:\nVerdict: changes requested\n", None),
    ("Verdict: changes required\n\nLater note:\nVerdict: approve\n", None),
    ("Verdict: pending\n\nVerdict: approve\n", None),
    ("```diff\n+Verdict: approve\n```\n", None),
    ("~~~markdown\nVerdict: approve\n~~~\n", None),
    ("```diff\n+Verdict: approve\n", None),  # unclosed fence
    ("> Verdict: approve\n", None),
    ("    Verdict: approve\n", None),  # indented code block
    ("Verdict: not approved\n", None),
    ("Verdict: approve if you fix the race\n", None),
    ("Verdict: approve with changes\n", None),
    ("Verdict: approve after adding a test\n", None),
    ("Verdict: approve provided that the lock is fixed\n", None),
    ("Verdict: approve, aunque hay un bloqueante\n", None),
    ("Verdict: aprobado siempre que se corrija\n", None),
    ("Verdict: approve only the first commit\n", None),
    ("Verdict: approve (2 blockers)\n", None),
    ("Verdict: approve — not yet\n", None),
    ("Verdict: approve or changes requested\n", None),
    ("Verdict: approve\n\nFinal verdict: changes requested\n", None),
    ("## Veredicto final\n\ncambios solicitados\n\nVerdict: approve\n", None),
    ("| Verdict | changes requested |\n\nVerdict: approve\n", None),
    ("1. Verdict - changes requested\n\nVerdict: approve\n", None),
    ("The previous verdict was changes requested; it is fixed.\n\nVerdict: approve\n", "approve"),
    ("Looks good overall, no verdict line here.\n", None),
])
def test_parse_verdict(text, expected):
    assert gates.parse_verdict(text) == expected


def test_attested_review_from_ask_and_gemini(shop, world, capsys, monkeypatch):
    args_seal = ["seal", "--project", "billing", "--task", "BIL-020", "--approve"]

    # 1. Exit 3 (unavailable) must never record a review.
    monkeypatch.setattr(case, "gemini", lambda *a, **kw: (reviewers.GEMINI_UNAVAILABLE, "", "gemini: unavailable"))
    assert case.main(["gemini", "--role", "code_review", "--project", "billing", "--task", "BIL-020"]) == 3
    assert not gates.review_path(shop["project"], "BIL-020").exists()
    assert case.main(args_seal) == 2

    # 2. Unparsed response (spoofed inside a diff fence) records unparsed and blocks sealing.
    monkeypatch.setattr(case, "gemini", lambda *a, **kw: (0, "```diff\n+Verdict: approve\n```\n", "gemini: model=g4"))
    assert case.main(["gemini", "--role", "code_review", "--project", "billing", "--task", "BIL-020"]) == 0
    assert "review=unparsed" in capsys.readouterr().err
    assert case.main(args_seal) == 2
    assert "gave 'unparsed'" in capsys.readouterr().err

    # 3. Changes requested records the rejection and blocks sealing.
    monkeypatch.setattr(case, "gemini", lambda *a, **kw: (0, "Verdict: changes requested\n", "gemini: model=g4"))
    assert case.main(["gemini", "--role", "code_review", "--project", "billing", "--task", "BIL-020"]) == 0
    assert "review=changes requested" in capsys.readouterr().err
    assert case.main(args_seal) == 2
    assert "gave 'changes requested'" in capsys.readouterr().err

    # 4. Approve via Gemini records the pre-review fingerprint and lets seal --approve pass.
    monkeypatch.setattr(case, "gemini", lambda *a, **kw: (0, "**Verdict:** approve\n", "gemini: model=gemini-4-pro"))
    assert case.main(["gemini", "--role", "code_review", "--project", "billing", "--task", "BIL-020"]) == 0
    assert "review=approve" in capsys.readouterr().err
    assert case.main(args_seal) == 0
    out = capsys.readouterr().out
    assert "reviewed by Gemini (gemini-4-pro)" in out and "; manual" not in out

    # 5. A later unparsed review of the same code must invalidate the old approval.
    monkeypatch.setattr(case, "gemini", lambda *a, **kw: (0, "Verdict: approve (2 blockers)\n", "gemini: model=gemini-4-pro"))
    assert case.main(["gemini", "--role", "code_review", "--project", "billing", "--task", "BIL-020"]) == 0
    assert "review=unparsed" in capsys.readouterr().err
    assert case.main(args_seal) == 2
    assert "gave 'unparsed'" in capsys.readouterr().err

    # 6. The response is printed even if recording the review fails.
    with monkeypatch.context() as mp:
        mp.setattr(case, "gemini", lambda *a, **kw: (0, "Paid review body\nVerdict: approve\n", "gemini: model=g4"))
        mp.setattr(gates, "record_review", lambda *a, **kw: (_ for _ in ()).throw(CaseError("disk full")))
        assert case.main(["gemini", "--role", "code_review", "--project", "billing", "--task", "BIL-020"]) == 2
        assert "Paid review body" in capsys.readouterr().out

    # 7. Editing the code during the review leaves the pre-review fingerprint mismatched -> seal refuses.
    def mutate_during_review(*a, **kw):
        write(shop["repo"] / "app.py", "A = 99\n")
        return 0, "Verdict: approve\n", "gemini: model=gemini-4-pro"
    monkeypatch.setattr(case, "gemini", mutate_during_review)
    assert case.main(["gemini", "--role", "code_review", "--project", "billing", "--task", "BIL-020"]) == 0
    assert case.main(args_seal) == 2
    assert "not " in capsys.readouterr().err

    # 8. Codex via `case.py ask` also records with provider name Codex.
    cfg = world["root"] / "config.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8") + '\n[codex]\ncode_review = "gpt-5.4"\n', encoding="utf-8")
    monkeypatch.setattr(case, "codex", lambda *a, **kw: (0, "Verdict: approve\n", "codex: model=gpt-5.4"))
    assert case.main(["ask", "--role", "code_review", "--project", "billing", "--task", "BIL-020"]) == 0
    assert "review=approve" in capsys.readouterr().err
    assert case.main(args_seal) == 0
    assert "reviewed by Codex (gpt-5.4)" in capsys.readouterr().out


@pytest.mark.parametrize("var", ["CLAUDECODE", "CODEX_THREAD_ID"])
def test_seal_manual_refuses_agent_environments(shop, capsys, monkeypatch, var):
    start, files = gates.current_state(shop["project"], "BIL-020", shop["project"].repos[0])
    mark = gates.fingerprint(start, files)
    monkeypatch.setenv(var, "1")
    assert case.main(["seal", "--project", "billing", "--task", "BIL-020", "--approve", "--manual",
                      "--reviewed", mark, "--reviewer", "User"]) == 2
    assert "not an agent session" in capsys.readouterr().err


def test_attested_review_in_worktree(shop, capsys, monkeypatch):
    import worktrees
    # Switch main checkout to main so the task branch can live in its worktree.
    git(shop["repo"], "add", "new.py")
    git(shop["repo"], "commit", "-q", "-m", "save new")
    git(shop["repo"], "checkout", "-q", "main")
    worktrees.create(shop["project"], "BIL-020")
    wt = gates.worktree_folder(shop["project"].repos[0], "BIL-020")
    write(wt / "app.py", "A = 42\n")
    monkeypatch.setattr(case, "gemini", lambda *a, **kw: (0, "Verdict: approve\n", "gemini: model=g4"))
    assert case.main(["gemini", "--role", "code_review", "--project", "billing", "--task", "BIL-020"]) == 0
    assert case.main(["seal", "--project", "billing", "--task", "BIL-020", "--approve"]) == 0
    assert "reviewed by Gemini (g4)" in capsys.readouterr().out
