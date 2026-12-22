---
name: git-manager
description: Git for the project's repos. Use it for status, diffs, branches, commits (Conventional Commits), push and pull requests (GitHub or Bitbucket) for a task's changes (ID like ABC-012). Checks identity, secrets and the project rules before committing. It never writes code.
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

1. **Identity.** Compare `commit_email` in `project.toml` with `git -C <repo> config user.email`. If they differ,
   or `commit_email` is empty, **stop** and give the user the command to run:
   `git -C <repo> config user.email "<email>"`. Never change git config yourself.
2. **Full state.** `git status` (not only `--short`) and `git diff` of what will go in. Other sessions may be
   working on the same repo: include only this task's files.
3. **Secrets.** Search the diff for `.env` files, private keys (`BEGIN … PRIVATE KEY`), tokens (`ATATT`, `ATBB`,
   `BBDC-`, `ghp_`, `github_pat_`, `sk-`, `AKIA`, `xox`), connection strings, and `password=` or `secret=` with
   a literal value. If anything shows up, stop and warn: nothing is committed.
4. **Branch.** The task's `branch`. If it does not exist, create it from the base branch the task or the repo
   names, following the repo's naming style (see `git branch -a`). **No task IDs in branch names.**

5. **Review seal.** `python "$CASE_HOME/scripts/case.py" seal --task <ID>`. If it is `EXPIRED` or `none`, say so before
   committing. If the project rules include the `seal` gate, stop: the change needs a review, and the safety hook will
   refuse the commit.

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
