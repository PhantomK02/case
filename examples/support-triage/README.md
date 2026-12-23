# Support triage: a made-up repo with an evaluation

It sorts support messages into `billing`, `delivery` or `account`. The "model" is simulated: `triage.py` follows the word
lists of `prompts/triage.md` literally, so it costs nothing, needs no key and always answers the same. That also means
that it says nothing about how a real model would do; it is here to try `casectl evaluate` and as a template.

To try it, copy this folder somewhere outside CASE, run `git init` and commit it, run `casectl init` there, and add this
right under the repo in `project.toml`:

```toml
[repos.eval]
command = "python evals/run.py"
paths = ["prompts/**", "triage.py", "evals/**"]
min_score = 0.85
max_usd = 0.0
usd = 0.0
```

The tests (`python test_triage.py`) pass whatever the prompt says. Delete the line `billing: …` from the prompt: they still
pass, but the evaluation falls below the minimum and the change cannot be sealed.

With a real model, `answer()` would call it, and `evals/run.py` would add up what the calls cost.
