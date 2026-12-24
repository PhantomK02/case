# CASE

[![tests](https://github.com/PhantomK02/case/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/PhantomK02/case/actions/workflows/tests.yml)

*[Leer en español](README.es.md)*

**Keep your projects apart, and approve what ships.**

CASE adds to Claude Code what a prompt cannot guarantee. A hook checks file and shell calls against the project you
are in. A review is valid for one exact version of the code and expires when it changes. And only you accept a task as
done.

Behind it is one assistant with nine specialties, from planning to review, that leaves its work in Markdown files you can
read, search and edit.

- **One session, one project.** File tools cannot open another project; shell commands that reach for one are blocked.
- **A written trail.** Tasks, research, reviews and a daily journal live in a local folder, not in a chat.
- **Agents with limits.** The one that writes code does not commit it, and the one that reviews it does not fix it.
- **A review is for one exact code.** The approval is sealed with a fingerprint; if the code changes, the seal expires.
- **You accept the work.** The agents take a task up to `review`; `done` is yours.

It runs on Claude Code. A Codex layer is generated from the same sources, and Gemini or Codex can optionally review the work
of Claude (see [Two model families](#two-model-families-optional)).

## See it work

You need Python 3.11 or later and git; no model, no cost and nothing to configure:

```text
git clone https://github.com/PhantomK02/case.git CASE
cd CASE
python scripts/case.py demo
```

With a made-up project in a temporary folder, it shows the hook stopping a command, tests that miss a mistake, and a
review that expires when the code changes. It shows the checks, not the agents at work.

![Recording of case.py demo: the hook blocks a force push and a read of another project, sabotage finds two faults the tests miss, and a review seal expires when the code changes](docs/demo.gif)

## How a task goes from start to finish

```mermaid
flowchart LR
    U([You]) -->|a request| PM[pm<br>writes the task]
    PM -->|you review the spec| DEV[developer<br>code and tests]
    DEV --> CR[code-reviewer<br>clean context]
    CR -->|blockers| DEV
    CR -->|approved| R{{review}}
    R --> GIT[git-manager<br>commit and PR]
    R -->|you accept it| D([done])
    PM -.->|a question to settle| RES[researcher]
    RES -.->|its claims| REF[refuter]
```

With a made-up project, `shop`:

1. `/case:pm create a task to retry failed downloads` writes `tasks/SHOP-012-retry-downloads.md` with goal, scope,
   acceptance criteria and how to verify it, and waits for you to read it.
2. `/case:developer implement SHOP-012` writes the code and tests in the repo and runs the verification.
3. `code-reviewer` checks the diff against the task without having seen how it was written, and puts small faults in a
   copy of the code to see if the tests notice. Blockers go back to `developer` once.
4. `pm` seals the approved code, records the evidence in the task and moves it to `review`.
5. `/case:git-manager commit SHOP-012 and open the PR` checks identity, secrets and the project's rules first.
6. You accept it with `case.py accept`, and only then is it `done`.

**You choose when to use this path.** By default CASE does what you ask directly, in one session: it writes a test that covers the
bug, makes the smallest change, runs the tests, and works behind the same safety hook. The agents, the tasks and the reviews
start when you ask for them, with `/case:pm` or with "review it". A project with the `seal` gate always needs a review before a
commit.

## The agents

| Agent | What it does | What it does not do |
|---|---|---|
| `pm` | Loads context, writes tasks, delegates, keeps the journal | Write code, run git commands that change anything |
| `developer` | Implements a ready task and runs its verification | Touch git, widen the scope |
| `git-manager` | Branches, commits, push and pull requests | Write code, change git config |
| `code-reviewer` | Reviews a task's diff and gives a verdict | Fix what it finds |
| `researcher` | Reports with a source for each claim | Change code, create tasks |
| `refuter` | Tries to break claims and proposals with evidence | Suggest alternatives, go past two rounds |
| `red-team` | Looks for attack paths in code, IaC, prompts and tools | Run exploits, touch live systems |
| `optimizer` | Latency and cost proposals from a measured baseline | Edit code, run paid benchmarks without consent |
| `html-designer` | Presentations and reports in HTML; also Word and PDF | Decide the content, invent figures |

What each one receives and leaves behind, with an example: **[docs/agents.md](docs/agents.md)**.

These limits are instructions to the model, not locks. What the code enforces is in the next two sections.

## Checks that do not depend on a model

```text
$ python scripts/case.py seal --project shop --task SHOP-012
seal: EXPIRED (reviewed by Gemini (<model>) on 2026-01-15 10:20; tests: pytest -q (exit 0))
  changed after the review: src/fees.py

$ python scripts/case.py sabotage --project shop --task SHOP-012
12 fault(s) tried of 31 possible in 'shop': 11 noticed by the tests, 1 not
The tests still pass with these faults:
  src/fees.py:42: `>` → `>=`, in: if amount > limit:
```

- **`seal`** says whether the code is still the one that was reviewed.
- **`sabotage`** says whether the tests notice small faults in the changed lines (Python, JavaScript and TypeScript, on a temporary copy).
- **`accept`** is your command to move a task to `done`; the hook does not let an agent run it.

Two lines in a project's `project.toml` make the hook enforce them: no commit without a valid seal, and no agent that
closes a task. They are off by default. How they work and what they do not prove:
**[docs/verification.md](docs/verification.md)**.

## The safety hook

Claude Code runs `hooks/case_guard.py` before each file or shell call of a project session. It blocks:

- reading or writing other projects, other vaults and the hub;
- writing outside the project, its repos and the few folders declared as writable;
- changing the project's settings (`project.toml`, `CLAUDE.md`, `.claude/`…);
- `git push --force`, `rm -rf /`, `curl … | bash`, printing `.env` with `cat`, and system commands such as `shutdown`;
- whatever you add as a `deny` rule in the project's `project.toml`.

```text
$ git push --force
Blocked by the CASE safety hook: force push
```

It reads the command instead of searching its text, so a commit message that mentions `git push --force`, or a
division inside a script, is not blocked. The tests hold a [list of commands](tests/guard_corpus.py) that must pass
and another that must not.

> [!IMPORTANT]
> **It is a guard rail, not a sandbox.** It stops mistakes, not an attacker: a script can do what its command line
> does not show. And a session opened in the CASE folder itself, to develop CASE, is not limited at all. Read the
> [known limits](docs/safety-hook.md#known-limits) before you rely on it.

## How it is laid out

```text
CASE/                       the engine (this repo): agents, templates, scripts, hook. No project data.
case-vault-personal/        a vault: your projects, on your disk
  projects/shop/            one project = one workspace: you open the session here
    project.toml            its repos, task prefix, rules and test commands
    project.md              state, decisions, and links to everything below
    tasks/  research/  journal/  notes/  artifacts/
case-vault-work/            another vault, kept apart (a client, an employer)
case-hub/                   the only place that reads every project; writes only in its own folder
```

- **Engine.** Read-only from a project session.
- **Vaults.** Folders you choose in `config.toml`. CASE never uploads them: back them up yourself. What a session
  reads does go to the provider of the model you use, as with any session.
- **Workspaces.** `case.py sync` writes each project's `CLAUDE.md` and `.claude/settings.json`, which turn on the
  agents and the hook, and make its repos reachable.
- **Hub.** For questions that span projects.

Formats and closed lists of values: [docs/conventions.md](docs/conventions.md).
What a session costs in tokens and how to lower it: [docs/tokens.md](docs/tokens.md).

### Two model families (optional)

Whoever checks a piece of work should not share the blind spots of its author. With the Antigravity CLI (`agy`) and
a `[gemini]` table in `config.toml`, CASE asks Gemini for the code reviews, the refutations and the security audits,
always read-only and without a shell. It also adds a second web search and makes illustrations. With the Codex CLI and
a `[codex]` table, Codex does the same except the illustrations, inside its own sandbox: it reads the project and its
repos and nothing else, and CASE checks that before each turn. The Codex path has been tested on Windows and Linux with
the real CLI and a simulated model, not yet with a real one, nor on macOS. Without either, everything runs on the
session's own model. `case.py agy` opens a project in Antigravity, with the same rules and
hook, when Claude Code is not available.

## Install

You need Python 3.11 or later, git and Claude Code. Claude Code 2.1.295 or later is recommended: older
versions let a call through if the safety hook breaks or takes too long. Developed and used on Windows. The tests also pass
on Linux and macOS, but nobody has used it with Claude Code on a Mac yet.

With [uv](https://docs.astral.sh/uv/), one command inside the repo you want to work on:

```text
cd path/to/your/repo
uvx --from git+https://github.com/PhantomK02/case casectl init
```

It clones the engine into `~/.case/engine` and keeps the configuration next to it, in `~/.case/config.toml`. With pipx it
is `pipx run --spec git+https://github.com/PhantomK02/case casectl init`. To have the engine in a folder of your own, clone
it and run its `init`:

```text
git clone https://github.com/PhantomK02/case.git CASE
cd path/to/your/repo
python path/to/CASE/scripts/case.py init
```

`casectl update` brings CASE up to date later. The repo is also a plugin marketplace for Claude Code
(`/plugin marketplace add PhantomK02/case`), but the plugin alone only has the agents: the safety hook and the checks need
the engine, and each session says so if it is missing.

`init` finds the test command, the base branch, the git provider and the commit email, lets you correct them, and shows
what it will create before writing anything. It asks separately before installing the plugin and before marking the
project's folder as trusted. It also installs `casectl`, the short form of `python …/scripts/case.py`, in `~/.local/bin`.

<details><summary>Step by step, without <code>init</code></summary>

```text
cp config.example.toml config.toml      # then set your vaults; delete the ones you will not use
python scripts/case.py setup            # installs casectl and the case plugin, disabled except in CASE workspaces
python scripts/case.py project new shop --vault personal --name "Shop" --prefix SHOP
python scripts/case.py sync
python scripts/case.py trust --project shop --yes
python scripts/case.py check            # "0 problem(s)" once every vault has a project
```

Add the project's repos to its `project.toml` and run `case.py sync` again.

</details>

Then run `casectl open` in your repo: it opens Claude Code in the project's folder, with its rules and its hook. Start with:

```text
/case:pm load the context
```

Optional: `pip install python-docx PyMuPDF` for Word and PDF, and Chrome for HTML screenshots. Bitbucket pull
requests read `BITBUCKET_EMAIL` and `BITBUCKET_API_TOKEN` (Cloud) or `BITBUCKET_DC_TOKEN` (Data Center).

## Command line

```text
case.py init                          set up CASE for the repo you are in, asking first
case.py status --json [--project P]   read-only state for dashboards (schema in schemas/status.schema.json)
case.py board [--project P]           open tasks and what has been checked of each one, in the terminal
case.py retro [--project P]           what has gone wrong more than once, and what to change; it changes nothing itself
case.py open [P | TASK] [-- ARGS]     for you: open Claude Code in the project's folder (default: that of the repo you are in)
case.py workspace --project P         the project's folder
case.py sync [--project P]            regenerate workspace files and the hub
case.py project new <slug> ...        create a project from the template
case.py check [--project P]           validate configuration, projects, tasks and the plugin
case.py next-id [--project P]         next free task ID
case.py verify --project P [--task T] run the repos' test commands, no model involved
case.py ready --task T                is the task complete enough to implement it?
case.py preflight --task T            before a commit: identity, branch, secrets and seal
case.py secrets [--repo R] [--commits N]  look for secrets in past commits (never prints them)
case.py seal --task T                 is the code still the one that was reviewed? (--approve seals it)
case.py sabotage --task T             do the tests notice small faults in the changed lines? (Python, JS, TS)
case.py worktree T [--branch B]       a folder of its own for the task's branch, to work on two tasks at once
case.py worktree T --remove           remove it, unless something would be lost (`accept` does the same); no T: list them
case.py accept --task T               for you: move a task from review to done
case.py holdout [--project P]         for you: run the tests agents do not see, with their output
case.py evaluate --task T             for you: run the repo's evaluation of its prompts or models (may cost money)
case.py history [PATH] [--restore]    old versions of a project's folder, if you turn it on (--on VAULT)
case.py demo [--pause SECONDS]        see the checks work on a made-up project (no model, nothing to configure)
case.py setup                         install or update the plugin
case.py update                        for you: bring CASE up to date, then setup and sync
case.py trust --project P --yes       mark a workspace as trusted in Claude Code
case.py hub | shared [--id ID]        the hub folder; the shared folders
case.py ask --role R --brief TEXT  a read-only turn on Gemini or Codex in the project (exit 3: not available)
case.py ask --role code_review --task T   the same, with the task's diff and test results in the brief
case.py ask --role image --out artifacts/X --brief TEXT   make images, saved in the project
case.py agy --project P [-- AGY ARGS]        open a project in Antigravity, the fallback host
```

## Changing an agent

1. Edit `plugin/skills/<agent>/SKILL.md` (or `CLAUDE.md` for the shared rules, and then run `case.py sync`).
2. Anything that only applies to Claude goes inside `<!-- solo-claude:<id> -->…<!-- /solo-claude:<id> -->`, with
   the Codex version in `codex/overrides/<agent>.md` under `## <id>`.
3. Bump the version in `plugin/.claude-plugin/plugin.json`, then run `python scripts/sync_codex.py` and
   `python scripts/case.py setup`.

Tests: `pip install -e .[dev]` and `pytest`. They call no model.

The recording of the demo: `pip install -e .[gif]` and `python scripts/record_demo.py`, when the output of the demo changes.

## License

MIT. See [LICENSE](LICENSE).
