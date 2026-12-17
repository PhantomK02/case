---
date: YYYY-MM-DD
updated: YYYY-MM-DD
template: refutation-v2
task: ""
report: "research/YYYY-MM-DD-<topic>.md"
author: researcher
state: in_progress   # in_progress | closed | open_for_the_user
---

# Refutation: <topic>

Two rounds at most. The author writes the Case, the Response and the Close; the refuter writes only its rounds.

## Case (author)

**Decision at stake**: the question and the decision that depends on it.

### C1. <The claim, in one sentence that could be false>

- **Argument**: why you hold it, step by step.
- **Evidence**: `path:line`, URL (read on YYYY-MM-DD), command or calculation. What is checked and what is inferred.
- **Choices and rejections**: what you chose, what you ruled out and why.
- **Assumptions**: what must be true for it to hold.
- **What would break it**: the concrete fact that would make it false.
- **Confidence**: high, medium or low, and why.

## Round 1 (refuter)

| Claim | Verdict | Reason in one line |
|---|---|---|
| C1 | | |

### C1: `refuted`

- **What it claims**:
- **Where it fails**:
- **Why**:
- **Evidence**:
- **To hold, it would need** (only if weakened):

### What was tried and held

## Response (author)

One row per refuted or weakened claim. The author checks the objection before deciding. A claim kept with a
defence is closed for this iteration and does not go to round 2.

| Claim | Decision | What changes, or why not |
|---|---|---|
| C1 | accepts and changes / keeps with a defence | |

Claims accepted as changed, or new, for round 2, in the same format as the Case. Do not include claims kept with
a defence. A new claim that replaces another says so: `C1b (replaces C1)`.

## Round 2: close (refuter)

| Claim | Result | Why |
|---|---|---|
| C1 | resolved / still stands | |
| C1b | holds / weakened / refuted / not checkable | |

**For the user** (optional):

**Verdict**: `closed` or `open for the user`.

## Close (author)

- **What changed in the report**:
- **Left for the user to decide** (refutations still standing):
