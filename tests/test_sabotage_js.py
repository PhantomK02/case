"""Sabotage in JavaScript and TypeScript, with what Node brings: no package is installed. Skipped without `node`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest
import sabotage
from case_core import Repo
from conftest import write
from test_gates import git, make_repo

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="needs node")

FEE = """export function fee(amount, paid) {
  // ñ < >: a comment is not code
  if (amount > 100 && !paid) {
    return amount * 2
  }
  return 0
}
"""
GOOD = """import assert from 'node:assert'
import { fee } from '../src/fee.mjs'
for (const [a, p, e] of [[100, false, 0], [101, false, 202], [102, false, 204], [200, true, 0]]) assert.strictEqual(fee(a, p), e)
"""


def strips_types():
    out = subprocess.run([NODE, "-p", "typeof require('module').stripTypeScriptTypes"], capture_output=True, text=True)
    return "function" in out.stdout


def repo_with(tmp_path, files, command="node test/check.mjs"):
    path = make_repo(tmp_path / "shop", {"package.json": "{}\n", ".gitignore": "node_modules/\n"})
    git(path, "checkout", "-q", "-b", "work")
    for name, text in files.items():
        write(path / name, text)
    return Repo("shop", path, test_command=command, base="main")


def found(tmp_path, name, code, lines=None):
    raw = write(tmp_path / name, code).read_bytes()
    groups, unread = sabotage.js_faults(tmp_path, {name: lines}, 30)
    return [(f.line, raw[f.start:f.end].decode(), f.new.decode()) for g in groups for f in g], unread


def test_weak_tests_are_exposed(tmp_path):
    weak = GOOD.replace("[100, false, 0], ", "")
    code, text = sabotage.sabotage(repo_with(tmp_path, {"src/fee.mjs": FEE, "test/check.mjs": weak}))
    assert code == 1 and "src/fee.mjs:3: `>` → `>=`, in: if (amount > 100 && !paid) {" in text
    assert "`&&`" not in text  # that one was noticed


def test_good_tests_notice_every_fault(tmp_path):
    code, text = sabotage.sabotage(repo_with(tmp_path, {"src/fee.mjs": FEE, "test/check.mjs": GOOD}))
    assert code == 0, text


def test_code_the_tests_never_load_is_said_apart(tmp_path):
    code, text = sabotage.sabotage(repo_with(tmp_path, {"src/fee.mjs": FEE, "test/check.mjs": "1\n"}))
    assert code == 1 and "never load" in text and "src/fee.mjs" in text


def test_the_faults(tmp_path):
    faults, _ = found(tmp_path, "a.mjs", FEE)
    assert faults == [
        (3, "amount > 100 && !paid", "!(amount > 100 && !paid)"), (3, ">", ">="), (3, "100", "101"), (3, "&&", "||"),
        (3, "!paid", "(paid)"), (4, "amount * 2", "undefined"), (4, "*", "+"), (4, "2", "3"), (6, "0", "1"), (6, "0", "undefined")]
    assert found(tmp_path, "a.mjs", FEE, {6})[0] == [(6, "0", "1"), (6, "0", "undefined")]


@pytest.mark.parametrize("code,expected", [
    ("const f = (n) => ({ n })\n", [("{ n }", "undefined")]),  # it stays between its parentheses
    ("save(x)\nconsole.log(x)\n", [("save(x)", "void 0")]),
    ("export const t = `a` + b + 'c'\n", []),  # joining text is not a sum
    ("const re = /a < b && c/; const s = '1 < 2'\n", []),
    ("const y = a /* < */ < b\n", [("<", "<=")]),
    ("const y = a - +b\n", [("-", "+")]),
    ("const y = a -+b\n", []),  # `a ++b` is not valid code
])
def test_only_what_is_code_and_still_parses(tmp_path, code, expected):
    faults, unread = found(tmp_path, "a.mjs", code)
    assert [f[1:] for f in faults] == expected and not unread


def test_a_file_that_cannot_be_read_is_not_a_success(tmp_path):
    code, text = sabotage.sabotage(repo_with(tmp_path, {
        "src/fee.mjs": FEE, "src/broken.mjs": "const = 1\n", "test/check.mjs": GOOD}))
    assert code == 1 and "could not be read" in text and "src/broken.mjs: " in text


def test_tests_and_settings_are_not_altered():
    names = ["a.test.ts", "a.spec.jsx", "__tests__/a.js", "vite.config.ts", "types.d.ts", "tests/helper.js"]
    assert all(sabotage.is_test(n) for n in names)
    assert not any(sabotage.is_test(n) for n in ["src/a.ts", "src/contest.js", "src/config.ts"])


@pytest.mark.parametrize("command,expected", [
    ("npx vitest run", "npx vitest run --bail=1"), ("jest --ci", "jest --ci --bail=1"),
    ("npx jest --bail", "npx jest --bail"), ("npx jest && echo ok", "npx jest && echo ok"), ("npm test", "npm test")])
def test_runners_stop_at_the_first_failure(command, expected):
    assert sabotage.stop_at_first(command) == expected


def test_what_the_compiler_rejects_is_left_out(tmp_path):
    """A made-up compiler: it rejects `undefined`, as the real one does in a function that returns a number."""
    if not strips_types():
        pytest.skip("this node does not read TypeScript")
    typed = FEE.replace("amount, paid", "amount: number, paid: boolean")
    repo = repo_with(tmp_path, {"src/fee.ts": typed, "tsconfig.json": "{}\n",
                                "test/check.mjs": "import { stripTypeScriptTypes as s } from 'node:module'\nimport fs from 'node:fs'\n"
                                "await import('data:text/javascript,' + encodeURIComponent(s(fs.readFileSync('src/fee.ts', 'utf8'))))\n"})
    write(repo.path / "node_modules" / "typescript" / "lib" / "tsc.js",
          "const fs = require('fs')\nif (process.argv.includes('--listFilesOnly')) console.log('src/fee.ts')\n"
          "else process.exit(fs.readFileSync('src/fee.ts', 'utf8').includes('undefined') ? 2 : 0)\n")
    code, text = sabotage.sabotage(repo, limit=20)
    assert code == 1 and "2 more left out: the TypeScript compiler already rejects them" in text and "undefined" not in text
    (repo.path / "tsconfig.json").unlink()
    assert "could not be checked" in sabotage.sabotage(repo, limit=3)[1]


# --- node_modules ------------------------------------------------------------------------------------

def tree(folder):
    return sorted((p.relative_to(folder).as_posix(), p.read_bytes() if p.is_file() else b"") for p in folder.rglob("*"))


def test_the_copy_uses_node_modules_and_never_writes_in_it(tmp_path):
    repo = repo_with(tmp_path, {
        "src/fee.mjs": "import { twice } from '@lib/twice'\nexport const fee = (n) => twice(n + 1)\n",
        "test/check.mjs": "import fs from 'node:fs'\nimport assert from 'node:assert'\nimport { fee } from '../src/fee.mjs'\n"
                          "import plain from 'plain'\nfs.mkdirSync('node_modules/.cache', { recursive: true })\n"
                          "fs.writeFileSync('node_modules/.cache/x', '1')\nassert.strictEqual(fee(plain), 4)\n"})
    modules = repo.path / "node_modules"
    write(modules / "@lib" / "twice" / "package.json", '{"type": "module", "exports": "./i.js"}')
    write(modules / "@lib" / "twice" / "i.js", "export const twice = (n) => n * 2\n")
    write(modules / "plain" / "package.json", '{"main": "i.js"}')
    write(modules / "plain" / "i.js", "module.exports = 1\n")
    write(modules / ".cache" / "old", "mine")
    before = tree(modules)
    code, text = sabotage.sabotage(repo)
    assert code == 0, text
    assert tree(modules) == before


def test_a_package_of_the_repo_leads_to_the_copy(tmp_path):
    """In a monorepo the app imports its library through node_modules: the fault has to be in the one it loads."""
    repo = repo_with(tmp_path, {
        "packages/lib/package.json": '{"type": "module", "exports": "./i.js"}', "packages/lib/i.js": "export const f = (n) => n + 1\n",
        "test/check.mjs": "import assert from 'node:assert'\nimport { f } from 'lib'\nassert.strictEqual(f(1), 2)\n"})
    (repo.path / "node_modules").mkdir()
    sabotage._link(repo.path / "packages" / "lib", repo.path / "node_modules" / "lib")
    code, text = sabotage.sabotage(repo)
    assert code == 0, text
    assert (repo.path / "packages" / "lib" / "i.js").read_text(encoding="utf-8") == "export const f = (n) => n + 1\n"


def test_a_folder_inside_the_repo_uses_its_modules(tmp_path):
    """A task's own folder (case.py worktree) has no node_modules: node finds the ones of the repo, further up."""
    main = repo_with(tmp_path, {})
    write(main.path / "node_modules" / "plain" / "package.json", json.dumps({"main": "i.js"}))
    write(main.path / "node_modules" / "plain" / "i.js", "module.exports = 1\n")
    folder = main.path / ".claude" / "worktrees" / "SHOP-001"
    git(main.path, "worktree", "add", "-q", "-b", "other", str(folder), "main")
    write(folder / "src" / "fee.mjs", "import one from 'plain'\nexport const fee = (n) => n + one\n")
    write(folder / "test" / "check.mjs", "import assert from 'node:assert'\nimport { fee } from '../src/fee.mjs'\nassert.strictEqual(fee(1), 2)\n")
    code, text = sabotage.sabotage(Repo("shop", folder, test_command="node test/check.mjs", base="main"))
    assert code == 0, text


def test_cleaning_up_never_follows_a_link(tmp_path):
    mine = write(tmp_path / "real" / "keep.js", "x")
    copy = tmp_path / "copy"
    (copy / "node_modules").mkdir(parents=True)
    links = [copy / "node_modules" / name for name in ("a", "b")]
    for link in links:
        sabotage._link(mine.parent, link)
    sabotage.clean_up(copy, links[:1])  # even one that was not noted
    assert mine.is_file() and not os.path.lexists(copy)
