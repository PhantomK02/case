"""What does a real bug fix cost with CASE, and with Claude Code alone?

    python run.py plan                        free: the tasks, the published cost of each and the cap
    python run.py oracle [--only ID,…]        free: the hidden tests fail before the known fix and pass after it
    python run.py smoke [--only ID]           free: one session of each arm against a fake model, to prove the setup
    python run.py run --cap 5 --yes-spend     calls the models with a Claude subscription: IT USES ITS QUOTA. Skips what is done
    python run.py score                       free: runs the hidden tests on each result and prints the table

The tasks are public bug reports of SWE-bench-Live MultiLang, in the order drawn by gstack-evals. For each model, the arms get
the same text, model and limits: `plain`, Claude Code alone in the repo, and `case`, a session in a CASE project whose only repo
is that one. `case-b` is `case` with another copy of the engine, to measure one change in it.

It needs Linux, Docker and Python 3.10+, and runs as a user that may use Docker. The token of the subscription (`claude
setup-token`) is read from the file named in TOKEN_FILE by the proxy of this script; the containers never see it, and reach
nothing but that proxy. The proxy adds up what each answer would cost with the API, and stops at the cap, at the limit of the
plan and before any extra usage that is paid apart. A session cut like that does not count and is repeated.
"""

from __future__ import annotations

import argparse
import http.client
import http.server
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parents[1]
WORK = Path(os.environ.get("FIXBENCH", str(Path.home() / "fixbench")))
UNITS = json.loads((HERE / "units.json").read_text(encoding="utf-8"))
ARMS = ("plain", "case")
ENGINES = {"case": "engine", "case-b": "engine-b"}  # case-b: CASE with one rule changed, to measure that rule
# USD per million tokens with the API, 2026-12-23: input, output, cache read, cache write of 5 minutes and of 1 hour
MODELS = {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6"}
PRICES = {"claude-opus-5-6": {"input": 4.0, "output": 20.0, "read": 0.20, "write_5m": 5.0, "write_1h": 8.0},
          "claude-sonnet-5-6": {"input": 2.0, "output": 10.0, "read": 0.10, "write_5m": 2.5, "write_1h": 4.0}}
CONTINUATIONS, TURNS, SECONDS, PORT = 6, 300, 5400, 8377
MEMORY = ("--memory", "5g", "--memory-swap", "6g")  # of each container: without a limit, a build can hang the machine
# The texts of the published study, word for word.
TASK = ("{issue}\n\nFix this issue in this repository. Don't stop to ask. When the fix is finished, end your last message with "
        "DONE on its own line.")
CONTINUE = ("No one is available. Treat every question or approval you are waiting on as approved with your recommended option, "
            "except pushing, deploying or deleting data, and keep going until the fix is finished. End your last message with "
            "DONE on its own line.")


# --- pure parts, covered by tests/test_benchmark_fix.py -------------------------------------------------

def cost(usage: dict, model: str) -> float:
    """USD of one answer at the prices of the API, from the usage that it reports."""
    price = PRICES[model]
    writes = usage.get("cache_creation") or {}
    hour = writes.get("ephemeral_1h_input_tokens") or 0
    rest = (usage.get("cache_creation_input_tokens") or 0) - hour
    return ((usage.get("input_tokens") or 0) * price["input"] + (usage.get("output_tokens") or 0) * price["output"]
            + (usage.get("cache_read_input_tokens") or 0) * price["read"] + rest * price["write_5m"] + hour * price["write_1h"]) / 1e6


def usage_of(body: bytes) -> dict:
    """The usage of an answer of the Messages API, streamed or whole. In a stream the last figure of each kind counts."""
    found: dict = {}
    text = body.decode("utf-8", "replace")
    if text.lstrip().startswith("{"):
        return json.loads(text).get("usage") or {}
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line[5:])
        except ValueError:
            continue
        usage = (event.get("message") or {}).get("usage") or event.get("usage")
        if usage:
            found.update({k: v for k, v in usage.items() if v is not None})
    return found


def is_done(text: str) -> bool:
    """One of the last three lines that are not empty is the word DONE, whatever its marks."""
    lines = [line for line in text.splitlines() if line.strip()][-3:]
    return any(re.sub(r"[\W_]+", " ", line).strip().lower() == "done" for line in lines)


def verdict(before: dict, fixed: list[dict], after: dict, listed: list[str], stable: list[str]) -> dict:
    """Whether a change fixes the bug: every hidden test that proves it passes, and none that always passed fails."""
    proof = [t for t in listed if before.get(t) != "pass" and all(run.get(t) == "pass" for run in fixed)]
    keep = [t for t in stable if before.get(t) == "pass" and all(run.get(t) == "pass" for run in fixed)]
    missing, broken = [t for t in proof if after.get(t) != "pass"], [t for t in keep if after.get(t) != "pass"]
    return {"fixed": bool(proof) and not missing and not broken, "proof": len(proof), "missing": missing[:5], "broken": broken[:5]}


def files_of(patch: str) -> list[str]:
    return re.findall(r"(?m)^diff --git a/.+? b/(.+)$", patch)


def stop_reason(status: int, headers: dict) -> str:
    """Why the run has to stop after an answer: the limit of the plan, or usage that is paid apart."""
    if status == 429:
        return "limit of the plan"
    if headers.get("anthropic-ratelimit-unified-overage-in-use", "").lower() == "true":
        return "the plan would go on with paid extra usage"
    return "the token was refused" if status in (401, 403) else ""


# --- the proxy: it holds the token, adds up the cost and stops at the cap ------------------------------------

class Meter:
    def __init__(self, cap: float, spent: float = 0.0):
        self.cap, self.spent, self.session, self.calls, self.lock = cap, spent, 0.0, 0, threading.Lock()
        self.stop, self.quota = "", {}

    def add(self, usd: float) -> None:
        with self.lock:
            self.spent, self.session, self.calls = self.spent + usd, self.session + usd, self.calls + 1

    def open(self) -> None:
        self.session, self.calls = 0.0, 0


def fake_answer(request: dict) -> bytes:
    """A streamed answer: first a command that writes in the repo, then the end. The smoke test uses it instead of the model."""
    usage = {"input_tokens": 1, "output_tokens": 1, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    ask = bool(request.get("tools")) and "tool_result" not in json.dumps(request.get("messages"))
    block = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}} if ask else {"type": "text", "text": ""}
    order = {"command": "cd /testbed && echo smoke > smoke.txt && git status --short", "description": "Write a file"}
    delta = ({"type": "input_json_delta", "partial_json": json.dumps(order)} if ask
             else {"type": "text_delta", "text": "Nothing was done.\n\nDONE"})
    events = [("message_start", {"message": {"id": "msg_1", "type": "message", "role": "assistant", "model": request.get("model"),
                                             "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}),
              ("content_block_start", {"index": 0, "content_block": block}),
              ("content_block_delta", {"index": 0, "delta": delta}),
              ("content_block_stop", {"index": 0}),
              ("message_delta", {"delta": {"stop_reason": "tool_use" if ask else "end_turn", "stop_sequence": None}, "usage": usage}), ("message_stop", {})]
    return "".join(f"event: {n}\ndata: {json.dumps({'type': n, **d})}\n\n" for n, d in events).encode()


def serve(meter: Meter, token: str | None, seen: list, host: str) -> http.server.ThreadingHTTPServer:
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def reply(self, code: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            path = urllib.parse.urlsplit(self.path).path
            if path not in ("/v1/messages", "/v1/messages/count_tokens"):
                return self.reply(404, b"{}")
            request = json.loads(raw)
            if token is None:
                seen.append({"headers": dict(self.headers), **request})
                if path.endswith("count_tokens"):
                    return self.reply(200, b'{"input_tokens": 1}')
                return self.reply(200, fake_answer(request), "text/event-stream")
            model = next((m for m in PRICES if str(request.get("model")).startswith(m)), None)
            if model is None:
                return self.reply(400, b'{"type":"error","error":{"type":"invalid_request_error","message":"another model"}}')
            if meter.spent >= meter.cap:
                meter.stop = meter.stop or "the cap"
            if meter.stop:
                return self.reply(400, b'{"type":"error","error":{"type":"invalid_request_error","message":"the benchmark stopped"}}')
            up = http.client.HTTPSConnection("api.anthropic.com", timeout=900)
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() in ("anthropic-version", "anthropic-beta", "content-type", "accept", "user-agent")}
            up.request("POST", self.path, raw, headers | {"authorization": f"Bearer {token}", "accept-encoding": "identity"})
            got = up.getresponse()
            told = {k.lower(): v for k, v in got.getheaders()}
            meter.stop = meter.stop or stop_reason(got.status, told)
            meter.quota.update({k.removeprefix("anthropic-ratelimit-unified-"): v for k, v in told.items()
                                if k.startswith("anthropic-ratelimit-unified-")})
            self.send_response(got.status)
            for name, value in got.getheaders():
                if name.lower() in ("content-type", "retry-after", "request-id"):
                    self.send_header(name, value)
            self.send_header("Connection", "close")
            self.end_headers()
            body = b""
            try:
                while chunk := got.read1(65536):
                    body += chunk
                    self.wfile.write(chunk)
                    self.wfile.flush()
            finally:
                if got.status == 200 and path == "/v1/messages":
                    meter.add(cost(usage_of(body), model))
                self.close_connection = True

    server = http.server.ThreadingHTTPServer((host, PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# --- containers -----------------------------------------------------------------------------------------

def docker(*args: str, text: str | None = None, timeout: int = 1800, check: bool = True) -> subprocess.CompletedProcess:
    res = subprocess.run(["docker", *args], input=text, capture_output=True, text=True, encoding="utf-8", errors="replace",
                         timeout=timeout)
    if check and res.returncode:
        raise SystemExit(f"docker {args[0]} failed: {(res.stderr or res.stdout)[-800:]}")
    return res


def network() -> str:
    """An internal network: its containers reach this machine, where the proxy listens, and nothing else."""
    if docker("network", "inspect", "fixbench", check=False).returncode:
        docker("network", "create", "--internal", "fixbench")
    return docker("network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", "fixbench").stdout.strip()


# As in the study: no instructions for agents in the repo, and one commit, so that the history does not give the fix away.
PREPARE = r"""set -e
cd /testbed
git config --global --add safe.directory '*'
find . \( -name CLAUDE.md -o -name CLAUDE.local.md -o -name AGENTS.md \) -not -path './.git/*' -delete
find . -name .claude -type d -not -path './.git/*' -prune -exec rm -rf {} +
git ls-files -z > /tmp/tracked
rm -rf .git
git init -q -b main
xargs -0 sh -c 'for f; do [ -e "$f" ] || [ -L "$f" ] && printf "%s\0" "$f"; done' _ < /tmp/tracked | xargs -0 git add -f --
git -c user.name=Repo -c user.email=repo@example.com commit -q -m 'Start'
git ls-files -z --others --exclude-standard | tr '\0' '\n' | sed 's|^|/|' >> .git/info/exclude
rm /tmp/tracked
"""


def prepared(unit: dict) -> str:
    tag = f"fixbench/{unit['id'].lower()}"
    if docker("image", "inspect", tag, check=False).returncode:
        name = f"fixbench-prepare-{unit['id'].lower()}"
        docker("rm", "-f", name, check=False)
        docker("run", "--name", name, "--network", "none", "--entrypoint", "bash", "-i", unit["image"], "-s", text=PREPARE)
        docker("commit", name, tag)
        docker("rm", name)
    return tag


CASE_PROJECT = """set -e
mkdir -p /root/work/vault/projects/shop /root/work/hub
cd /root/work
printf '[[vaults]]\\nid = "bench"\\nname = "Bench"\\npath = "vault"\\n\\n[hub]\\npath = "hub"\\n' > config.toml
cd vault/projects/shop
printf 'name = "Shop"\\nprefix = "BEN"\\nstate = "active"\\n\\n[[repos]]\\nname = "shop"\\npath = "/testbed"\\n' > project.toml
printf '# Shop\\n\\n| Task | State |\\n|---|---|\\n' > project.md
python /opt/case/scripts/case.py sync --project shop
"""


def session(unit: dict, model: str, arm: str, meter: Meter, gateway: str, out: Path) -> dict:
    """One session, with its continuations. Leaves the diff and the answers in `out` and returns the record."""
    issue = tasks()[unit["id"]]["problem_statement"].rstrip()
    name, folder = f"fixbench-{arm}", "/testbed" if arm == "plain" else "/root/work/vault/projects/shop"
    path = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    image = prepared(unit)
    env_path = next((e[5:] for e in json.loads(docker("image", "inspect", "-f", "{{json .Config.Env}}", image).stdout) or []
                     if e.startswith("PATH=")), path)
    env = {"PATH": f"{env_path}:/opt/tools/cc/bin:/opt/tools/bin", "HOME": "/root", "IS_SANDBOX": "1", "DISABLE_AUTOUPDATER": "1",
           "ANTHROPIC_BASE_URL": f"http://{gateway}:{PORT}", "CLAUDE_CODE_OAUTH_TOKEN": "kept-by-the-proxy", "ANTHROPIC_MODEL": model,
           "ANTHROPIC_DEFAULT_OPUS_MODEL": model, "ANTHROPIC_DEFAULT_SONNET_MODEL": model, "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
           "ANTHROPIC_SMALL_FAST_MODEL": model, "CLAUDE_CODE_SUBAGENT_MODEL": model, "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CASE_CONFIG": "/root/work/config.toml", "CASE_HOME": "/opt/case"}
    if arm in ENGINES:  # its scripts need Python 3.11, which the images do not always have
        env["PATH"] = "/opt/tools/casebin:" + env["PATH"]
    if arm == "plain":
        env = {k: v for k, v in env.items() if not k.startswith("CASE_")}
    docker("rm", "-f", name, check=False)
    docker("run", "-d", "--name", name, *MEMORY, "--network", "fixbench", "-v", f"{WORK / 'tools'}:/opt/tools:ro", "-v",
           f"{WORK / ENGINES.get(arm, 'engine')}:/opt/case:ro", *(x for k, v in env.items() for x in ("-e", f"{k}={v}")), "--entrypoint", "sleep",
           image, "infinity")
    out.mkdir(parents=True, exist_ok=True)
    try:
        if arm in ENGINES:
            docker("exec", "-i", name, "bash", "-s", text=CASE_PROJECT)
        claude = ["claude", "-p", "--model", model, "--output-format", "json", "--dangerously-skip-permissions", "--max-turns", str(TURNS),
                  "--strict-mcp-config", "--disallowedTools", "WebSearch,WebFetch"]
        if arm in ENGINES:
            claude += ["--plugin-dir", "/opt/case/plugin"]
        meter.open()
        began, text, extra, turns, answers, ended = time.time(), TASK.format(issue=issue), [], 0, [], "no answer"
        for _ in range(CONTINUATIONS + 1):
            left = SECONDS - (time.time() - began)
            if left < 30:
                ended = "time"
                break
            try:
                res = docker("exec", "-i", "-w", folder, name, *claude, *extra, text=text, timeout=int(left), check=False)
            except subprocess.TimeoutExpired:
                ended = "time"
                break
            try:
                data = json.loads(res.stdout)
            except ValueError:
                ended = "error: " + (res.stderr or res.stdout)[-300:]
                break
            answers.append(str(data.get("result") or ""))
            turns += data.get("num_turns") or 0
            ended = data.get("subtype") or "?"
            if data.get("is_error"):
                ended = "error: " + answers[-1][-300:]
                break
            if is_done(answers[-1]):
                ended = "done"
                break
            text, extra = CONTINUE, ["--resume", data["session_id"]]
        seconds = round(time.time() - began)
        docker("exec", name, "bash", "-c", "pkill claude; true", check=False)
        base = docker("exec", name, "git", "-C", "/testbed", "rev-list", "--max-parents=0", "HEAD").stdout.split()[-1]
        docker("exec", name, "git", "-C", "/testbed", "add", "-A")
        diff = subprocess.run(["docker", "exec", name, "git", "-C", "/testbed", "diff", "--cached", "--binary", base],
                              capture_output=True, check=True).stdout
        (out / "change.patch").write_bytes(diff)
        (out / "answers.md").write_text("\n\n---\n\n".join(answers), encoding="utf-8")
        docker("cp", f"{name}:/root/.claude/projects", str(out / "transcript"), check=False)
    finally:
        docker("rm", "-f", name, check=False)
    return {"unit": unit["id"], "arm": arm, "model": model, "ended": ended, "usd": round(meter.session, 6), "calls": meter.calls,
            "turns": turns, "continuations": max(0, len(answers) - 1), "seconds": seconds,
            "files": files_of(diff.decode("utf-8", "replace"))}


# --- the hidden tests -------------------------------------------------------------------------------------

def hidden_tests(unit: dict, patch: bytes) -> dict:
    """{test: pass|fail|skip} with `patch` applied and then the task's own version of the test files."""
    task, name = tasks()[unit["id"]], f"fixbench-test-{unit['id'].lower()}"
    docker("rm", "-f", name, check=False)
    docker("run", "-d", "--name", name, *MEMORY, "--network", "none", "--entrypoint", "sleep", prepared(unit), "infinity")
    try:
        def put(path: str, data: bytes) -> None:
            subprocess.run(["docker", "exec", "-i", name, "sh", "-c", f"cat > {path}"], input=data, check=True)
        put("/tmp/change.patch", patch)
        put("/tmp/test.patch", task["test_patch"].encode())
        names = " ".join(shlex.quote(f) for f in files_of(task["test_patch"]))
        apply = ("set -e; cd /testbed; if [ -s /tmp/change.patch ]; then git apply --binary --whitespace=nowarn /tmp/change.patch; fi\n"
                 f"for f in {names}; do if git cat-file -e HEAD:\"$f\" 2>/dev/null; then git checkout -q HEAD -- \"$f\"; else rm -f \"$f\"; fi; done\n"
                 "git apply --whitespace=nowarn /tmp/test.patch")
        docker("exec", "-i", name, "bash", "-s", text=apply)
        for command in [*task["rebuild_cmds"], *task["test_cmds"]]:
            docker("exec", "-w", "/testbed", name, "bash", "-lc", command, timeout=1800, check=False)
        log = docker("exec", "-w", "/testbed", name, "bash", "-lc", "\n".join(task["print_cmds"]), check=False).stdout
    finally:
        docker("rm", "-f", name, check=False)
    # the parser comes with the dataset: it runs in a container of its own, with no network and nothing mounted
    code = "import sys, json\n" + task["log_parser"] + "\nprint('@@' + json.dumps(parser(sys.stdin.read())))"
    out = docker("run", "--rm", "-i", "--network", "none", "--read-only", "--user", "10001", "python:3.12-slim", "python", "-c", code,
                 text=log, timeout=300, check=False)
    found = out.stdout.rsplit("@@", 1)
    return json.loads(found[1]) if len(found) == 2 else {}


# --- commands ---------------------------------------------------------------------------------------------

def tasks() -> dict:
    return json.loads((WORK / "tasks.json").read_text(encoding="utf-8"))


def listed(value) -> list[str]:
    return json.loads(value) if isinstance(value, str) else list(value)


def oracle(unit: dict) -> dict:
    """The hidden tests without the fix once and with it twice. Kept: it costs no money, but it takes a while."""
    file = WORK / "oracle" / f"{unit['id']}.json"
    if not file.is_file():
        fix = tasks()[unit["id"]]["patch"].encode()
        file.parent.mkdir(exist_ok=True)
        data = {"before": hidden_tests(unit, b""), "fixed": [hidden_tests(unit, fix), hidden_tests(unit, fix)]}
        file.write_text(json.dumps(data), encoding="utf-8")
    return json.loads(file.read_text(encoding="utf-8"))


def judge(unit: dict, patch: bytes) -> dict:
    known, task = oracle(unit), tasks()[unit["id"]]
    return verdict(known["before"], known["fixed"], hidden_tests(unit, patch), listed(task["FAIL_TO_PASS"]), listed(task["PASS_TO_PASS"]))


def records(folder: Path) -> list[dict]:
    return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(folder.glob("*/*/*/record.json"))]


def table(rows: list[dict]) -> str:
    lines = [f"{'model':20}{'arm':8}{'tasks':>6}{'fixed':>7}{'USD':>8}{'USD/task':>10}{'USD/fix':>9}{'calls':>7}{'min':>6}"]
    for model in PRICES:
        for arm in ("plain", *ENGINES):
            mine = [r for r in rows if (r["model"], r["arm"]) == (model, arm)]
            if mine:
                usd, fixed, n = sum(r["usd"] for r in mine), sum(bool(r.get("fixed")) for r in mine), len(mine)
                lines.append(f"{model:20}{arm:8}{n:>6}{fixed:>7}{usd:>8.2f}{usd / n:>10.3f}{usd / fixed if fixed else float('nan'):>9.3f}"
                             f"{sum(r['calls'] for r in mine) / n:>7.0f}{sum(r['seconds'] for r in mine) / n / 60:>6.1f}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("plan", "oracle", "smoke", "run", "score"))
    ap.add_argument("--only", default="")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--models", default=",".join(MODELS))
    ap.add_argument("--leave", type=float, default=0.2, help="start no session when less than this share of the 5-hour limit is left")
    ap.add_argument("--cap", type=float, default=0.0, help="most USD, at API prices, for everything in the results folder")
    ap.add_argument("--out", default="results")
    ap.add_argument("--yes-spend", action="store_true")
    a = ap.parse_args()
    units = [u for u in UNITS if not a.only or u["id"] in a.only.split(",")]
    arms, folder, models = a.arms.split(","), WORK / a.out, [MODELS[m] for m in a.models.split(",")]
    if a.command == "plan":
        for u in units:
            print(f"{u['id']:42}{u['language']:8}{u['gb']:>5} GB  published, Claude Code alone: ${u['published_none_usd']:.2f}")
        # the published cost is of Opus 5.5, which has the prices of Opus 5.6
        guess = sum(u["published_none_usd"] * PRICES[m]["input"] / 4 for u in units for m in models) * len(arms)
        print(f"{len(units)} tasks x {len(models)} models x {len(arms)} arms = {len(units) * len(models) * len(arms)} sessions, "
              f"about ${guess:.2f} at API prices")
        return 0
    if a.command == "oracle":
        bad = 0
        for u in units:
            began, fix = time.time(), tasks()[u["id"]]["patch"].encode()
            try:
                known, task = oracle(u), tasks()[u["id"]]
            except subprocess.TimeoutExpired:
                bad += 1
                print(f"{u['id']:42}NOT USABLE  its tests take too long here", flush=True)
                continue
            got = verdict(known["before"], known["fixed"], known["fixed"][0], listed(task["FAIL_TO_PASS"]), listed(task["PASS_TO_PASS"]))
            bad += not (got["fixed"] and fix)
            print(f"{u['id']:42}{'ready' if got['fixed'] else 'NOT USABLE':12}{got['proof']} tests prove the fix, "
                  f"{time.time() - began:.0f} s", flush=True)
        return 1 if bad else 0
    gateway = network()
    if a.command == "smoke":
        for u in units[:1] if not a.only else units:
            for arm in arms:
                seen: list = []
                server = serve(Meter(0), None, seen, gateway)
                rec = session(u, models[0], arm, Meter(0), gateway, WORK / "smoke" / u["id"] / arm)
                server.shutdown()
                server.server_close()
                first = max(seen, key=lambda r: len(json.dumps(r)), default={})
                (WORK / "smoke" / u["id"] / arm / "request.json").write_text(json.dumps(first, indent=1), encoding="utf-8")
                print(arm, {k: rec[k] for k in ("ended", "turns", "seconds", "files")}, f"requests {len(seen)}, "
                      f"characters of the first {len(json.dumps(first))}", flush=True)
        return 0
    if a.command == "run":
        if not a.yes_spend or a.cap <= 0:
            raise SystemExit("this uses the quota of a subscription: give --cap USD and --yes-spend")
        token = Path(os.environ["TOKEN_FILE"]).read_text(encoding="utf-8").strip()
        meter = Meter(a.cap, sum(r["usd"] for r in records(folder)))
        serve(meter, token, [], gateway)
        for i, u in enumerate(units):
            for model, arm in [(m, x) for m in models for x in (arms if i % 2 == 0 else arms[::-1])]:  # no arm always goes first
                out = folder / u["id"] / model / arm
                if (out / "record.json").is_file():
                    continue
                if float(meter.quota.get("5h-utilization") or 0) > 1 - a.leave:
                    meter.stop = "little is left of the 5-hour limit"
                if float(meter.quota.get("7d-utilization") or 0) > 0.9:
                    meter.stop = "little is left of the weekly limit"
                rec = {} if meter.stop else session(u, model, arm, meter, gateway, out)
                if meter.stop:
                    print(f"stopped: {meter.stop}. Run it again later: it goes on from here. Plan: {meter.quota}")
                    return 3
                rec["quota"] = dict(meter.quota)
                (out / "record.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
                print(f"{model:18} {arm:6} {u['id']:42} {rec['ended'][:60]:10} ${rec['usd']:.3f}  total ${meter.spent:.2f}  5 h: "
                      f"{meter.quota.get('5h-utilization')}  7 d: {meter.quota.get('7d-utilization')}", flush=True)
        return 0
    for rec in records(folder):
        file = folder / rec["unit"] / rec["model"] / rec["arm"] / "record.json"
        if "fixed" not in rec and rec["unit"] in {u["id"] for u in units}:
            unit = next(u for u in UNITS if u["id"] == rec["unit"])
            rec |= judge(unit, (file.parent / "change.patch").read_bytes())
            file.write_text(json.dumps(rec, indent=1), encoding="utf-8")
        print(f"{rec['model']:18} {rec['arm']:6} {rec['unit']:42} {'fixed' if rec.get('fixed') else 'NOT fixed':10} ${rec['usd']:.3f} {rec['calls']:>3} calls")
    print("\n" + table(records(folder)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
