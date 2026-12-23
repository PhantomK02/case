"""Runs the cases and writes the result where CASE asks for it."""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from triage import triage  # noqa: E402

cases = [json.loads(line) for line in (Path(__file__).parent / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
wrong = [c for c in cases if triage(c["message"]) != c["team"]]
for c in wrong:
    print(f"wrong: {c['message']!r} is {c['team']}, not {triage(c['message'])}")
result = {"score": (len(cases) - len(wrong)) / len(cases), "cases": len(cases), "cost_usd": 0}
if out := os.environ.get("CASE_EVAL_OUT"):
    Path(out).write_text(json.dumps(result), encoding="utf-8")
print(result)
