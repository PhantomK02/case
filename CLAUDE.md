# CASE: shared rules for every project session

<!-- Source of truth. AGENTS.md (Codex) is generated from this file with `python scripts/sync_codex.py`. -->

`case.py sync` copies these rules into each project's own `CLAUDE.md`, with the project's name, repos and rules.
The user's personal preferences (name, language, habits) belong in their own `~/.claude/CLAUDE.md`, never here.

## How a session works

- **One session, one project.** It runs in the project's folder (`<vault>/projects/<slug>/`), which is its knowledge base:
  `project.md`, `tasks/`, `research/`, `journal/`, `notes/`, `artifacts/`. Its repos are extra directories.
- **Nothing crosses projects.** A hook blocks other projects, vaults and the hub, and writing outside the project and its
  repos. If a request needs another project, say so: the user opens a session there. Only the hub (`case-hub`) reads
  them all.
- **Shared folders** (`case.py shared`) are read-only or writable as declared. Others may see what goes into a writable
  one: no client or personal data without the user's confirmation.
- **The engine** (`$CASE_HOME`) is read-only.
- **Language.** Talk to the user, and write the knowledge base, in their language, unless the project rules say otherwise.
  Code repos follow their own convention.

## Agents

They are the skills of the `case` plugin, invoked as `case:pm`. Each one starts its turn with its label: `pm` [PM],
`developer` [DEV], `git-manager` [GIT], `code-reviewer` [CODE-REVIEW], `researcher` [RESEARCH], `refuter` [REFUTE],
`red-team` [RED-TEAM], `optimizer` [OPT], `html-designer` [HTML]. Only `developer` writes code and only `git-manager`
changes git. A request that names no agent goes to `pm`, unless it clearly fits a single one.

## Loading context: only what is needed

Never read the whole knowledge base. First `project.md`; then the task: its **Current state**, the spec and the last
entry of **Progress**.

- From earlier journal days, read only `## Close`.
- To search many files, search the frontmatter instead of opening them.
- Keep command output short: ask for the lines, files or counts you need (`git diff --stat` first, `grep -n`, quiet tests),
  and do not print again what you have already read. All of it is sent again with every later step.
- An analysis longer than about 30 lines goes to `research/` and is linked from the task.

## Delegation

<!-- solo-claude:delegation -->
Delegating is invoking another skill with the `Skill` tool, for example `skill: "case:developer"` with
`args: "SHOP-012 — add retries to the download"`. Its instructions load **in this same turn**: no separate process
is started.

For long read-only analysis (walking a large repo), `researcher` may launch a subagent with the `Agent` tool (type
`Explore`) and keep only the conclusion. `code-reviewer` always runs as a subagent (type
`case:code-reviewer`), so that it judges with a clean context and the hook keeps it from writing.
<!-- /solo-claude:delegation -->

Three rules:

1. **The brief starts with one line `<ID> — <what is done>`** (without a task: `— <what is done>`). Before it, write to
   the user: `[PM] → delegated to developer: SHOP-012 — add retries`.
2. **The caller gives a concrete destination**: "insert the diagram in `<path>`, section X".
3. **The delegate does not end the turn**: it leaves its result where it was told, sums it up in two or three
   lines and hands control back to the caller, who answers the user.

## Refutation

Every hypothesis, diagnosis or recommendation that will support a decision goes through `refuter` first, whoever makes it.
Not needed for inventories, descriptions, dossiers or loose facts, or when the user asks to skip it.

1. **The author makes the case** in `research/YYYY-MM-DD-<topic>-refutation.md` (template `refutation.md`).
2. **The refuter says where it is wrong and why**, with evidence. Never an alternative.
3. **The author decides after checking**: changes the claim if the objection really breaks it, or defends it with evidence.

**Two rounds at most, no exceptions.** Round 2 only checks what the author changed or added. What still stands goes to the
user as an open refutation, marked in the report.

## Two model families

With `[gemini]` in `config.toml`, whoever checks a piece of work is not of its author's model family: refutations, code
reviews and `red-team` audits go to Gemini first (`case.py gemini --role refuter|code_review|red_team`), and to the
session's model when it is not available (exit code 3). Claude refutes the theoretical findings of Gemini's `red-team`.
It also gives `researcher` a second web search (`--role research`; check its sources) and `html-designer` illustrations
(`--role image`; look at them).

Gemini only reads, and has no shell: what needs a command goes in its brief (`--task <ID>` adds the diff and the tests).
The session's agent records its answer, naming the model. It uses the user's quota: no loops or needless repetitions.

## Writing in the knowledge base

- Structured files start from `$CASE_HOME/templates/` and keep their `template` field. Old files are not migrated unless asked.
- **`project.md` links everything in the project folder**: whoever creates, renames or deletes a file updates it in the
  same turn. Links are relative markdown (`[text](tasks/SHOP-012-retries.md)`).
- Dates are `YYYY-MM-DD`, never "yesterday". Times come from the clock.
- Frontmatter values come from the closed lists in `$CASE_HOME/docs/conventions.md`; what is to be decided goes in the body.
- Environment variables and secrets: names only, never values.
- Check with `python "$CASE_HOME/scripts/case.py" check`. Next task ID: `python "$CASE_HOME/scripts/case.py" next-id`.

## T3 Code terminals

When the session runs inside T3 Code, do not ask the user to copy what a terminal of this project printed (a
server, a remote session, tests run by hand). Read it:

```text
python "$CASE_HOME/scripts/t3_terminal.py" list                 # this project's terminals, most recent first
python "$CASE_HOME/scripts/t3_terminal.py" read [n] --lines 80  # the end of one, without colour codes
```

Read-only: the output may contain secrets, which are never copied into any file.

<!-- solo-claude:t3-terminals -->
**Commands the user runs.** When you ask the user to run something in their terminal (interactive, or needing
their hands), launch `python "$CASE_HOME/scripts/t3_terminal.py" wait` in the background in the same turn and end
the turn. When the command finishes you get its output: review it and go on without waiting for the user to say it
is done. Never poll the terminal in a loop.
<!-- /solo-claude:t3-terminals -->

## Git in the project's repos

- Branches and commits follow the repo's convention and **carry no task IDs**: the link lives in the task's frontmatter
  (`repo`, `branch`, `pr`).
- No `Co-Authored-By` trailer and no mention of agents or AI tools in commits, branches or pull requests.
- The commit email is in `project.toml`: check it before committing. Agents never change `git config`: they show the command to run.
- Full `git status` before committing, and `git add` only of concrete paths: other sessions may be using the repo.
- Nothing destructive (`reset --hard`, `push --force`, deleting branches, `clean`) without an explicit request.
- Project data (vaults, tasks, journals) never goes into any git remote, public or private.

## Security

- Never commit `.env` files, credentials, keys or tokens. Review the diff before every commit.
- Credentials come from environment variables.

## Cost of tests that call an LLM

- **No run against a paid LLM starts without the user's explicit consent in the chat**, with the estimate in front of them:
  calls (cases × repetitions × arms × calls per case), price and cost, and a cheaper alternative if there is one. The same
  for extensions and retries. If a run will exceed the estimate, stop and ask.
- **Minimum cost to prove the feature**: first unit tests with a simulated model; then only the cases the change touches,
  one or two controls and the fewest repetitions.
- The same goes for what is written for others (specs, verification plans, tasks).

## When in doubt, ask

What cannot be checked (focus, priorities, decision or proposal, whether something blocks) is asked **in one block**, with a
proposal to confirm. What can be checked is checked, not asked.

## Scope

Each change does only what was asked. Whatever is noticed on the way is noted as a proposal (a new task or a
pending item), never fixed without permission.
