"""Secrets: which files hold them, and which added lines of a change contain one.

Used by `case.py preflight`, `case.py secrets` and the optional `secrets` gate of the safety hook, so that the three
agree. A secret is never printed: only its kind and where it is. It catches slips, not someone hiding a secret.
"""

from __future__ import annotations

import re
from pathlib import Path

from gates import DELETED, git

ALLOW = "pragma: allowlist secret"  # the mark other scanners use: on the line, it says that the value is not real
BIG_FILE = 1_000_000                # bytes; larger files are listed as not checked
LONG_LINE = 20_000

# Formats that are hardly ever something else.
KINDS = [
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)(?![A-Z0-9]*EXAMPLE)[A-Z0-9]{16}\b")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})")),
    ("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("Atlassian token", re.compile(r"\b(?:ATATT3|ATCTT3|ATBB|BBDC-)[A-Za-z0-9+/=_-]{20,}")),
    ("API key (sk-…)", re.compile(r"\bsk-(?:[a-z]+[0-9]*-)*[A-Za-z0-9_-]{32,}")),
    ("Google API key", re.compile(r"\bAIza[A-Za-z0-9_-]{35}")),
    ("Slack token", re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}")),
]
# A password in a URL or given to a name that sounds like one: likely, but a person has to look.
URL_PASSWORD = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@\"'<>]+:([^\s/@\"'<>]{4,})@", re.I)
ASSIGNED = re.compile(r"(password|passwd|pwd|secret|token|api[_-]?key|private[_-]?key)[\"']?\s*(?::|=|=>|:=)\s*"
                      r"([\"'])([^\"'\s]{8,})\2", re.I)
IDENTIFIER = re.compile(r"[A-Za-z]+(_[A-Za-z]+)+|[A-Z0-9]+(_[A-Z0-9]+)+")  # my_secret_name, SERVICE_API_KEY
NAMES_A_SECRET = re.compile(r"passw|pwd|secret|token|key|hash|field", re.I)
# What every line with a secret has: one quick look before the rest.
HINT = re.compile(r"PRIVATE KEY|AKIA|ASIA|gh[pousr]_|github_pat_|glpat-|AT[AC]TT3|ATBB|BBDC-|sk-|AIza|xox|://"
                  r"|passw|pwd|secret|token|key", re.I)
NOT_REAL = re.compile(r"[<>{}$%*]|example|changeme|change-me|placeholder|dummy|fake|sample|your[_-]|xxx|\.\.\.|…|^test", re.I)

SECRET_NAME = re.compile(r"^(\.env(\..+)?|.+\.env|id_(rsa|dsa|ecdsa|ed25519)|\.netrc|\.pypirc|.+\.(key|pem|p12|pfx))$", re.I)
SAFE_ENV = re.compile(r"\.(example|sample|template|dist|test|defaults)$", re.I)
SAFE_FOLDERS = {"tests", "test", "fixtures", "testdata"}


def is_secret_file(path: Path | str) -> bool:
    """Whether a file with this name normally holds secrets. Examples and test fixtures do not."""
    parts = [p.lower() for p in re.split(r"[/\\]+", str(path)) if p]
    if not parts:
        return False
    if ".ssh" in parts[:-1] and not parts[-1].endswith(".pub") and parts[-1] not in ("config", "known_hosts"):
        return True
    if parts[-2:] == [".aws", "credentials"]:
        return True
    if not SECRET_NAME.match(parts[-1]) or SAFE_ENV.search(parts[-1]):
        return False
    return parts[-1].startswith(".env") or not SAFE_FOLDERS & set(parts[:-1])


def _random(value: str) -> bool:
    """Whether a value looks generated: it has digits or, without them, its case changes too often to be a name."""
    changes = sum(a.isupper() != b.isupper() for a, b in zip(value, value[1:]))
    return bool(re.search(r"\d", value)) or (len(value) >= 20 and re.fullmatch(r"[A-Za-z+/=_-]+", value) is not None
                                             and changes * 3 >= len(value))


def secret_in(line: str) -> tuple[str, bool] | None:
    """(kind, sure) of the secret in a line, or None. `sure` is False when only its context suggests it."""
    if not HINT.search(line) or ALLOW in line:
        return None
    line = line[:LONG_LINE]
    for kind, pattern in KINDS:
        if pattern.search(line):
            return kind, True
    for m in URL_PASSWORD.finditer(line):
        if not NOT_REAL.search(m.group(1)):
            return "password in a URL", False
    for m in ASSIGNED.finditer(line):
        name, value = m.group(1).lower(), m.group(3)
        if NOT_REAL.search(value):
            continue
        password = name.startswith("pass") or name == "pwd"
        if IDENTIFIER.fullmatch(value) and not (password and value.islower() and not NAMES_A_SECRET.search(value)):
            continue  # a name; but correct_horse_battery given to a password is a password
        if password or _random(value):
            return "password or key written in the code", False
    return None


def added_lines(patch: str):
    """(file, line number, text) of each line a patch adds. Made for `git diff -U0`."""
    path, number, left_old, left_new = "", 0, 0, 0
    for raw in patch.split("\n"):
        if left_old <= 0 and left_new <= 0:
            if raw.startswith("+++ "):
                name = raw[4:].rstrip("\t").strip('"')
                path = name[2:] if name.startswith("b/") else name
            elif m := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", raw):
                left_old, number, left_new = int(m[1] or 1), int(m[2]), int(m[3] or 1)
        elif raw.startswith("+"):
            yield path, number, raw[1:].rstrip("\r")
            number, left_new = number + 1, left_new - 1
        elif raw.startswith("-"):
            left_old -= 1
        elif not raw.startswith("\\"):  # a line of context
            number, left_old, left_new = number + 1, left_old - 1, left_new - 1


DIFF = ("-c", "core.quotepath=off", "diff", "-U0", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
        "--src-prefix=a/", "--dst-prefix=b/")


def scan(root: Path, base: str, files: dict[str, str], cached: set[str] = frozenset()) -> list[tuple[str, int, str, bool]]:
    """Secrets in the lines that `files` add to `base`: (file, line, kind, sure). Line 0 means the file itself.

    The content is the one on disk, except for the files in `cached`, whose staged content is the one that counts."""
    found = [(p, 0, "file that normally holds secrets", True) for p, c in sorted(files.items())
             if c != DELETED and is_secret_file(p)]
    known = set(git(root, "ls-files", "-z").split("\0"))
    wanted = {p for p, c in files.items() if c != DELETED}
    patches = [(git(root, *DIFF, base, "--"), wanted - set(cached))]
    if cached:
        patches.append((git(root, *DIFF, "--cached", base, "--"), wanted & set(cached)))
    for patch, only in patches:
        for path, number, text in added_lines(patch):
            if path in only and (hit := secret_in(text)):
                found.append((path, number, *hit))
    for path in sorted(wanted - known):  # new files: git diff does not show them
        file = root / path
        if not file.is_file() or file.is_symlink():
            continue
        if file.stat().st_size > BIG_FILE:
            found.append((path, 0, "too big to check", False))
            continue
        data = file.read_bytes()
        if b"\0" in data[:8000]:
            continue
        whole = data.decode("utf-8", "replace")
        for number, text in enumerate(whole.splitlines() if HINT.search(whole) else [], 1):
            if hit := secret_in(text):
                found.append((path, number, *hit))
    return found


def scan_history(root: Path, commits: int) -> list[tuple[str, int, str, bool]]:
    """Secrets added by the last commits of any branch, also those deleted afterwards: they are still in git."""
    found = []
    for commit in git(root, "rev-list", "--all", "--no-merges", f"--max-count={commits}").split():
        patch = git(root, "-c", "core.quotepath=off", "show", "--format=", *DIFF[3:], commit)
        for path, number, text in added_lines(patch):
            if hit := secret_in(text):
                found.append((f"{commit[:9]} {path}", number, *hit))
    return found


def describe(found: list[tuple[str, int, str, bool]], limit: int = 20) -> list[str]:
    lines = [f"{path}{f':{number}' if number else ''}: {kind}{'' if sure else ' (check it)'}"
             for path, number, kind, sure in found[:limit]]
    return lines + ([f"and {len(found) - limit} more"] if len(found) > limit else [])
