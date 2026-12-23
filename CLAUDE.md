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

## Agents only when the user asks

**Do what is asked directly, in this session: no agent, task, journal entry or review.** An agent works only when the user
names it (`/case:pm`, "let the researcher…") or asks for what it leaves: a task, a review, a report with sources, an audit.
Then, and only then, it may call the others that its work needs.

Working directly:

- **A bug** gets one test that covers it, written before or after the fix. Make the smallest change that does what was asked, and nothing more.
- Run the tests of what you touch while you work, and the repo's `test_command` once at the end. Say what they gave.
- With a task ID, read the task first and leave the result in its **Current state** and **Progress**.
- If it touches security, permissions, payments, stored data, migrations or a public API, say at the end that nobody has
  reviewed it and offer `/case:code-reviewer`. Offer it, do not launch it.

The agents are the skills of the `case` plugin: `pm` [PM], `developer` [DEV], `git-manager` [GIT], `code-reviewer`
[CODE-REVIEW], `researcher` [RESEARCH], `refuter` [REFUTE], `red-team` [RED-TEAM], `optimizer` [OPT] and `html-designer`
[HTML]. Each one starts its turn with its label. When they work, only `developer` writes code and only `git-manager` changes
git.

## Loading context: only what is needed

Never read the whole knowledge base, nor any of it when the code is enough. First `project.md`; then the task: its **Current state**, the spec and the last
entry of **Progress**.

- From earlier journal days, read only `## Close`.
- To search many files, search the frontmatter instead of opening them.
- Every step sends the whole conversation again, so take few: independent reads and commands go together in one. Ask only
  for the lines you need (`git diff --stat` first, `grep -n`, quiet tests) and do not read anything twice.
- An analysis longer than about 30 lines goes to `research/` and is linked from the task.

## Delegation

<!-- solo-claude:delegation -->
Delegating is invoking another skill with the `Skill` tool (`skill: "case:developer"`, `args: "SHOP-012 — add retries"`):
its instructions load **in this same turn**. Only `code-reviewer`, `refuter` and `red-team` run as subagents, with a
clean context, as the skill that launches them says.
<!-- /solo-claude:delegation -->

The brief starts with `<ID> — <what is done>` (`— <what is done>` without a task) and gives a concrete destination. Before
it, write to the user `[PM] → delegated to developer: SHOP-012 — add retries`. The delegate does not end the turn: it sums up
its result in two or three lines and hands control back to the caller, who answers the user.

## Checking the work

When an agent works, or when the user asks:

- **Refutation.** A hypothesis, diagnosis or recommendation that will support a decision goes through `refuter` first, as the `researcher` skill says (Refutation). **Two rounds at most**; what still stands goes to the user
  as an open refutation. Not for inventories, descriptions or loose facts, nor for the cause of a bug that a failing test
  proves, or when the user asks to skip it.
- **Two model families.** With `[gemini]` in `config.toml`, refutations, code reviews and `red-team` audits go to Gemini
  first (`case.py gemini --role …`), and to the session's model when it exits with 3. Gemini only reads and has no shell:
  what needs a command goes in its brief. Record its answer with the model's name. It uses the user's quota: no needless
  repetitions.

## Writing in the knowledge base

- Structured files start from `$CASE_HOME/templates/` and keep their `template` field. Old files are not migrated unless asked.
- **`project.md` links everything in the project folder**: whoever creates, renames or deletes a file updates it in the
  same turn. Links are relative markdown (`[text](tasks/SHOP-012-retries.md)`).
- Dates are `YYYY-MM-DD`, never "yesterday". Times come from the clock.
- Frontmatter values come from the closed lists in `$CASE_HOME/docs/conventions.md`; what is to be decided goes in the body.
- Environment variables and secrets: names only, never values.
- Check with `python "$CASE_HOME/scripts/case.py" check`. Next task ID: `python "$CASE_HOME/scripts/case.py" next-id`.

## T3 Code terminals

Inside T3 Code, read what a terminal of this project printed instead of asking the user to copy it:
`python "$CASE_HOME/scripts/t3_terminal.py" list`, then `read [n] --lines 80`. It may contain secrets: never copy them into
a file.
<!-- solo-claude:t3-terminals -->
When the user has to run a command, launch `t3_terminal.py wait` in the background and end the turn: you get the output
when it finishes. Never poll.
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

**No run against a paid LLM starts without the user's explicit consent in the chat**, with the estimate in front of them:
calls (cases × repetitions × arms × calls per case), price, cost and a cheaper alternative if there is one. The same for
extensions and retries, and if a run will exceed the estimate, stop and ask. Use the fewest cases that prove the feature,
after unit tests with a simulated model.

## When in doubt, ask

What cannot be checked (focus, priorities, decision or proposal, whether something blocks) is asked **in one block**, with a
proposal to confirm. What can be checked is checked, not asked.

## Scope

Each change does only what was asked. Whatever is noticed on the way is noted as a proposal (a new task or a
pending item), never fixed without permission.
