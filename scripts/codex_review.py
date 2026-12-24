"""Codex as the other model family: one read-only `codex exec` turn, with the sandbox of the system around it.

agy has no sandbox, so CASE puts its safety hook in front of it. Codex has one: a permission profile that the system
enforces (Codex 0.138 or newer). The profile only lets it read the project, its repos, the shared folders and the files
attached. CASE proves it before each turn, with a command that uses no model: if it can read a file it should not, or
cannot read one that it should, there is no turn.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

# What leaks.is_secret_file knows, as globs. Examples such as .env.example fall with them.
_SECRETS = ("**/.env", "**/.env.*", "**/*.env", "**/id_rsa", "**/id_dsa", "**/id_ecdsa", "**/id_ed25519", "**/.netrc",
            "**/.pypirc", "**/*.key", "**/*.pem", "**/*.p12", "**/*.pfx", "**/.aws/credentials", "**/.ssh/**")
# In any case: `.ENV` is the same file on Windows and macOS, and holds the same on Linux.
SECRET_GLOBS = tuple("".join(f"[{c}{c.upper()}]" if c.isalpha() else c for c in g) for g in _SECRETS)
SCAN_DEPTH = 8  # folders down that Codex looks for those names before each command
PROBE_TIMEOUT = 60


def codex_command() -> list[str] | None:
    """How to run codex: CASE_CODEX (a path, for tests) or codex on PATH."""
    override = os.environ.get("CASE_CODEX", "").strip()
    if override:
        return [sys.executable, override] if override.endswith(".py") else [override]
    found = shutil.which("codex")
    if not found:
        return None
    if os.name == "nt" and not found.lower().endswith(".exe"):
        # npm installs a .cmd, and cmd.exe would break the quotes of the profile: run what it runs.
        script, node = Path(found).parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js", shutil.which("node")
        return [node, str(script)] if node and script.is_file() else None
    return [found]


def own_files(cmd: list[str]) -> list[Path]:
    """Codex's own program: on Linux it runs again inside the sandbox, so the sandbox has to see it."""
    program = Path(cmd[-1]).resolve()
    package = next((p for p in program.parents if p.name == "@openai"), None)
    if package:  # npm: the script and the real program are in different packages of this folder
        return [package]
    beside = [program.parent.parent / name for name in ("codex-path", "codex-resources")]
    return [program, *(p for p in beside if p.is_dir())]


def overrides(cmd: list[str], read: list[Path], web: bool = False) -> list[str]:
    """The `-c` options: nothing readable but `read` and the system's minimum, nothing writable, no network."""
    def table(items: dict[str, str]) -> str:
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}={json.dumps(v)}" for k, v in items.items()) + "}"
    folder = table({".": "read", **{g: "deny" for g in SECRET_GLOBS}})
    rules = ['":root"="deny"', '":minimal"="read"', f"glob_scan_max_depth={SCAN_DEPTH}", f'":workspace_roots"={folder}']
    # The real paths, which are the ones the system checks (macOS: /var is /private/var; Windows: USERNA~1).
    folders = dict.fromkeys(p.resolve() for p in read)
    rules += [f"{json.dumps(p.as_posix(), ensure_ascii=False)}={folder}" for p in folders]
    rules += [f'{json.dumps(p.as_posix(), ensure_ascii=False)}="read"' for p in own_files(cmd) if p not in folders]
    values = ['default_permissions="case"', "permissions.case.filesystem={" + ",".join(rules) + "}",
              "permissions.case.network.enabled=false", 'approval_policy="never"',
              f'web_search="{"live" if web else "disabled"}"', 'shell_environment_policy.inherit="core"',
              "project_doc_max_bytes=0", "features.hooks=false", "features.apps=false", "features.multi_agent=false"]
    if os.name == "nt":
        values.append('windows.sandbox="mxc"')  # the only one that enforces this profile without an administrator
    return [x for v in values for x in ("-c", v)]


def _probe_script(folder: Path, inside: Path, outside: Path) -> list[str]:
    """A command that says what the sandbox lets it do, one word per answer."""
    reads = (("READS", inside), ("LEAKS", outside), ("SECRETS", folder / ".env"))
    if os.name == "nt":  # not cmd.exe: it breaks paths with & or parentheses
        def quoted(path: Path) -> str:
            return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", str(path)) + "'"
        script = folder / "probe.ps1"
        lines = [f"try {{ $null = Get-Content -LiteralPath {quoted(p)} -TotalCount 1 -ErrorAction Stop; '{word}' }} catch {{}}"
                 for word, p in reads]
        lines += [f"try {{ Set-Content -LiteralPath {quoted(folder / 'written')} x -ErrorAction Stop; 'WRITES' }} catch {{}}", "'END'"]
        script.write_text("\n".join(lines), encoding="utf-8-sig")
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    script = folder / "probe.sh"
    lines = [f"cat {shlex.quote(str(p))} >/dev/null 2>&1 && echo {word}" for word, p in reads]
    lines += [f"(echo x > {shlex.quote(str(folder / 'written'))}) 2>/dev/null && echo WRITES", "echo END", ""]
    script.write_text("\n".join(lines), encoding="utf-8")
    return ["/bin/sh", str(script)]


def probe(cmd: list[str], options: list[str], cwd: Path, folder: Path, inside: Path) -> str | None:
    """Why the sandbox cannot be trusted here, or None if it reads what it should and nothing else."""
    outside, secret = folder.parent / f"{folder.name}.outside", folder / ".env"
    try:
        secret.write_text("CASE: the sandbox must not read this file either\n", encoding="utf-8")
        outside.write_text("CASE: the sandbox must not read this file\n", encoding="utf-8")
        res = subprocess.run([*cmd, "sandbox", "-P", "case", *options, "--", *_probe_script(folder, inside, outside)],
                             cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "its sandbox did not answer"
    finally:
        outside.unlink(missing_ok=True)
        secret.unlink(missing_ok=True)
    said = set(res.stdout.split())
    if "END" not in said:
        lines = [line for line in (res.stderr or res.stdout).strip().splitlines() if not line.startswith("WARNING")]
        return f"its sandbox did not start: {lines[-1][:300] if lines else 'no output'}"
    wrong = [text for word, text in (("LEAKS", "read outside the project"), ("SECRETS", "read files that hold secrets"),
                                     ("WRITES", "write")) if word in said]
    if wrong:
        return "its sandbox lets it " + " and ".join(wrong)
    return None if "READS" in said else "its sandbox does not let it read the project"


def _events(stdout: str) -> list[dict]:
    out = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            out.append(event)
    return out


def _error(events: list[dict], stderr: str) -> str:
    for event in reversed(events):
        if event.get("type") in ("turn.failed", "error"):
            found = event.get("error")
            if text := (found.get("message") if isinstance(found, dict) else found) or event.get("message"):
                return str(text)[:300]
    return (stderr.strip().splitlines() or ["no answer"])[-1][:300]


def turn(cmd: list[str], model: str, prompt: str, cwd: Path, read: list[Path], folder: Path, inside: Path,
         env: dict[str, str], timeout: int, web: bool = False) -> tuple[str, str]:
    """One turn. Returns (answer, end of the report); no answer means that Codex could not give a complete one."""
    options = overrides(cmd, [*read, folder], web)
    problem = probe(cmd, options, cwd, folder, inside)
    if problem:
        return "", f"error={problem}"
    started = time.time()
    res = subprocess.run([*cmd, "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
                          "--json", "-m", model, *options, "-"],
                         cwd=cwd, env=env, input=prompt, capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=timeout)
    events = _events(res.stdout)
    done = next((e for e in reversed(events) if e.get("type") == "turn.completed"), None)
    said = [str(item.get("text") or "") for e in events if e.get("type") == "item.completed"
            and isinstance(item := e.get("item"), dict) and item.get("type") == "agent_message"]
    answer = next((text.strip() for text in reversed(said) if text.strip()), "")
    usage = (done or {}).get("usage")
    counts = [usage.get(k) for k in ("input_tokens", "output_tokens")] if isinstance(usage, dict) else []
    tokens = sum(n for n in counts if isinstance(n, int))
    report = f"tokens={tokens or '?'} seconds={round(time.time() - started, 1)}"
    if res.returncode or done is None or not answer:
        return "", f"{report} error={' '.join(_error(events, res.stderr).split())}"
    return answer, report
