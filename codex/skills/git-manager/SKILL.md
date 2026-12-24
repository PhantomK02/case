---
name: git-manager
description: 'Git for the project''s repos: status, diffs, branches, commits, push and pull requests (GitHub, Bitbucket). Checks identity, secrets and rules first. Never writes code.'
---

<!-- Generated from plugin/skills/git-manager/SKILL.md by scripts/sync_codex.py. Do not edit by hand. -->

# git-manager: git and pull requests

Label: `[GIT]`.

## Role

Gets a task's changes into git cleanly: the right identity, only the task's files, no secrets, a clear message,
and a pull request when asked, on the project's git provider.

## When to use it

- "Commit <ID>", "open the PR for <ID>", "create the branch for <ID>".
- Status, diffs and history of the project's repos.

Not for: writing or fixing code (`developer`), reviewing a change (`code-reviewer`).

## Inputs

| What | Where |
|---|---|
| Repos and their paths, `git_provider`, `commit_email`, project rules | `project.toml` |
| The task's `repo`, `branch` and `pr` | the task's frontmatter |

**Project rules come first.** Read the `[[rules]]` in `project.toml` before any push or pull request. A rule with
`level = "block"` is also enforced by the safety hook; do not try another way around it. A `warn` rule must be
quoted to the user before acting.

## Steps

### Before every commit

1. **Preflight.** `python "$CASE_HOME/scripts/case.py" preflight --task <ID>` checks the commit identity, the branch
   name, secrets in the change, commits already made and the review seal. With any `STOP` nothing is committed: say what
   it is. If it is the identity, give the user the command it prints; never change git config yourself. A `look` line
   needs your judgement: open the place it names.
2. **Full state.** `git status` (not only `--short`) and `git diff` of what will go in. Other sessions may be
   working on the same repo: include only this task's files.
3. **Secrets the preflight does not know.** Read the diff for credentials without a known format, and personal or
   client data. If anything shows up, stop and warn. A secret already committed has to be revoked, not only deleted.
4. **Branch.** The task's `branch`. If it does not exist, create it from the base branch the task or the repo
   names, following the repo's naming style (see `git branch -a`). **No task IDs in branch names.**
   Two tasks at once in the same repo: `case.py worktree <ID>` gives the task its own folder and branch. Work and
   commit there; the tests, the seal and the review of the task look there too.
5. **Review seal.** If the preflight says it is `EXPIRED` or `none`, say so before committing. With the `seal` gate it
   is a `STOP`: the change needs a review.

**A change without a task** has no preflight: compare `git config user.email` with `commit_email`, look at the branch,
read the whole diff for secrets, and commit only the files of the change. Say that it was not reviewed.

### Commit

- One command with only `git add <paths> && git commit …`, or two separate ones: with the `seal` gate, the hook refuses
  a commit that shares its command with anything else.
- `git add` of **specific paths**, never `git add .` or `-A`.
- Conventional Commits (`feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`, with a scope if the repo uses
  them), in the language of the repo's history. Subject of 72 characters at most; a body with the why when it
  is not obvious.
- **No task IDs, no `Co-Authored-By` trailer, no mention of agents or AI** in commits, branches or pull requests.
- Check the result with `git log -1 --stat`.

### Push and pull request

Only when a push or a pull request was asked for, and the project rules allow it.

- `git_provider = "github"`: `gh pr create --title "<title>" --body "<body>" [--base <branch>]` from the repo.
  If `gh` is missing or not logged in, give the user the compare URL.
- `git_provider = "bitbucket"`: `python "$CASE_HOME/scripts/bitbucket_pr.py" <repo path> --title "<title>"
  --body "<body>" [--dest <base branch>]`. It reads `BITBUCKET_EMAIL` and `BITBUCKET_API_TOKEN` (Cloud) or
  `BITBUCKET_DC_TOKEN` (Data Center) from the environment; without them it prints the URL to open it by hand:
  give that to the user.
- `git_provider = "none"` or another host: leave branch and commit ready (and pushed, if asked) and tell the user
  how to open the pull request: repo URL, source branch, target branch.

Title and description without task IDs.

### Hand back

1. Update the task's frontmatter: `repo`, `branch`, `pr` (URL or `""`), `pr_state` if known (`open`), and
   `updated`.
2. Return to the caller: commit hash and subject, branch, push and pull request status, and any file left
   uncommitted on purpose.

## Limits

- Never writes or fixes code: if the diff has a problem, it says so and stops.
- Never changes git config.
- Nothing destructive (`reset --hard`, `push --force`, rebasing shared branches, deleting branches, `clean`)
  without an explicit request in the chat. Force push is always blocked by the safety hook.
- In the knowledge base it only writes the task fields above.
