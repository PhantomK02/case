"""CASE PreToolUse hook for the Antigravity CLI (agy).

Translates agy's tool call into the shape case_guard.py expects and runs the same checks. agy lets a call through
when a hook fails (non-zero exit, timeout, bad JSON), so this adapter always exits 0 and answers with an explicit
decision; any error of its own becomes a deny.

agy payload (stdin): {"toolCall": {"name": "read_file", "args": {"Path": ...}}, "cwd": ..., "workspacePaths": [...]}
Answer (stdout):     {"decision": "allow"} or {"decision": "deny", "reason": "..."}
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

GUARD = Path(__file__).resolve().parent / "case_guard.py"

# agy tool -> (case_guard tool, argument holding the path or command, argument name for case_guard)
KNOWN = {
    "read_file": ("Read", "Path", "file_path"),
    "write_file": ("Write", "Path", "file_path"),
    "edit_file": ("Edit", "Path", "file_path"),
    # agy runs its commands with PowerShell on Windows and with the system shell elsewhere
    "run_command": ("PowerShell" if os.name == "nt" else "Bash", "CommandLine", "command"),
}
WRITE_HINT = re.compile(r"write|edit|replace|create|delete|remove|move|rename|generate_image|save|workflow|exec|run_"
                        r"|sed|notebook|send_command|manage_",
                        re.I)
# In a read-only session only these other tools may run: they look things up and change nothing.
READONLY_TOOL = re.compile(r"^(read_|list_|search_|find_|grep_|view_|get_)", re.I)
# With CASE_GEMINI_IMAGES (the image role) a read-only session may also make images. agy saves them in its own
# folder, never in the project; CASE copies them in afterwards. Its image subagent reports back with send_message.
IMAGE_TOOLS = {"generate_image", "invoke_subagent", "send_message"}
IMAGE_SUBAGENT = "image-generator"
CHECK_SECONDS = 8   # per call to case_guard.py; agy's own hook timeout (case.py agy_hooks) is far above the total
TOTAL_SECONDS = 18
PATH_KEY = re.compile(r"path|dir|file|folder|cwd|root", re.I)


def answer(decision: str, reason: str = "") -> None:
    out = {"decision": decision}
    if reason:
        out["reason"] = reason
    print(json.dumps(out))
    sys.exit(0)


def guard(tool: str, tool_input: dict, cwd: str, extra: list[str]) -> str | None:
    """Run case_guard.py on one call; the reason if it blocks, None if it allows."""
    payload = json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": cwd})
    res = subprocess.run([sys.executable, str(GUARD), *extra], input=payload, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=CHECK_SECONDS)
    if res.returncode == 0:
        return None
    reason = (res.stderr or res.stdout).strip() or f"the CASE guard failed (exit {res.returncode})"
    return reason


def path_values(args: dict) -> list[str]:
    values = []
    for key, value in args.items():
        if not PATH_KEY.search(key):
            continue
        items = value if isinstance(value, list) else [value]
        values += [v for v in items if isinstance(v, str) and v.strip()]
    return values


def new_content(args: dict) -> dict:
    """What a writing tool of agy is about to write, with the names case_guard.py uses. The arguments it does not
    know go as one text, so that they are looked at too."""
    def edit(e: dict) -> dict:
        return {"old_string": e["Target"], "new_string": e["Replacement"],
                "replace_all": bool(e.get("AllowMultiple") or e.get("ReplaceAll"))}
    def known(e: object) -> bool:
        return isinstance(e, dict) and isinstance(e.get("Target"), str) and isinstance(e.get("Replacement"), str)
    if isinstance(args.get("Content"), str):
        return {"content": args["Content"]}
    if known(args):
        return edit(args)
    edits = args.get("Edits")
    if isinstance(edits, list) and edits and all(known(e) for e in edits):
        return {"edits": [edit(e) for e in edits]}
    return {"raw_text": "\n".join(texts(args))}


def texts(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    return [t for item in items for t in texts(item)]


def session_folder(req: dict) -> str:
    """The CASE workspace of the session. agy's `cwd` is the first of its workspace folders, which it sorts, so with
    --add-dir it may be a repo or a temp folder: prefer the folder that holds CASE's `.agents/hooks.json`."""
    candidates = [str(c) for c in (req.get("workspacePaths") or []) if c] + [str(req.get("cwd") or ""), os.getcwd()]
    for c in candidates:
        if c and (Path(c) / ".agents" / "hooks.json").is_file():
            return c
    return str(req.get("cwd") or os.getcwd())


def main() -> None:
    try:
        raw = sys.stdin.read()
        debug = os.environ.get("CASE_HOOK_LOG", "").strip()  # optional: append every payload, for debugging
        if debug:
            with open(debug, "a", encoding="utf-8") as f:
                f.write(raw.strip() + "\n")
        req = json.loads(raw or "{}")
        call = req.get("toolCall")
        if not isinstance(call, dict):
            answer("deny", "the CASE guard could not read the tool call")
        name, args = call.get("name"), call.get("args", {})
        if not isinstance(name, str) or not name.strip() or not isinstance(args, dict):
            answer("deny", "the CASE guard could not tell which tool this is")
        name = name.strip()
        cwd = session_folder(req)
        extra = [a for a in sys.argv[1:] if a == "--hub"]
        readonly = os.environ.get("CASE_READONLY", "").strip() == "1"
        images = os.environ.get("CASE_GEMINI_IMAGES", "").strip() == "1"
        checks: list[tuple[str, dict]] = []
        if readonly and images and name in IMAGE_TOOLS:
            if name == "invoke_subagent" and str(args.get("TypeName", "")).strip() != IMAGE_SUBAGENT:
                answer("deny", f"only the {IMAGE_SUBAGENT} subagent may run in this session")
            checks += [("Read", {"file_path": v}) for v in path_values(args)]  # reference images it reads
        elif name in KNOWN:
            tool, key, field = KNOWN[name]
            value = args.get(key)
            if not isinstance(value, str) or not value.strip():
                answer("deny", f"the CASE guard expected '{key}' in the arguments of {name}")
            extra_input = new_content(args) if tool in ("Write", "Edit") else {}
            if tool == "Write" and "content" not in extra_input:
                tool = "Edit"
            checks.append((tool, {field: value, **extra_input}))
        elif readonly and not READONLY_TOOL.search(name):
            answer("deny", f"{name} is not allowed in a read-only session (CASE_READONLY)")
        else:
            # Any other tool: every path-like argument must be readable, or writable when the tool writes.
            tool = "Write" if WRITE_HINT.search(name) else "Read"
            found = new_content(args) if tool == "Write" else {}
            checks += [("Edit" if found else tool, {"file_path": v, **found}) for v in path_values(args)]
            if tool == "Write" and not checks:
                checks.append(("Write", {"file_path": cwd}))  # still subject to the read-only mode
        deadline = time.monotonic() + TOTAL_SECONDS
        for tool, tool_input in checks:
            if time.monotonic() > deadline:
                answer("deny", "the CASE guard ran out of time checking this call")
            reason = guard(tool, tool_input, cwd, extra)
            if reason:
                answer("deny", reason)
        answer("allow")
    except SystemExit:
        raise
    except Exception as exc:  # fail closed: agy would let the call through
        answer("deny", f"the CASE guard could not check this call ({type(exc).__name__}: {exc})")


if __name__ == "__main__":
    main()
