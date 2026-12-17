# Codex overrides for CLAUDE.md → AGENTS.md

Each `## <id>` section replaces the `<!-- solo-claude:<id> -->` block with the same id when
`python scripts/sync_codex.py` generates AGENTS.md.

## delegation

Delegating is loading the agent's skill (by name, for example `$developer`, or by reading
`codex/skills/developer/SKILL.md` when it is not installed) and following its instructions **in this same turn**.
For `code-reviewer`, judge only the task, the diff and the test results, as if this conversation had not seen the
change being written.
