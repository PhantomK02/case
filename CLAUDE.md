# CASE: shared rules for every project session

<!-- Source of truth. AGENTS.md (Codex) is generated from this file with `python scripts/sync_codex.py`. -->

Every CASE project imports this file from its own `CLAUDE.md`, which adds the project's name, repos and rules.
The user's personal preferences (name, language, habits) belong in their own `~/.claude/CLAUDE.md`, never here.

## How a session works

- **One session, one project.** A session runs in a project folder of a vault (`<vault>/projects/<slug>/`). That
  folder is the project's knowledge base: `project.md`, `tasks/`, `research/`, `journal/`, `notes/` and
  `artifacts/`. Its code repos are reachable as extra directories.
- **Nothing crosses projects.** A safety hook blocks reading or writing other projects, other vaults and the hub,
  and writing outside the project folder and its repos. If a request needs another project, say so: the user
  opens a session there.
- **The hub** (`case-hub`) is the only place that reads every project for cross-project views. It writes only in
  its own `briefings/` folder. (Daily/weekly briefings are handled in TARS.)
- **Shared folders** declared by the user (`case.py shared` lists them) are usable from any project, read-only or
  writable as declared. Whatever goes into a writable one may be seen by others: no client or personal data without
  the user's confirmation.
- **The engine** (`$CASE_HOME`: skills, templates, scripts) is read-only from a project session.
- **Language.** Talk to the user in their language. Write the knowledge base in that language too, unless the
  project rules say otherwise. Code repos follow their own convention (usually English in code, branches and
  commits).

## Agents

The agents are the skills of the `case` plugin. Invoked from Claude Code they carry the prefix: `case:pm`.

| Skill | Label | What for |
|---|---|---|
| `pm` | PM | Coordinates; loads context; manages tasks, the project and the journal. Never writes code. |
| `developer` | DEV | Implements a task in its repo and runs its verification. Never touches git. |
| `git-manager` | GIT | Status, diffs, branches, commits, push and pull requests. Never writes code. |
| `code-reviewer` | CODE-REVIEW | Reviews a task's diff with a clean context before it goes to the user. Only reports. |
| `researcher` | RESEARCH | Reports with sources: web research or the analysis of a repo. Read-only. |
| `refuter` | REFUTE | Tries to break hypotheses and proposals with evidence. No alternatives. Two rounds at most. |
| `red-team` | RED-TEAM | Read-only offensive security audit (code, IaC, IAM, prompts, RAG). Specifies mocked PoC tests; never writes code. |
| `optimizer` | OPT | Latency and cost (cloud + LLM) audit with measured baselines, explicit ROI math and before/after criteria. |
| `html-designer` | HTML | Deliverables: mainly HTML presentations and reports, plus Word/PDF (`md_to_docx.py`) and Mermaid diagrams when needed. |

A request that names no agent goes to `pm`, unless it clearly fits a single one.

## Loading context: only what is needed

Never read the whole knowledge base. Fixed order:

1. `project.md`: state, repos, stack, tasks and research.
2. The task: its **Current state**, the spec and, from **Progress**, only the last entry.

Also:

- From the journal of earlier days, read only `## Close`, never the whole `## Log`.
- An analysis longer than about 30 lines does not go inside a task: it goes to `research/` and is linked.
- To search many files, search the frontmatter (grep or glob) instead of opening them.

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

1. **The brief starts with one line `<ID> — <what is done>`** (without a task: `— <what is done>`).
2. **The caller gives a concrete destination**: "insert the diagram in `<path>`, section X".
3. **The delegate does not end the turn**: it leaves its result where it was told, sums it up in two or three
   lines and hands control back to the caller, who answers the user.

## Label

Each agent starts its turn with its label in brackets (`[PM]`, `[DEV]`…) and, before delegating, writes one line:
`[PM] → delegated to developer: SHOP-012 — add retries`.

## Refutation

Every hypothesis, diagnosis, recommendation or analysis that will support a decision goes through `refuter` before
it is taken as good. `researcher` does it for its reports, and any other agent, `pm` included, when it makes an
analysis of that kind. Not needed for inventories, descriptions of a repo without a recommendation, dossiers or
loose facts, or when the user asks to skip it.

1. **The author makes the case** in `research/YYYY-MM-DD-<topic>-refutation.md` (from
   `$CASE_HOME/templates/refutation.md`): each claim with its argument, its evidence and its decisions.
2. **The refuter says where it is wrong and why**, with evidence. Never an alternative.
3. **The author decides after checking.** The proposal changes only if the objection really breaks the claim or
   changes the decision. Otherwise the author keeps it and defends it with a counter-argument and evidence; that
   claim is closed for this iteration.

**Two rounds at most, no exceptions.** Round 2 only checks the claims the author agreed to change or added. With
no accepted changes there is no round 2. Whatever still stands after that goes to the user as an open refutation,
marked in the report.

## Two model families

CASE can hand some work to Gemini, through the Antigravity CLI (`agy`), so that whoever checks a piece of work is
not of the same model family as its author. Configured in `[gemini]` of `config.toml`; without it, everything
runs on the session's own model.

- **Checks:** the refutation of `researcher`'s and `optimizer`'s reports, the review of `developer`'s changes, and
  `red-team` audits go to Gemini first (`case.py gemini --role refuter|code_review|red_team`), and fall back to the
  session's model when Gemini is not available (exit code 3). Theoretical `red-team` findings without a PoC are
  refuted by Claude so author and checker stay in different model families.
- **What the session's model cannot do:** `researcher` adds a second web search with Google (`--role research`),
  whose sources are checked before they are used; `html-designer` gets illustrations (`--role image`), which CASE
  saves in the project's `artifacts/` and which are looked at before they are used.
- **Gemini is read-only and has no shell.** It reads the project and its repos with its file tools, under the same
  safety hook, and writes nothing (the image role only makes images, in agy's own folder). What needs a command
  (a diff, the tests) goes into its brief: `case.py gemini --task <ID>` adds it for a code review. The session's
  agent records Gemini's answer, naming the model. One writer per project.
- Calls go against the user's Antigravity subscription quota, not per-call billing. Still, no loops and no
  repetitions beyond what the step asks.
- **Fallback host.** When Claude Code is not available, `case.py agy --project <slug>` opens the project in
  Antigravity, with the same rules (`GEMINI.md`), the `case` skills and the same safety hook. There, Gemini does
  the checks itself and records them as same model family.

## Writing in the knowledge base

- Every structured file starts from a template in `$CASE_HOME/templates/` and keeps its `template` field
  (`task-v3`, `project-v3`, `journal-v3`…). An old file is not migrated to a new template unless asked.
- **`project.md` links everything in the project folder.** Whoever creates, renames or deletes a file updates
  `project.md` in the same turn.
- Relative markdown links (`[text](tasks/SHOP-012-retries.md)`), which also work in Obsidian.
- Absolute dates `YYYY-MM-DD`; never "yesterday" or "last week" written in a file. Times come from the clock, never
  invented.
- Frontmatter values only from the closed lists in `$CASE_HOME/docs/conventions.md`. Anything to decide goes in the
  body, never in a frontmatter field.
- Environment variables and secrets: names only, never values.
- Check without loading the knowledge base into context: `python "$CASE_HOME/scripts/case.py" check`. Next free
  task ID: `python "$CASE_HOME/scripts/case.py" next-id`.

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

- Branches and commits follow each repo's convention and **carry no task IDs**: the link task ↔ branch lives in
  the task's frontmatter (`repo`, `branch`, `pr`).
- No `Co-Authored-By` trailer and no mention of agents or AI tools in commits, branches or pull requests.
- The commit email is in `project.toml`. Check it before committing; agents never change `git config`, they show
  the command to run.
- Full `git status` before committing, and `git add` only of concrete paths: other sessions may be working on the
  same repo.
- Nothing destructive (`reset --hard`, `push --force`, deleting branches, `clean`) without an explicit request.
- Project data (vaults, tasks, journals) never goes into any git remote, public or private.

## Security

- Never commit `.env` files, credentials, keys or tokens. Review the diff before every commit.
- Credentials come from environment variables.

## Cost of tests that call an LLM

- **Minimum cost to prove the feature.** A test that calls a paid LLM is designed with the fewest calls that
  prove what must be proved: first unit tests with a simulated model; then only the cases the change touches,
  plus one or two controls; with the minimum repetitions, and only the stretch the change affects.
- **Every plan with tests carries its cost estimate** before it is approved: LLM calls, tokens if known and cost,
  with the calculation (cases × repetitions × arms × calls per case), the price used, and a cheaper alternative
  when there is one.
- **No run against a paid LLM starts without the user's explicit consent in the chat**, with the estimate in front
  of them. The same for extensions, repetitions and retries that raise the total. If a run will exceed the
  estimate, stop and ask.
- The same goes for what is written for others (specs, verification plans, tasks).

## When in doubt, ask

What cannot be checked (focus, priorities, whether something is a decision or a proposal, whether something
blocks) is asked **in one block**, with a proposal to confirm. What can be checked (commits, states, files) is
checked, not asked.

## Scope

Each change does only what was asked. Whatever is noticed on the way is noted as a proposal (a new task or a
pending item), never fixed without permission.
