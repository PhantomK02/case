# The agents

Each agent is a skill of the `case` plugin: a file of instructions in `plugin/skills/<agent>/SKILL.md`, which is the
source of this page. You call one with `/case:<agent>`; a request that names none goes to `pm`. Delegating loads
another skill in the same session. The `code-reviewer` and the `refuter` start with a clean context, so that they
judge the work and not the conversation that produced it.

The limits below are instructions. What the code enforces is in [safety-hook.md](safety-hook.md). The examples use a
made-up project, `shop`, with the task prefix `SHOP`.

## pm

Coordinates the project and owns its knowledge base.

- **Receives:** any request; reads `project.md`, the open tasks and the project's rules.
- **Does:** loads the context, writes tasks, decides who does what, records results, closes the day.
- **Leaves:** tasks in `tasks/`, `project.md` up to date and a line per event in `journal/`.
- **Does not:** write code or tests, run git commands that change anything, write research reports, move a task to
  `done`.

```text
/case:pm create a task to retry failed downloads
```

## developer

Turns a ready task into tested code.

- **Receives:** a task with spec, verification, repo and branch, or a small and clear fix without a task. If something
  important is missing, it stops and says what.
- **Does:** writes code and tests in the task's repo, following its style, and runs every verification command.
- **Leaves:** the change, uncommitted, and a summary: files, commands run with their results, criteria met and
  pending, risks.
- **Does not:** commit, change branch, edit the task or do anything outside its scope.

```text
/case:developer implement SHOP-012
/case:developer the last page of the order list is empty; fix it
```

## git-manager

Gets a task's changes into git.

- **Receives:** the task's repo and branch, and the project's git provider, commit email and rules.
- **Does:** checks the commit identity, the full state of the repo and the diff for secrets; commits only the task's
  files; pushes and opens the pull request (GitHub or Bitbucket) when asked.
- **Leaves:** the commit, and the branch and pull request noted in the task.
- **Does not:** write or fix code, change git config, or do anything destructive without an explicit request.

```text
/case:git-manager commit SHOP-012 and open the PR
```

## code-reviewer

A second pair of eyes on one change.

- **Receives:** the task and its diff, with a clean context.
- **Does:** checks criteria, correctness, tests, scope, secrets and project rules, and runs the tests.
- **Leaves:** a verdict (`approve` or `changes requested`), the fingerprint of the code it saw and findings with
  location and evidence. For Python it also reports the faults that the tests do not notice
  ([verification.md](verification.md)). It says so when a
  change deserves a security audit.
- **Does not:** fix what it finds, or approve without saying which tests it could not run.

```text
/case:code-reviewer review SHOP-012
```

## researcher

Answers a question with evidence.

- **Receives:** a question about the outside world, or a repo of the project to analyse.
- **Does:** looks for primary sources, dates them, separates what it checked from what it infers, and puts its
  recommendations through the `refuter`.
- **Leaves:** a report in `research/` with a summary, a source for each claim and a recommendation.
- **Does not:** change code or create tasks; it proposes them.

```text
/case:researcher compare the options for a job queue with at most one worker
```

## refuter

Tries to break a claim before anyone relies on it.

- **Receives:** a file in which the author states each claim, its evidence and what would break it.
- **Does:** checks the sources on its own and gives a verdict per claim: `holds`, `weakened`, `refuted` or
  `not checkable`.
- **Leaves:** its section of that file, with evidence for every objection.
- **Does not:** suggest alternatives, edit the report or go past two rounds. What is still open goes to you.

Usually launched by `researcher` or `optimizer`. To ask for it yourself:

```text
/case:researcher try to break research/2026-01-15-job-queue.md
```

## red-team

Looks at a system as an attacker would. On demand, for example before a release.

- **Receives:** a scope: code, infrastructure as code, permissions, prompts, document retrieval or agent tools.
- **Does:** looks for concrete attack paths and describes a test for each one, with mocks and no network.
- **Leaves:** an audit in `research/` with findings by severity. Critical ones are reported at once.
- **Does not:** write code, run exploits, touch deployed systems or copy the value of a secret.

```text
/case:red-team audit the login and the payment webhook
```

## optimizer

Reduces latency and cost, cloud and LLM. On demand.

- **Receives:** a scope and something to improve.
- **Does:** measures a baseline first, calculates what each change would save against its effort, and always goes
  through the `refuter`.
- **Leaves:** an audit in `research/` with proposals ranked by return, each with the measurement that would prove it.
  Ideas without a measurement are listed apart.
- **Does not:** edit code, or run paid benchmarks or billable queries without your consent and an estimate.

```text
/case:optimizer reduce the response time of the product search
```

## html-designer

Turns approved content into something to show.

- **Receives:** a script you have already approved and, if there is one, a library with your brand.
- **Does:** proposes visual directions, lays out the one you choose, and looks at screenshots of every slide.
- **Leaves:** a self-contained HTML file in `artifacts/`; also Word, PDF or diagrams on request.
- **Does not:** write or decide the content, invent figures, recreate logos or publish anything unless you ask.

```text
/case:html-designer propose a design for artifacts/quarter-review/script.md
```
