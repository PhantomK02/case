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

The reviewer notes the fingerprint before reading. When the verdict is `approve`, `pm` seals that fingerprint:

```text
python scripts/case.py seal --project shop --task SHOP-012 --approve --reviewed 4f1c0a9be27d6358 --reviewer "Gemini (<model>)"
```

CASE refuses if the code is no longer the one reviewed, if the repo's `test_command` fails, or if running the tests
changes the repo. Otherwise it writes `.case/seals/SHOP-012.json` in the project folder. From then on
`case.py seal --task SHOP-012` answers `valid` (exit 0) or `EXPIRED` (exit 1) with the files that changed.

**What it covers.** Every file that differs from the base branch: committed, staged, unstaged and new. Files that git
ignores do not count. Git's own rules for line endings apply, so CRLF on disk and LF in the commit are the same.
Committing the sealed code does not expire the seal. The repo has to be on the task's branch. For a task with changes
in several repos, seal each one with `--repo`.

**What it does not prove.** That the review was good, or that the reviewer read everything. `--reviewer` is what the
caller says. The hook stops agents from editing `.case/`, but a program they run could still write a false record. It
is a control against mistakes, not against an attacker.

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
- Python only. It changes comparisons, conditions, `and`/`or`, arithmetic, numbers, `True`/`False`, returned values and
  calls. Test files are not altered.
- At most 12 faults and 90 seconds: `--max` and `--seconds` change it. The same code gives the same faults.
- Exit 0: every fault was noticed. Exit 1: some were not, or the tests never load a changed file. Exit 2: nothing
  could be proved, for example because the tests do not pass in a clean copy.
- The copy has no files that git ignores. Tests that need them fail there, and it says so. A test command that starts
  with a program in the repo, such as `.venv/bin/python`, does work.
- A fault nobody notices is a hint, not a verdict: some changes make no difference to the result.

## Acceptance

```text
python scripts/case.py accept --project shop --task SHOP-012
```

It shows the task and its seal, asks, and moves the task from `review` to `done` in its file and in the table of
`project.md`. The safety hook does not let an agent run it. You can also edit the file yourself.

## The gates

Both are off until you turn them on in the project's `project.toml`, which only you can edit. They work from the next
call on; `case.py sync` then adds them to the rules the agents read.

```toml
[gates]
seal = true    # git commit needs a valid review seal
done = true    # only you move a task to done
```

**`seal`.** Before a `git commit` in one of the project's repos, the hook works out what would go in (what is staged,
plus what `git add`, `-a` or the paths in the same command would add) and compares it with the project's seals. One
seal has to cover all of it. New files you are not adding do not matter. Only `git add` and commands that just look
may share the command with the commit.

**`done`.** The hook refuses edits that turn a task into `done`, with the file tools or with commands it can recognise,
such as `sed -i`, a heredoc or inline Python.

Known limits:

- They act on sessions with the CASE hook. Your own terminal is not affected.
- A commit made by a program (`make release`, a script file) is not seen, nor are commits that `git merge`,
  `cherry-pick` or `rebase` create.
- A program that edits a task file, or a file copied over it, is not recognised.
- The hook has 10 seconds. If git takes longer, Claude Code lets the call through.
- A hook cannot tell which skill is acting in the main session. That `developer` does not commit is still an
  instruction; what the gate ensures is that nobody commits code without a seal.
