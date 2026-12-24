# Seals, sabotage and acceptance

Three checks about a task that need no model, only code. They work together, and each one is useful on its own.

```text
developer writes ──► sabotage: do the tests notice faults?
                 ──► review of one exact state of the code (its fingerprint)
                 ──► seal: that state, who reviewed it, the result of the tests
                 ──► commit: only if the content is the sealed one     [gates] seal
                 ──► accept: you, in your terminal                     [gates] done
```

`python scripts/case.py demo` shows sabotage, the seal and the commit gate on a made-up project.

## The review seal

A review is about the code as it was at that moment. The seal records that moment, so that a later change cannot pass
as reviewed.

```text
$ python scripts/case.py seal --project shop --task SHOP-012
SHOP-012 in 'shop': 3 changed file(s)
fingerprint: 4f1c0a9be27d6358
seal: none
```

When `case.py ask --role code_review --task SHOP-012` gets a clear `Verdict: approve` from the external reviewer
(Gemini or Codex), CASE itself records the verdict and the pre-review fingerprint in `.case/reviews/SHOP-012.json`.
`pm` then seals that attested approval:

```text
python scripts/case.py seal --project shop --task SHOP-012 --approve
```

Without a recorded external review, `seal --approve` refuses unless `--manual` is given, and the safety hook blocks
`--manual` for every agent: only you can run `casectl seal SHOP-012 --approve --manual --reviewed <fp> --reviewer "<who>"`
in your own terminal.

CASE refuses if the code is no longer the one reviewed, if the repo's `test_command` fails, or if running the tests
changes the repo. Otherwise it writes `.case/seals/SHOP-012.json` in the project folder. From then on
`case.py seal --task SHOP-012` answers `valid` (exit 0) or `EXPIRED` (exit 1) with the files that changed.

**What it covers.** Every file that differs from the base branch: committed, staged, unstaged and new. Files that git
ignores do not count. Git's own rules for line endings apply, so CRLF on disk and LF in the commit are the same.
Committing the sealed code does not expire the seal. The repo has to be on the task's branch. For a task with changes
in several repos, seal each one with `--repo`.

**What it does not prove.** That the review was good, or that the reviewer read everything. Recording the verdict from
`case.py ask` stops an agent from self-sealing by mistake, and the hook stops agents from editing `.case/` or passing
`--manual`, but a program run by an agent could still write a false record. It is a control against mistakes, not
against an attacker.

## Sabotage: do the tests notice?

Green tests may simply not look at the new code. `sabotage` puts small faults in the lines the task changed, one at a
time, and runs the tests after each. This is known as mutation testing; here it is limited to one task's change, so
that its result can be part of the review.

```text
$ python scripts/case.py sabotage --project shop --task SHOP-012
12 fault(s) tried of 31 possible in 'shop': 11 noticed by the tests, 1 not
The tests still pass with these faults:
  src/fees.py:42: `>` → `>=`, in: if amount > limit:
```

- It works on a temporary copy; your working tree is not written. The tests do run for real, so they do whatever they
  normally do outside the repo.
- When the command is `pytest`, it stops at the first failing test. If the suite is still too slow, `--tests "pytest
  tests/test_fees.py"` runs only a part; the report says so.
- Python, JavaScript and TypeScript (`.jsx` and `.tsx` too, not `.vue` or `.svelte`). It changes comparisons, conditions, `not`,
  `and`/`or`, arithmetic, numbers, `True`/`False`, returned values and calls. Test files are not altered.
- When the command is `jest` or `vitest`, it also stops at the first failing test. For `npm test` it does not know: give
  `--tests "npx vitest run"`.
- **JavaScript and TypeScript** need `node`. It installs nothing: it reads the code with a parser the repo already has (Babel,
  typescript-eslint, or the one in recent versions of Vite) or with the one inside Node, which does not read JSX.
  Files it cannot read are listed as not checked. The copy uses your `node_modules` through links, and what tools write
  in it, such as `.vite`, stays in the copy.
- A fault that the project's TypeScript compiler rejects is left out: nobody needs a test for it. If no
  `tsconfig` includes the file, or the project already has type errors, the report says that it could not check it.
- At most 12 faults and 90 seconds: `--max` and `--seconds` change it. The same code gives the same faults.
- Exit 0: every fault was noticed. Exit 1: some were not, or the tests never load a changed file. Exit 2: nothing
  could be proved, for example because the tests do not pass in a clean copy.
- The copy has no files that git ignores. Tests that need them fail there, and it says so. A test command that starts
  with a program in the repo, such as `.venv/bin/python`, does work.
- A fault nobody notices is a hint, not a verdict: some changes make no difference to the result.

## Hidden tests

An agent that sees every test can write code that only satisfies those tests, or weaken them. You can keep some apart:

1. Put them in `<vault>/holdout/<project>/<repo>/`. Write them yourself, or in a session outside the project.
2. Add the command under the repo in `project.toml`, with `{holdout}` where the folder goes:
   `holdout_command = "python -m pytest -q {holdout}"`

`case.py verify` runs them in the repo after the `test_command`, and there is no seal if they fail. The agent only reads
that they pass or fail. You see the details with `casectl holdout`, which the hook does not let agents run.

- The hook stops the project's sessions from reading or writing that folder. It is a guard rail: a program the agent
  writes could still open it. Hub sessions can read it, as everything in the vaults.
- Pass or fail is also information. An agent that tries again and again learns something from it.
- The temporary files of the run and the cache of pytest go inside `holdout/` and are deleted at the end, so that they leave
  no names where an agent can look. Other tools may leave some in the repo.

## Evaluations

For a repo with prompts, a model or retrieval, passing tests do not say whether the answers got worse. If the repo has an
evaluation, CASE can ask for it before a seal. Put this right under its `[[repos]]` in `project.toml` (TOML gives it to
the last repo above it):

```toml
[repos.eval]
command = "python evals/run.py"
paths = ["prompts/**", "rag/**", "evals/**"]  # a change here needs an evaluation; include the cases
min_score = 0.85
max_usd = 0.50   # it does not start if the estimate is higher
usd = 0.30       # optional: what the first run will cost
```

The command writes `{"score": 0.91, "cases": 40, "cost_usd": 0.31}` to the file named in `CASE_EVAL_OUT`.
`casectl evaluate SHOP-012` shows the estimate, asks, runs it and keeps the result. A change in `paths` is not sealed
without a result for that exact content that reaches `min_score`; a change elsewhere does not ask for a new one. Sealing
never starts an evaluation, and the safety hook does not let an agent start it, with `evaluate` or with the command as
written in `project.toml`. [`examples/support-triage`](../examples/support-triage) is a made-up repo to try it for free.

- **Noise.** With 40 cases and 90% right, chance alone moves the score by about 9 points. A minimum catches big drops only.
- **Cost.** CASE cannot stop a run halfway because of its cost: that limit belongs to your tool.
- **What it does not see:** a model or an index that changes outside `paths`, such as an environment variable or a
  dependency. It also trusts the numbers the command writes.

## Two tasks at once

A repo's folder is on one branch at a time. To work on another task without touching it, give that task its own folder:

```text
python scripts/case.py worktree SHOP-012 --branch feature/retries
```

It creates `<repo>/.claude/worktrees/SHOP-012` on the task's branch (`git worktree`), writes the branch in the task if it
named none, and says what is missing there because git does not keep it (`.env`, `node_modules`…). No file of the repo
changes: git ignores the folder through `.git/info/exclude`. From then on `verify`, `seal`, `sabotage`, `preflight` and
the review of that task look at that folder.

- `accept` removes the folder, and so does `worktree SHOP-012 --remove`. Never its branch, and not if it has changes without a commit,
  commits that are neither pushed nor in the base branch, or a file such as `.env` that is only there: it says which.
- A test command that starts with a program in the repo, such as `.venv/bin/python`, uses the one of the main folder. If your
  package is installed there in editable mode, the tests may load the code of the main folder instead of the task's.
- Both folders share ports, databases and services: two apps cannot run on the same port.

## Acceptance

```text
python scripts/case.py accept --project shop --task SHOP-012
```

It shows the task, its seal and the acceptance criteria that are not ticked, asks, and moves the task from `review` to `done` in its file and in the table of
`project.md`. With criteria not ticked, or with none written as a box (`- [x] …`), you have to type the task's ID to accept
it anyway, and `--yes`, which is for scripts, refuses. The safety hook does not let an agent run it. You can also edit the file yourself.

Before it asks, it says how big the change is and, after `look:`, what nobody has checked. It uses no model and gives no
verdict: it does not replace reading the change.

```text
'shop': 3 file(s), +48 -6 lines
  src/client.py  +31 -4
  look: code changed and no test did
  look: nobody has checked whether the tests notice a mistake in this code: case.py sabotage --project shop --task SHOP-012
the whole change: git -C "C:/repos/shop" diff 4f1c2ab9d0e7
```

`sabotage` keeps its last result for this, tied to the exact code. "No test did" only looks at file names.

## Ready and preflight

Two checks around the work of `developer`. Both only read, and use no model.

`case.py ready --task SHOP-012` says whether the task can be implemented: its repo and branch exist and are checked out,
the tasks it depends on are closed, it has acceptance criteria, and no `[TO DECIDE: …]` or template text is left. It does
not judge whether the spec is good.

`case.py preflight --task SHOP-012` runs before a commit. `STOP` lines are reasons not to commit; `look` lines need a
person or an agent to look.

```text
$ python scripts/case.py preflight --project shop --task SHOP-012
STOP src/client.py:14: GitHub token
look src/settings.py:3: password or key written in the code (check it)
look seal: none
SHOP-012: do not commit yet
```

It looks at the commit email, task IDs in the branch and in commits already made, secrets in the lines the task adds,
and the seal. It never prints the secret. `case.py secrets --commits 200` looks for them in past commits, where a deleted
secret still is. A line with `pragma: allowlist secret` is skipped: use it for made-up values in tests.

Only known formats are found (private keys; AWS, GitHub, GitLab, Atlassian, Google, Slack and `sk-` keys) plus likely
ones: a password in a URL or a literal given to a name such as `password`. Files over 1 MB and binaries are not read.

## History

The vault is not a git repo, so nothing keeps the old versions of tasks and notes. `history` does, if you turn it on:

```text
casectl history --on work                           # once, for a vault
casectl history --project shop                       # versions, with the files of each one
casectl history tasks/SHOP-012-x.md --restore --project shop
```

A version is saved at the end of each Claude Code turn that changed something, in a git store per project, outside the
vault and without a remote. `--restore` brings back the last version before the current one, or the one given with
`--at`, and saves the current state first. Only you can restore, and agents cannot read the store.

Files over 1 MB, secrets and code repos are left out. Antigravity does not save at the end of a turn: its changes go into
the next version, or use `--save`. `case.py check` says if the last version could not be saved.

It is kept in `case-history`, next to the vault, or in the folder given with `--folder`. It undoes mistakes. It does not
survive a broken disk, unless that folder is on another one.

## The gates

All are off until you turn them on in the project's `project.toml`, which only you can edit. They work from the next
call on; `case.py sync` then adds them to the rules the agents read.

```toml
[gates]
seal = true    # git commit needs a valid review seal
done = true    # only you move a task to done
secrets = true # agents do not open files that hold secrets, and no commit carries one
```

To have the new projects of a vault start with some of them, add `gates = ["seal"]` to its `[[vaults]]` in `config.toml`:
`case.py project new` writes them in the `project.toml`. Projects that already exist do not change.

**`seal`.** Before a `git commit` in one of the project's repos, the hook works out what would go in (what is staged,
plus what `git add`, `-a` or the paths in the same command would add) and compares it with the project's seals. One
seal has to cover all of it. New files you are not adding do not matter. Only `git add` and commands that just look
may share the command with the commit.

**`done`.** The hook refuses edits that turn a task into `done`, with the file tools or with commands it can recognise,
such as `sed -i`, a heredoc or inline Python.

**`secrets`.** The hook refuses to open `.env`, private keys and similar files with `Read`, `Grep` or a command that
shows, packs or sends their content (`base64`, `tar`, `curl -d @.env`…), and refuses a commit that would add a secret of a known format. Examples (`.env.example`) and files
under `tests/` or `fixtures/` are not affected. A program that reads its own `.env` works as always, and a search over
a whole folder can still show a line of one that git does not ignore. `cp .env.example .env` is allowed while there is no
`.env`. So is `source .env` to run a program, but not in a command that also prints variables (`echo $TOKEN`,
`printenv`, `set -x`); what that program does with them is not seen.

Known limits:

- They act on sessions with the CASE hook. Your own terminal is not affected.
- A commit made by a program (`make release`, a script file) is not seen, nor are commits that `git merge`,
  `cherry-pick` or `rebase` create.
- A program that edits a task file, or a file copied over it, is not recognised.
- The hook has 20 seconds. If git takes longer the call is blocked; before Claude Code 2.1.295 it goes ahead.
- `git commit` with `--git-dir`, `--work-tree`, `GIT_…` variables, an alias or `--pathspec-from-file` is refused, because
  the hook could not tell what goes in.
- A hook cannot tell which skill is acting in the main session. That `developer` does not commit is still an
  instruction; what the gate ensures is that nobody commits code without a seal.
