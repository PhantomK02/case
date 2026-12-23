# What a real bug fix costs with CASE

Two sessions get the same real bug report, the same model and the same limits: Claude Code alone in the repo (`plain`), and
CASE in a project whose only repo is that one (`case`). Hidden tests say which bugs are fixed. What it measures is the
**cost per bug fixed**.

## Results, 2026-12-23

Five bugs, one session of each arm and model: 25 sessions, and the 25 fixes passed the hidden tests. USD per fix, at the prices
of the API; every session is in [results.json](results.json).

| | Claude Code alone | CASE | CASE, with one rule changed |
|---|---|---|---|
| Claude Opus 5.6 | 0.83 | 0.70 (−16 %) | not run |
| Claude Sonnet 5.6 | 0.42 | 0.41 (−3 %) | 0.37 (−12 %) |

CASE cost less in 8 of the 10 pairs, and 11 % less in total ($5.56 against $6.27). With Sonnet its sessions took longer: 3.5
minutes against 2.1. **This is a hint, not a proof**: one session per case, and most of the difference comes from two of the
five bugs. As every bug was fixed by every arm, it says nothing about which one fixes more.

The changed rule was "a bug starts with one test that fails because of it". It became "a bug gets one test that covers it,
written before or after the fix", which is the rule CASE has now. It was cheaper in 3 of the 5 bugs, and most of the saving comes
from one. Every session, of every arm, added or changed a test.

What to keep in mind:

- The plan was nine bugs. It was **cut to five during the run, with results already seen**. The four left out are
  the ones marked `"run": false` in `units.json`; the order of the run was not the published one.
- The changed rule was measured after the other two arms, not at the same time.
- `case` is commit `04bdfeb`. The author of CASE ran it, with a Claude subscription: the USD are what the API would charge.

## Where the tasks come from

[gstack-evals](https://github.com/garrytan/gstack-evals) published what 100 real tasks of
[SWE-bench-Live MultiLang](https://huggingface.co/datasets/SWE-bench-Live/MultiLang) cost with Claude Code alone and with six
agent systems, on Claude Opus 5.5. The rule to choose from them was fixed before any run: in the
published order, the first ten bugs whose image takes at most 3.5 GB to download, one per repo. The tests of one took too long,
so nine are pinned in [units.json](units.json).

As in that study: its task text and its follow-up message, no web tools, no instructions for agents in the
repo, a history of one commit, and a fix that counts only if every hidden test that proves it passes and none that always
passed fails. Unlike it, this uses Claude Code 2.1.354, the first tried here that has Opus 5.6 and Sonnet 5.6.

## What it can say, and what it cannot

- Five tasks give an idea of the **cost**. They are far too few to say that one arm fixes more bugs than the other.
- A cost per fix from here **is not comparable with the published ones**: other tasks, other models and another version of Claude
  Code. Compare only the arms of this run with each other.
- This is a smaller runner, not theirs. The containers, the way the tests run and the accounting are its own.
- The tasks are public, so the model may have seen them.

## Run it

Linux with Docker, `uv` and about 60 GB free. Everything goes to `~/fixbench`, or the folder in `FIXBENCH`.

1. `tasks.json`: the rows of the dataset at revision `eb09c2e5db6e4c5a95e01c903c8fd1d5da33c4f3` for the ids of `units.json`, as
   one JSON object by `instance_id`.
2. `tools/cc`: `npm install -g --prefix tools/cc @anthropic-ai/claude-code@2.1.354`, for Linux. `tools/py`: a standalone Python
   3.11 (`uv python install`), and `tools/casebin/python`, a link to it.
3. `engine`: the version of CASE to measure (`git archive HEAD | tar x -C engine`). For the arm `case-b`, `engine-b`: a copy
   with the rule changed.
4. `python run.py oracle`, to check that the hidden tests tell the fix apart, and `python run.py smoke`, which proves the setup
   against a fake model. Both are free.
5. `TOKEN_FILE=<file with the token of claude setup-token> python run.py run --cap 10 --yes-spend`. **It uses the quota of your
   subscription.** Then `python run.py score`.

Run one container at a time: each may take 5 GB of memory. The containers never see the token and reach nothing but the proxy in
`run.py`, which stops at the cap, near the limits of the plan and before any usage that is paid apart.
