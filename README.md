# CASE

*[Leer en español](README.es.md)*

CASE is a team of coding and documentation agents for AI coding tools, with a plain-markdown knowledge base per
project. It is built for people who work on several projects or clients at once and need them kept apart: each
project lives in its own folder, a hook stops a session from reading or writing any other project, and project data
never leaves your machine.

It runs on Claude Code today. A Codex layer is generated from the same sources. Optionally, CASE hands the checks to
a second model family: with the Antigravity CLI (`agy`) installed and a `[gemini]` table in `config.toml`, the
refutation of research reports and the review of code changes run on Gemini, read-only and under the same safety
hook, so that the reviewer does not share the author's blind spots. Gemini also covers what Claude cannot do: a
second web search with Google, transcribing audio and video, and illustrations for presentations. And when Claude
Code is not available, `case.py agy` opens a project in Antigravity with the same rules, skills and safety hook.

## How it is laid out

```text
CASE/                       the engine (this repo): skills, templates, scripts, hook. No project data.
case-vault-personal/        a vault: your projects, local only
  projects/shop/            one project = one workspace
    project.toml            its repos, task prefix, rules and test commands
    project.md  tasks/  research/  journal/  notes/  artifacts/
case-vault-work/            another vault, kept apart (a client, an employer)
case-hub/                   briefings and the close of the day across projects
```

- **Engine.** `plugin/skills/` holds the agents, packaged as the `case` plugin for Claude Code. `templates/` holds
  the file templates, `hooks/case_guard.py` the isolation hook and `scripts/case.py` the command line.
- **Vaults.** Folders you choose in `config.toml`. They are never pushed anywhere: back them up locally.
- **Workspaces.** `case.py sync` writes each project's `.claude/settings.json` and `CLAUDE.md`: environment, the
  project's repos as extra directories, the plugin and the hook. You open a session in the project folder.

## Agents

| Agent | What for |
|---|---|
| `pm` | Coordinates; loads context; manages tasks, the project and the journal. Never writes code. |
| `developer` | Implements a task in its repo and runs its verification. Never touches git. |
| `git-manager` | Status, diffs, branches, commits, push and pull requests (GitHub or Bitbucket). |
| `code-reviewer` | Reviews a task's diff with a clean context. Only reports. |
| `researcher` | Reports with sources: web research or the analysis of a repo. |
| `refuter` | Tries to break hypotheses and proposals with evidence. Two rounds at most. |
| `red-team` | Read-only offensive security audit (code, IaC, IAM, prompts, RAG). Specifies mocked PoC tests. |
| `optimizer` | Latency and cloud/LLM cost audit with measured baselines and explicit ROI math. |
| `html-designer` | Deliverables: mainly HTML presentations and visual reports, plus Word/PDF and Mermaid diagrams when needed. |

## Install

Requirements: Python 3.11 or later, git, and Claude Code.

```text
git clone https://github.com/PhantomK02/case.git CASE
cd CASE
cp config.example.toml config.toml      # then set your vaults, hub and shared folders
python scripts/case.py setup            # installs the case plugin, disabled except in CASE workspaces
python scripts/case.py project new shop --vault personal --name "Shop" --prefix SHOP
python scripts/case.py sync
python scripts/case.py trust --project shop --yes
```

Add the project's repos to its `project.toml`, run `case.py sync` again, and open Claude Code in the folder that
`case.py workspace --project shop` prints:

```text
/case:pm load the context
/case:pm create a task to <goal>
/case:developer implement SHOP-001
/case:git-manager commit SHOP-001 and open the PR
/case:pm close the day
```

Optional: `pip install python-docx PyMuPDF` for Word and PDF, and Chrome for HTML screenshots. Bitbucket pull
requests read `BITBUCKET_EMAIL` and `BITBUCKET_API_TOKEN` (Cloud) or `BITBUCKET_DC_TOKEN` (Data Center).

## Command line

```text
case.py status --json [--project P]   read-only state for dashboards (schema in schemas/status.schema.json)
case.py workspace --project P         the project's folder
case.py sync [--project P]            regenerate workspace files and the hub
case.py project new <slug> ...        create a project from the template
case.py check [--project P]           validate configuration, projects, tasks and the plugin
case.py next-id [--project P]         next free task ID
case.py verify --project P [--task T] run the repos' test commands, no model involved
case.py setup                         install or update the plugin
case.py trust --project P --yes       mark a workspace as trusted in Claude Code
case.py hub | shared [--id ID]        the hub folder; the shared folders
case.py gemini --role R --brief TEXT  a read-only turn on Gemini in the project, no shell (exit 3: not available)
case.py gemini --role code_review --task T   the same, with the task's diff and test results in the brief
case.py gemini --role image --out artifacts/X --brief TEXT   make images, saved in the project
case.py agy --project P [-- AGY ARGS]        open a project in Antigravity, the fallback host
```

## Changing an agent

1. Edit `plugin/skills/<agent>/SKILL.md` (or `CLAUDE.md` for the shared rules).
2. Anything that only applies to Claude goes inside `<!-- solo-claude:<id> -->…<!-- /solo-claude:<id> -->`, with
   the Codex version in `codex/overrides/<agent>.md` under `## <id>`.
3. Bump the version in `plugin/.claude-plugin/plugin.json`, then run `python scripts/sync_codex.py` and
   `python scripts/case.py setup`.

Tests: `pip install -e .[dev]` and `pytest`.

## License

MIT. See [LICENSE](LICENSE).
