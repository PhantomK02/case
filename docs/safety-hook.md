# The safety hook

`hooks/case_guard.py` is a Claude Code `PreToolUse` hook. `case.py sync` installs it in every project folder and in
the hub. Claude Code calls it before a tool runs; if the hook refuses, the call does not happen and the agent reads
the reason.

It acts on `Read`, `Write`, `Edit`, `MultiEdit`, `NotebookEdit`, `Glob`, `Grep`, `Bash` and `PowerShell`. In
Antigravity, `hooks/agy_guard.py` translates every call and applies the same checks.

A second hook, `hooks/live_status.py`, only informs. When an agent delegates to another, it writes who is working in
`<temp>/case-live/<project>.json`, for viewers such as a dashboard, and clears it at the end. It runs in the background
and cannot block anything. After an interrupted turn nothing clears it: viewers should ignore a status whose
`updated_at` is a few minutes old.

## What a project session can reach

| Place | Read | Write |
|---|---|---|
| The project folder and its repos | yes | yes, except the project's settings |
| The system's temporary folder | yes | yes |
| Shared folders declared in `config.toml` | yes | only with `access = "write"` |
| The session's own Claude memory | yes | yes, with any tool |
| The session's own transcript and saved tool results | yes | no |
| The CASE engine | yes | no |
| Other projects, their repos, other vaults, the hub, other projects' memory, the vaults' history | no | no |
| Anywhere else | not with the file tools; see the limits for the shell | no |

`.case/`, where `case.py` keeps the review seals, can be read but not written. The hook notes there each call it blocks, in
`.case/blocks.jsonl`: the date and the rule, never the command, which could hold a secret. It stays on your machine.

The project's settings are `project.toml`, `CLAUDE.md`, `GEMINI.md`, `CLAUDE.local.md`, `GEMINI.local.md`, `.claude/` and `.agents/`. An agent that could
change them could remove the hook, so it has to show you the change instead. Files with those names inside a repo are
ordinary files.

A `cd` to a folder the session may read, such as the engine, does not stop it: the same table still applies. If the
session ends up anywhere else, the only command allowed is the `cd` back that the message gives.

## What it always blocks

| What | Blocked | Not blocked |
|---|---|---|
| Force push and remote delete | `git push --force`, `-f`, `--force-with-lease`, `+main`, `--mirror`, `--delete`, `-d`, `origin :main` | `git commit -m "explain git push --force"`, `git push https://github.com/a/b.git main` |
| Deleting a drive, home or system folder | `rm -rf /`, `rm -rf ~`, `rm -rf C:/`, `rm -rf /etc`, `rm -rf /usr` | `rm -rf build` |
| Deleting the project, its `project.md`, `tasks/`, `research/`, `journal/` or `notes/`, or a repo | `rm -rf .`, `rm tasks/*`, `find . -name '*.md' -delete`, `Remove-Item (Get-Location) -Recurse` | `rm -rf build`, `rm tasks/SHOP-012-x.md`, `find . -name '*.pyc' -delete` |
| Running a download | `curl … \| bash`, `curl … \| python`, `bash <(curl …)`, `iwr … \| iex` | `curl … \| python -m json.tool`, `curl … \| python parse.py` |
| Deleting what git ignores (`.env`, a local database) | `git clean -fdx`, `git clean -fdX` | `git clean -fd`, `git clean -ndx` |
| Printing secrets | `cat .env`, `cat ~/.ssh/id_rsa` | `cat .env.example` |
| System commands and raw devices | `shutdown`, `reboot`, `mkfs`, `diskpart`, `dd if=/dev/zero of=/dev/sda` | `grep shutdown src`, `dd if=a of=/dev/null` |
| Destructive cloud or IaC commands | `terraform destroy`, `tofu destroy`, `kubectl delete ns prod`, `kubectl delete all`, `aws s3 rm s3://b --recursive`, `aws s3 rb s3://b --force` | `terraform plan -destroy`, `kubectl get ns`, `aws s3 rm s3://b/x --recursive --dryrun` |
| Reaching another project | `cat ../billing/project.md`, `ls ..` from the project folder | `cd tasks && ls ..` |

Example messages:

```text
Blocked by the CASE safety hook: force push
Blocked by the CASE safety hook: the command reaches outside project 'shop' (../billing/project.md); stay inside it
Blocked by the CASE safety hook: this command may write outside project 'shop': /srv/data/x.txt
```

### Your own rules

Each `deny` in `project.toml` is a regular expression that no shell command may match:

```toml
[[rules]]
text = "No push except for production deploys"
level = "block"
deny = ['\bgit\b[^|;&]*\bpush\b']
```

The rule does not see text that the command only carries, such as a commit message or a search pattern.

For projects with cloud or database access, you can copy stricter rules into `project.toml`:

```toml
[[rules]]
text = "Never run destructive cloud or database commands from an agent session"
level = "block"
hint = "Print the exact command and ask the user to run it"
deny = [
  '\b(aws|gcloud|az)\b[^|;&]*\b(delete|destroy|terminate|purge|drop|remove-)\S*',
  '\b(terraform|tofu)\b[^|;&]*\bapply\b',
  '\b(psql|mysql|mongosh|redis-cli)\b[^|;&]*\b(drop\s+(database|table|schema)|truncate\s+table|flushall|flushdb)\b',
  '\b(helm|kubectl)\b[^|;&]*\b(uninstall|delete|drain)\b',
]
```

### Gates

Three optional checks, off by default: `git commit` only with a valid review seal, `done` only by you, and no secrets
opened or committed. Regardless of them, an agent cannot run `case.py accept`,
`init`, `trust`, `evaluate`, `history --on`, `history --restore` or `seal --manual`, nor the evaluation command of a repo. See
[verification.md](verification.md#the-gates).

### Agents that only report

The plugin brings `code-reviewer`, `refuter` and `red-team` also as Claude Code subagents (`plugin/agents/`), without
editing tools; `red-team` has no shell either. For them the hook refuses writes outside the temporary folder, also from
the shell, except the refuter's `research/*-refutation.md`, and a reviewer cannot seal its own review. The tests that a
reviewer runs are programs, so they can still write. If a skill with the same name is loaded in the main session or in
Antigravity, this does not apply: Claude Code only names the agent for subagents.

## How it reads a command

`hooks/shell_reader.py` splits a Bash or PowerShell command into simple commands and tells apart words, commit
messages, search patterns, heredocs, inline code and nested commands. It follows `cd`, simple variables and `$(…)`.
In Git Bash on
Windows, `/tmp` is your temporary folder. A command it cannot read, for example one with an unclosed quote, gets a stricter search over its whole text, which
may block something harmless. If the hook itself fails or takes more than 20 seconds, the call is blocked. This needs Claude
Code 2.1.295 or later; before it, the call goes ahead.

[`tests/guard_corpus.py`](../tests/guard_corpus.py) lists what must pass and what must not. If the hook blocks
something legitimate, add the command there, together with the dangerous command that looks most like it.

## Known limits

**It is a guard rail, not a sandbox.** It judges the text of a call, not what the call ends up doing. For real
isolation use a container, a virtual machine or a separate user account.

- **Programs do what they want.** `python script.py`, `make` or a test suite can read and write anything your user
  can. Inline code (`python -c`, a heredoc) is only searched for paths to other projects and the settings.
- **A script that quotes a command.** Python or JavaScript text that names `git push --force` is not blocked if the
  code starts no other program. Your `deny` rules do look at all of the code, so they may block such a text.
- **Paths built on the fly** (joined, encoded, read from a file) are not seen.
- **Reading outside from the shell.** `cat /somewhere/file` is allowed unless it belongs to another project. The file
  tools do block it.
- **Without the `secrets` gate, secrets are only protected from being printed** with `cat`, `type` or `Get-Content`. The
  `Read` tool and `grep` can still open an `.env` of the project, and programs can in any case.
- **With the `secrets` gate, every shell command that passes a secret file as an argument is blocked**, except a small
  allowlist of metadata and env-loader uses: `ls`, `stat`, `test`, `find . -name .env` (without `-exec`, or giving
  what it finds to another command), `git check-ignore`, `git status`, `git ls-files`, `git log -- .env` (only with options that show no content),
  `git add`, `git rm`, `git commit`, `source .env` (without printing variables), `cp .env.example .env` (when `.env`
  does not exist), and loading `.env` into a process via `--env-file` (`docker compose`, `docker run`, `node`, `uv run`)
  or `npx dotenv -e .env --` (without dumping the environment). Note that the launched program can still read and print
  the secret, just like with `source .env`. Other ways to a secret still remain: inline code (`open('.env')`,
  `[IO.File]::ReadAllText`), a link or a second name for the file (`ln -s`), `git add -f .env` (caught at commit time),
  and a loaded variable used in another command (`source .env && curl -H "x: $KEY"`).
- **A folder deleted in parts,** moved away, emptied by another program (`rsync --delete`, a script), or whose name comes
  from another command. The hook is not a
  backup: keep a copy of your vaults.
- **A download saved first and run later** (`curl -o x.sh …`, then `bash x.sh`) is not detected.
- **Other destructive git commands** (`reset --hard`, `clean` without `-x`, `git rm`, deleting branches) are only forbidden by instructions.
  Add a `deny` rule to enforce it.
- **Tools it is not called for:** in Claude Code, web tools, MCP servers and background monitors.
- **Sessions in the engine folder.** Opened there without `CASE_PROJECT`, to develop CASE, a session is not limited:
  neither the project boundaries nor the list of blocked commands apply. Use project folders for everyday work.
- **Sessions outside a CASE folder** do not have the hook.

## Code or instructions?

| Enforced by code | Only an instruction to the agent |
|---|---|
| The table of places above | Each agent's role: who writes code, who commits, who only reports |
| Force push, deleting a drive, running downloads… | Reviewing before a commit, without the `seal` gate |
| Agents not running `case.py accept`; with the `done` gate, not closing a task | `done` is decided by you, without the `done` gate |
| With the `seal` gate, committing only sealed code | Whether the review behind a seal was good |
| The project's `deny` rules | Rules with `level = "warn"` or without `deny` |
| Gemini reviewers: no writing and no shell; Codex reviewers: its sandbox, checked before each turn, no writing, no network and no reading outside the project or files that hold secrets; reviewers launched as `case:…` subagents: no writing | Reviewers whose skill is loaded in the main session being read-only |
| Format of tasks and projects, when `case.py check` runs | Two rounds of refutation at most |
| | Asking before spending on paid model calls |
