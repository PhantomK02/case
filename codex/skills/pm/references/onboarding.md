<!-- Generated from plugin/skills/pm/references/onboarding.md by scripts/sync_codex.py. Do not edit by hand. -->

# Onboard the project

Once, right after `case.py project new` created the folder (`project.md` still has its template text).

1. Interview the user in **one block**, with a proposal for each answer: goal, dates or milestones, repos
   (URL or local path), git provider, commit email, and project rules (for example, "no push except for
   production deploys").
2. `project.toml` is the user's file: show the exact TOML to add (repos with `path` and `test_command`,
   `git_provider`, `commit_email`, rules with `level` and `deny`) and ask the user to paste it. Then run
   `python "$CASE_HOME/scripts/case.py" sync --project <slug>` and tell the user that the repos become
   reachable from the **next** session.
3. If a repo is not cloned yet, give the user the `git clone <url> <path>` command; do not clone it yourself.
4. With the repo on disk, delegate to `researcher`:
   `— initial analysis of <repo>; report in research/<date>-initial-analysis-<repo>.md`.
5. Fill `project.md` from the user's answers and the report: context, repos, stack, code structure, how to
   run and verify, environment variable names. Leave what nobody knows as `[TO DECIDE: …]`.
6. Propose 1 to 3 first tasks and create them only if the user agrees.
