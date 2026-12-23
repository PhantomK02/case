<!-- Generated from plugin/skills/pm/references/day.md by scripts/sync_codex.py. Do not edit by hand. -->

# The day

## Review yesterday

1. Open the latest journal file before today. If it is not closed, offer to close it first.
2. Read only its `## Close` and propose today's plan: its "Tomorrow", what is blocked and what waits in
   `review`.

## Close the day

1. Read today's `## Log` and the tasks whose `updated` is today.
2. Read-only git in the repos touched today: `git log --since=<today 00:00> --oneline --all` and
   `git status --short`.
3. Ask in **one block**, with a proposal for each: focus of the day, decisions versus proposals, blockers,
   tomorrow.
4. Write `## Close` (focus, status changes, blockers, waiting on the user, uncommitted git, commits,
   decisions, tomorrow) and set `closed: true` in the frontmatter.
