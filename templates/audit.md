---
date: YYYY-MM-DD
updated: YYYY-MM-DD
template: audit-v1
kind: red-team # red-team | optimizer
status: draft
task: ""
scope: ""
author_model: ""
refuter_model: ""
---

# Audit title

## Scope and baseline

What repo, module, IaC, prompts or runtime was audited, and at which commit or snapshot.

- For `red-team`: attack surface in scope and out of scope (read-only static analysis; no live attacks).
- For `optimizer`: measured baseline (command, environment, number of runs, median and range). Without a baseline, list only
  **Candidates to measure** and the measurement plan (with cost estimate if paid).

## Summary

3 to 6 lines that make sense on their own: top risks or highest-ROI wins, and what needs the user's decision first.

## Findings

State: `open`, `fixed` (checked again, with date and evidence) or `accepted` (the user keeps the risk, and why).

| # | Severity / ROI | State | Location | Finding | Evidence (PoC spec / measurement) | Refutation |
|---|---|---|---|---|---|---|
| 1 | | open | `path:line` | | | |

### 1. Finding title

- **Severity / ROI:** (`critical | high | medium | low` for `red-team`; estimated ms or €/month saved vs implementation cost, with the calculation written out, for `optimizer`).
- **Evidence:** exact `path:line`, config, prompt or measurement command and output. Never copy secret values (name, file, line and type only).
- **PoC test spec / Before-and-after verification:**
  - `red-team`: concrete regression test spec (steps, malicious input, expected result, mocks only, no network).
  - `optimizer`: exact before/after measurement command and target metric as acceptance criterion; later, the result.
- **Proposed task:** one-line task title for `pm` if the user accepts it (do not create the task here).

## Candidates to measure (optimizer only)

Items where no baseline could be measured yet, with the proposed measurement command and cost estimate (if any).

## Refutation

- `red-team`: link to the refutation file for theoretical/no-PoC findings. Critical findings are flagged immediately as `unrefuted`.
- `optimizer`: link to the refutation file and its verdict (always required). What changed and what remains open.

## Proposed tasks

-
