"""`case.py demo`: the checks of CASE on a made-up project, in a temporary folder that is deleted at the end.

It calls the real hook and the real commands and prints what they answer. It uses no model, needs neither Claude Code
nor a config.toml, and touches no project or setting of the user. Commands for the hook are never executed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

from case_core import ENGINE, CaseError

BEFORE = "def fee(amount):\n    return 5\n"
AFTER = "def fee(amount):\n    if amount > 100:\n        return 0\n    return 5\n"
WEAK_TEST = "from fees import fee\n\nassert fee(50) == 5\nassert fee(200) == 0\n"
LIMIT_TEST = "assert fee(100) == 5\nassert fee(101) == 0\n"
TASK = """---
id: SHOP-001
title: "Free delivery above 100"
template: task-v3
status: review
priority: medium
agent: developer
created: 2026-01-15
updated: 2026-01-15
repo: shop
branch: free-delivery
pr: ""
depends_on: []
---

# SHOP-001 — Free delivery above 100
"""


class Demo:
    def __init__(self, folder: Path, pause: float):
        self.folder, self.pause = folder, pause
        self.repo, self.project = folder / "repos" / "shop", folder / "vault" / "projects" / "shop"
        self.gap = ""  # a blank line between an answer and the next explanation
        self.color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
        python = Path(sys.executable)
        self.python = python.name.removesuffix(".exe")
        for sub in ("tmp", "hub", "vault/projects"):
            (folder / sub).mkdir(parents=True)
        (folder / "config.toml").write_text(
            '[[vaults]]\nid = "demo"\nname = "Demo"\npath = "vault"\n\n[hub]\npath = "hub"\n', encoding="utf-8")
        tmp = str(folder / "tmp")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("CASE_", "GIT_")) and k not in ("CLAUDECODE", "CODEX_THREAD_ID")}
        self.env |= {"CASE_CONFIG": str(folder / "config.toml"), "TEMP": tmp, "TMP": tmp, "TMPDIR": tmp,
                     "PATH": str(python.parent) + os.pathsep + os.environ.get("PATH", ""),
                     "PYTHONIOENCODING": "utf-8", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}

    # --- output ---------------------------------------------------------------------------------------

    def paint(self, text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def title(self, text: str) -> None:
        print("\n" + self.paint(text, "1;36"), flush=True)
        self.gap = ""

    def say(self, text: str) -> None:
        print(self.gap + textwrap.fill(text, 100), flush=True)

    def show(self, command: str, answer: str, good: bool) -> None:
        """A command and its answer, without the path of the temporary folder."""
        for path in (self.folder, self.folder.as_posix()):
            answer = answer.replace(str(path), "<demo>")
        print(self.paint(f"\n  $ {command}", "1"), flush=True)
        for line in answer.strip().splitlines():
            body = textwrap.fill(line, 96, subsequent_indent="  ") if len(line) > 96 else line
            print(textwrap.indent(self.paint(body, "32" if good else "31"), "  "), flush=True)
        self.gap = "\n"
        time.sleep(self.pause)

    # --- the real tools -------------------------------------------------------------------------------

    def run(self, args: list[str], cwd: Path, stdin: str | None = None, **env: str) -> tuple[int, str]:
        res = subprocess.run(args, cwd=cwd, env={**self.env, **env}, input=stdin, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=120)
        return res.returncode, (res.stdout + res.stderr).strip()

    def expect(self, wanted: int, result: tuple[int, str], text: str = "") -> str:
        code, answer = result
        if code != wanted or text not in answer:
            raise CaseError(f"the demo did not go as expected (exit {code}): {answer[:500]}")
        return answer

    def git(self, *args: str) -> None:
        self.expect(0, self.run(["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.com", *args], self.repo))

    def case(self, wanted: int, *args: str, text: str = "") -> str:
        return self.expect(wanted, self.run([sys.executable, str(ENGINE / "scripts" / "case.py"), *args], self.project.parent),
                           text)

    def hook(self, command: str, text: str = "", cwd: Path | None = None) -> None:
        """Hand a command to the safety hook, as Claude Code does before running it. `text`: why it must refuse."""
        call = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd or self.project)})
        result = self.run([sys.executable, str(ENGINE / "hooks" / "case_guard.py")], self.project, call, CASE_PROJECT="shop")
        answer = self.expect(2 if text else 0, result, text)
        self.show(command, answer or "allowed", good=not text)

    # --- the story ------------------------------------------------------------------------------------

    def prepare(self) -> None:
        self.repo.mkdir(parents=True)
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.write("fees.py", BEFORE)
        self.write("test_fees.py", "from fees import fee\n\nassert fee(50) == 5\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "feat: delivery fee")
        self.git("checkout", "-q", "-b", "free-delivery")
        self.write("fees.py", AFTER)
        self.write("test_fees.py", WEAK_TEST)
        for slug, prefix in (("shop", "SHOP"), ("billing", "BIL")):
            self.case(0, "project", "new", slug, "--vault", "demo", "--name", slug.title(), "--prefix", prefix)
        with open(self.project / "project.toml", "a", encoding="utf-8") as f:
            f.write('\n[[repos]]\nname = "shop"\npath = "../../../repos/shop"\n'
                    f'test_command = "{self.python} test_fees.py"\n\n[gates]\nseal = true\ndone = true\n')
        (self.project / "tasks" / "SHOP-001-free-delivery.md").write_text(TASK, encoding="utf-8")

    def write(self, name: str, text: str) -> None:
        (self.repo / name).write_text(text, encoding="utf-8", newline="\n")

    def part_hook(self) -> None:
        self.title("1. The hook stops a command before it runs")
        self.say("An agent works on the project 'shop'. These commands are only handed to the hook; none is executed.")
        self.hook("git push --force", "force push")
        self.hook("cat ../billing/project.md", "reaches outside project 'shop'")
        self.say("Text that only mentions a dangerous command is not a problem:")
        self.hook("grep -rn 'git push --force' notes.md")

    def part_sabotage(self) -> None:
        self.title("2. The tests are green. Do they notice a mistake?")
        self.say("The task SHOP-001 makes delivery free above 100. Its tests pass. CASE puts small faults in a copy of "
                 "the changed lines and runs the tests again.")
        command = ["sabotage", "--project", "shop", "--task", "SHOP-001"]
        self.show("case.py sabotage --task SHOP-001", self.case(1, *command, text="`>` → `>=`"), good=False)
        self.say("Nobody tests the limit itself. Two more checks, for 100 and 101:")
        self.write("test_fees.py", WEAK_TEST + LIMIT_TEST)
        self.show("case.py sabotage --task SHOP-001", self.case(0, *command, text=" 0 not"), good=True)

    def part_seal(self) -> None:
        self.title("3. A review is valid only for the code that was reviewed")
        command = ["seal", "--project", "shop", "--task", "SHOP-001"]
        mark = re.search(r"fingerprint: (\w+)", self.case(1, *command, text="seal: none")).group(1)
        self.say("The demo plays the reviewer and approves the change (no model has read it).")
        answer = self.case(0, *command, "--approve", "--manual", "--reviewed", mark, "--reviewer", "demo", text="seal: valid")
        self.show(f"case.py seal --task SHOP-001 --approve --manual --reviewed {mark} --reviewer demo", answer, good=True)
        self.say("Afterwards, someone changes one line: the limit goes from 100 to 10.")
        self.write("fees.py", AFTER.replace("100", "10"))
        self.show("case.py seal --task SHOP-001", self.case(1, *command, text="EXPIRED"), good=False)
        self.say("This project asks for a seal, so the hook refuses the commit:")
        self.hook("git commit -am 'feat: free delivery'", "no review seal covers this content: fees.py", cwd=self.repo)

    def tell(self) -> None:
        print(self.paint("CASE demo", "1") + ": a made-up project in a temporary folder. No model, no cost.", flush=True)
        self.prepare()
        self.part_hook()
        self.part_sabotage()
        self.part_seal()


def remove(folder: Path) -> None:
    def retry(function, path, _):  # git leaves read-only files, which Windows does not delete
        os.chmod(path, stat.S_IWRITE)
        function(path)
    shutil.rmtree(folder, onerror=retry)


def run_demo(pause: float = 0, keep: bool = False) -> int:
    if not shutil.which("git"):
        raise CaseError("the demo needs git")
    folder = Path(tempfile.mkdtemp(prefix="case-demo-")).resolve()
    try:
        Demo(folder, pause).tell()
    finally:
        if keep:
            print(f"\nKept in {folder}")
        else:
            remove(folder)
    if not keep:
        print("\nThe temporary folder has been deleted.")
    print("What these checks do not prove: docs/verification.md and docs/safety-hook.md")
    return 0
