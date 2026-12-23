# Review pilot

Does CASE's `code-reviewer` find more than a plain request to Claude Code? Is one review by Gemini, which CASE prefers
when it is available, as good? This pilot is a first look: with ten faults, 8 against 6
may be chance. It can show a large difference, or that there is none worth paying for.

## Results, 2026-12-23

One review of each case and arm, 24 in all. **On these faults CASE did not find more, and it cost almost twice as much.**

| | Faults found | Other findings | USD, at the prices of the API | Seconds, all the reviews |
|---|---|---|---|---|
| Claude Code alone (Opus 5.6) | 10 of 10 | 2 | 0.77 | 96 |
| CASE's `code-reviewer` (Opus 5.6) | 10 of 10 | 12 | 1.45 | 205 |
| Gemini (`gemini-4-neon-high`) | 10 of 10 | 14 | not measured | 737 |

- The faults were too easy to tell the arms apart: all of them found the ten. Gemini gave no answer in one case, one without faults.
- Most of the other findings are gaps in the tests. Four were checked by breaking the code, and all four were right: no test
  noticed. Two more are real problems that nobody planted. The rest were not checked.
- Every review is in [results.json](results.json), without its text.

## How it works

`cases.py` has eight made-up changes: five with two planted faults each, whose tests pass anyway, and three without
faults, to count false alarms. `run.py check` proves every fault and calls no model.

```text
python benchmarks/review/run.py check
python benchmarks/review/run.py plan
python benchmarks/review/run.py run --yes-spend --only coupon --arms plain,case   # one case first, to know the real cost
python benchmarks/review/run.py run --yes-spend FOLDER                            # the rest; skips what FOLDER already has
python benchmarks/review/run.py score FOLDER
```

`run` works in temporary folders and keeps one JSON file per review. A finding counts as a fault by its file and line
only, so read the list that `score` prints: a match may be about something else, and an `other` finding may be a real
problem that nobody planted.

Limits: small Python changes, one run of each, and faults written by the same hands as CASE. The two arms of Claude use
the same model, but `case` also loads the project's rules and runs `sabotage`. It can also read the engine, and with it
this folder: look for `benchmarks` in its answers.
