"""CASE PreToolUse hook: keeps a session inside its project.

The project comes from CASE_PROJECT (set by the workspace settings and by TARS). Allowed:
  - read and write: the project folder, its repos, the system temp folder and the session's Claude memory;
  - read only: the CASE engine.
Everything else is blocked, as are shell commands that name other projects, dangerous commands and the
project's own `deny` rules. shell_reader.py tells the words of a command from the text it carries (a commit message,
a search pattern, a heredoc); a command it cannot read gets the strict search over its whole text. Exit code 2 blocks the call; the reason goes to stderr, where the agent reads it.
With CASE_READONLY=1 (external reviewers run by `case.py ask`) nothing may be written and no shell runs.

It is a guard rail, not a sandbox: a shell command can still reach paths it does not spell out.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import shlex
import sys
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import shell_reader as sh  # noqa: E402
from case_core import (  # noqa: E402
    ENGINE, LIVE_STATUS_DIR_NAME, CaseError, Project, claude_memory_dir, find_project, hub_dir, is_within,
    load_shared, load_vaults, scan,
)

READ_TOOLS = {"Read", "Glob", "Grep", "NotebookRead"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}

DOWNLOADED = "running a script downloaded from the internet (to read a download as data, use `python -c` or a script file)"
SYSTEM = "system-level command"
DESTRUCTIVE_PUSH = "destructive git push (mirror or remote delete)"
DESTRUCTIVE_INFRA = "destructive infrastructure command"
RAW_DEVICE = "writing directly to a device"
IGNORED = ("`git clean` with -x or -X also deletes what git ignores, such as `.env` or a local database, and nothing brings it "
           "back. Look with `git clean -ndx` and delete by name what is left over, or ask the user to run it")
PIPED_DOWNLOAD = r"\b(curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b[^|]*\|\s*(sh|bash|zsh|iex|invoke-expression|python)\b"
ALWAYS = [
    (r"\brm\b[^|;&]*\s(?:-[a-z]*r[a-z]*|--recursive)\b[^|;&]*\s(/\*?|~|\$home|[a-z]:/?|/(?:etc|usr|bin|sbin|lib|lib64|var|boot|sys|proc|dev)/?|[a-z]:/(?:windows|program\s*files(?:\s*\(x86\))?)/?)(?=\s|$)",
     "deleting a whole drive, home or system folder"),
    (r"\bgit\b[^|;&]*?\bpush\b[^|;&]*\s(--force\b|-[a-z]*f[a-z]*\b|--force-with-lease\b|\+\S)", "force push"),
    (r"\bgit\b[^|;&]*?\bpush\b[^|;&]*\s(--mirror\b|--delete\b|-[a-z]*d[a-z]*\b|:\S+)", DESTRUCTIVE_PUSH),
    (PIPED_DOWNLOAD, DOWNLOADED),
    (r"\b(iex|invoke-expression)\b[^\n]*(\b(iwr|irm|curl|wget|invoke-webrequest|invoke-restmethod)\b|downloadstring)", DOWNLOADED),
    (r"\bgit(\s+-\S+(\s+[^\s-]\S*)?)*\s+clean\b(?![^\n|;&]*\s(-[a-df-z]*n|--dry-run))[^\n|;&]*\s-[a-df-z]*x", IGNORED),
    (r"\b(mkfs|format\s+[a-z]:|diskpart|shutdown|reboot)\b", SYSTEM),
    (r"\bdd\b[^|;&]*\bof=/dev/(?!null\b|zero\b|stdout\b|stderr\b)\S+", RAW_DEVICE),
    (r"\b(?:terraform|tofu)(?:\s+-chdir=\S+|\s+-chdir\s+\S+|\s+-\S+)*\s+(?:destroy\b|apply\b[^|;&]*\s-destroy\b)", DESTRUCTIVE_INFRA),
    (r"\bkubectl\b[^|;&]*\bdelete\b(?![^|;&]*--dry-run)[^|;&]*(?<!-f)\s+(?:ns|namespace|namespaces|all|--all)(?=\s|$|/)", DESTRUCTIVE_INFRA),
    (r"\baws\b[^|;&]*\bs3\s+rm\b(?![^|;&]*--dryrun)[^|;&]*\s--recursive\b", DESTRUCTIVE_INFRA),
    (r"\baws\b[^|;&]*\bs3\s+rb\b[^|;&]*\s--force\b", DESTRUCTIVE_INFRA),
    (r"(^|[\s;|&])(cat|type|get-content|gc)\s+[^\n]*(\.env\b(?!\.(example|sample|template|dist)\b)|id_rsa|\.ssh/|credentials)", "reading secrets"),
]
WRITE_VERBS = re.compile(
    r"(^|[\s;|&(])(rm|del|erase|rmdir|rd|mv|move|ren|rename|cp|copy|remove-item|move-item|rename-item|set-content"
    r"|add-content|out-file|clear-content|new-item|copy-item|robocopy|xcopy|truncate|tee|touch|mkdir|md)(\s|$)"
    r"|sed\s+-i|>{1,2}(?!&)",  # a redirection to a file; 2>&1 and >&2 only join streams
    re.I,
)
# Absolute paths in a shell command: drive paths, ~/..., and POSIX paths with at least two segments (so that
# Windows switches like /E are not taken for paths). /dev/null and NUL are always fine.
ABS_PATH = re.compile(r"(?<![\w.])(?:[a-zA-Z]:/|~/|/[\w.-]+/)[^\s\"'|;&<>()]*")
HARMLESS = {"/dev/null", "/dev/stdout", "/dev/stderr"}
# Words of a shell command, split on blanks and shell operators; quoted words are kept whole.
PATH_WORD = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s|;&<>()=]+")
WRITE_WORDS = {"rm", "del", "erase", "rmdir", "rd", "mv", "move", "ren", "rename", "cp", "copy", "remove-item",
               "move-item", "rename-item", "set-content", "add-content", "out-file", "clear-content", "new-item",
               "copy-item", "robocopy", "xcopy", "truncate", "tee", "touch", "mkdir", "md"}
COPY_WORDS = {"cp", "copy", "copy-item"}  # they only read their sources
CONTENT_WORDS = {"tee", "out-file", "set-content", "add-content"}  # through a pipe they get text, not file names
GIT_FILE_VERBS = {"checkout", "restore", "reset", "mv", "rm"}
GIT_WRITES = GIT_FILE_VERBS | {"add", "commit", "switch", "merge", "rebase", "pull", "clean", "apply", "cherry-pick",
                               "revert", "am"}
# Global options of git that take their value as a separate word. The last ones change which repo a commit goes to.
GIT_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env", "--attr-source"}
GIT_ELSEWHERE = {"--git-dir", "--work-tree", "--namespace"}
GIT_LOOKS = {"status", "diff", "log", "show", "branch", "rev-parse"}
# Subagents of the plugin that only report. Claude Code names them in `agent_type`; in the main session or in
# Antigravity nothing tells which skill is acting.
REVIEWERS = {"case:code-reviewer", "case:refuter", "case:red-team"}
REVIEWER_GIT = GIT_LOOKS | {"blame", "cat-file", "check-ignore", "describe", "diff-files", "diff-index", "diff-tree", "for-each-ref",
                            "grep", "ls-files", "ls-tree", "merge-base", "name-rev", "range-diff", "rev-list", "shortlog", "version"}
REVIEWER_WORDS = {"ln", "dd", "patch", "unlink", "chmod", "chown", "install", "shred", "-delete", "-fprint", "-fprintf"}
REVIEWER_REASON = "this agent only reports: it writes nothing but temporary files. Put it in your answer instead"
SELF_SEAL = re.compile(r"(?:case\.py|casectl)\b.*\bseal\b.*--app", re.I)
SECRET_REASON = "it holds secrets, and this project keeps them from agents ([gates] secrets). Ask the user what you need to know"
# With [gates] secrets, every shell command that names a secret file is blocked, except these metadata-only commands.
SECRET_META_OK = {"ls", "dir", "gci", "get-childitem", "gi", "get-item", "stat", "test", "[", "[[",
                  "basename", "dirname", "realpath", "readlink", "chmod"}
SECRET_GIT_OK = {"check-ignore", "status", "ls-files", "add", "rm", "commit"}
# Options of `git log` that never show what is in a file. A list of the ones that do is never complete: `-1p`, `--patc`…
GIT_LOG_NAMES_ONLY = re.compile(
    r"-(?:\d+|n\d*|s|i|E|F)|--(?:oneline|graph|decorate|all|branches|tags|remotes|follow|reverse|merges|no-merges|"
    r"first-parent|full-history|abbrev-commit|no-patch|stat|shortstat|numstat|summary|name-only|name-status|"
    r"no-color|format|pretty|date|since|until|after|before|author|committer|grep|max-count|skip|diff-filter)(?:=.*)?", re.S)
ENV_DUMP_PROGS = {"env", "printenv", "export", "declare", "typeset", "set"}
FIND_NAME_FLAGS = {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename"}
FIND_UNSAFE_PIPE = {"xargs", "parallel", "sh", "bash", "zsh", "dash", "ash", "ksh", "while", "read"}
DOCKER_GLOBAL_VAL = {"-H", "--host", "--context", "--config", "-c", "-l", "--log-level"}
COMPOSE_VAL = {"--env-file", "-f", "--file", "-p", "--project-name", "--profile", "--project-directory"}
UV_RUN_VAL = {"--env-file", "--with", "--with-editable", "--with-requirements", "--python", "-p", "--directory",
              "--project", "--package", "--extra", "--group", "--only-group", "--no-group", "-m", "--module", "--script"}
URL_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)
SENDS = {"curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod"}
# Folders of the project that are never deleted whole: nothing else keeps a copy of them.
KNOWLEDGE = ("tasks", "research", "journal", "notes")
DELETES = {"rm", "del", "erase", "rmdir", "rd", "remove-item"}
LISTS = {"ls", "dir", "gci", "get-childitem", "gi", "get-item"}
# PowerShell's ways to say "this folder", which mean the same as `$PWD`.
HERE = re.compile(r"\$?\(\s*(?:get-location|gl|pwd|\$pwd)\s*\)(?:\.(?:provider)?path\b)?|\$pwd\.(?:provider)?path\b", re.I)
RUNS_ANOTHER = {"xargs", "timeout", "nice", "ionice", "stdbuf", "cmd"}
FIND_RUN = {"-exec", "-execdir", "-ok", "-okdir"}
FIND_ALL = FIND_RUN | {"-type", "-mindepth", "-maxdepth", "-depth", "-delete", "-print", "-print0"}  # none chooses by name
CODE_DELETES = re.compile(r"\b(?:rmtree|rmsync|rimraf|rm_rf|rmdir(?:sync)?|fs\.rm)\s*\(\s*(?:[\w.]*path\(\s*)?r?[\"']([^\"'\n]+)[\"']", re.I)
CASE = r"(?:case\.py|casectl(?:\.cmd)?)[\"',\s]+"
ACCEPT = re.compile(CASE + r"accept\b", re.I)
USER_ONLY = re.compile(
    CASE + r"(init|update|trust|evaluate|holdout|history\b[^\n;|&]*\s[\"']?--(?:on|restore)|seal\b[^\n;|&]*\s[\"']?--man\w*)\b",
    re.I,
)
HIDDEN_COMMIT = re.compile(r"\bgit\b[^\n;|&]*\bcommit\b", re.I)
CODE_CLOSES = re.compile(r"\b(status|review|in_progress)\b.{0,80}\bdone\b", re.I | re.S)
DONE_LINE = re.compile(r"(?im)^\s*status:\s*[\"']?done\b")
SETTINGS_NAMES = {".claude", ".agents", "claude.md", "claude.local.md", "gemini.md", "gemini.local.md", "project.toml"}
# Inline code (python -c, a heredoc): the words that may be paths, calls that list a folder, and calls that write.
CODE_WORD = re.compile(r"[^\s\"'`;|&<>()=,\[\]{}]+")
CODE_ROOT = re.compile(r"(walk|listdir|scandir|glob|iterdir|readdir(sync)?|chdir|path|rmtree)\s*\(\s*r?[\"'](/|\\\\)[\"']", re.I)
CODE_WRITE = re.compile(r"[\"'][rwax]?[bt]?[wax+][bt+]*[\"']|write|unlink|remove|rename|replace\(|rmtree|shutil|os\.system"
                        r"|subprocess", re.I)
CODE_RUNS_INPUT = re.compile(r"\b(exec|eval|compile|system|popen|subprocess|spawn\w*|execsync)\b", re.I)
# Python or JavaScript that starts no other program cannot run a command: the text that names one is just text.
CODE_STARTS = re.compile(r"subprocess|system|popen|\b(exec|eval|spawn)\w*|child_process|check_(output|call)|getoutput"
                         r"|__import__|importlib|\bpty\b|shell|`", re.I)
SCRIPT_FILE = re.compile(r"\.(py|js|mjs|cjs|ts|rb|php)$", re.I)
CODE_SYSTEM = re.compile(r"[\"']\s*(sudo\s+)?(mkfs|diskpart|shutdown|reboot)\b", re.I)

PROTECTED_REASON = (".case/ is written only by case.py; project.toml, CLAUDE.md, GEMINI.md, their .local.md, .claude/ and .agents/ are the project's settings and only "
                    "the user changes them. Show the user the exact change instead (for project.toml, the TOML to add).")
ACCEPT_REASON = ("only the user accepts a task: ask them to run `case.py accept --task <ID>` in their own terminal, or "
                 "to edit the file. Leave it in `review`")
READONLY_REASON = ("this is a read-only session (CASE_READONLY): no writing and no shell. Read files with your file "
                   "tools; what needs a command (diffs, git log, test results) is in your brief; put what you would "
                   "write in your answer instead")

# The rule behind each reason, for the record of blocks. A reason may quote the command, so only these names are kept.
RULE_STARTS = (  # first: what follows these is a path of the call, which may say anything
    ("reading outside", "outside the project"), ("writing outside", "outside the project"), ("the command reaches outside", "outside the project"),
    ("this command may write outside", "outside the project"), ("the code lists a folder outside", "outside the project"),
    ("the command names another project", "another project"), ("it would delete", "delete the project's data or a repo"),
)
RULES = (
    (SECRET_REASON, "secrets"), ("it would commit a secret", "commit with a secret"),
    ("deleting a whole drive", "delete a drive or home folder"), ("force push", "force push"),
    (DESTRUCTIVE_PUSH, "destructive git push"), (DESTRUCTIVE_INFRA, "destructive infrastructure command"),
    (RAW_DEVICE, "system command"), (DOWNLOADED, "downloaded script"),
    (IGNORED, "git clean of ignored files"), (SYSTEM, "system command"), ("reading secrets", "secrets"),
    ("the hook failed", "error in the hook"),
    ("only the user accepts", "accept a task"), ("only the user runs", "command only for the user"),
    ("an evaluation may cost", "command only for the user"), (READONLY_REASON, "read-only session"), (PROTECTED_REASON, "project settings"),
    ("this command loads", "secrets"), ("checks each commit for secrets", "commit with a secret"),
    ("commits only sealed code", "commit without a seal"), ("a reviewer does not seal", "reviewer that writes"),
    (REVIEWER_REASON, "reviewer that writes"),
    ("session", "session in the wrong folder"),
)
RECORD: tuple[Path, list[str]] | None = None  # set by Guard.from_request(): where blocks are noted, and the project's own rules
RECORD_MAX = 200_000  # bytes; then the older half goes
GIT_BASH = False  # set by main() for each call
FOLD = str.lower if os.name == "nt" or sys.platform == "darwin" else (lambda s: s)  # both ignore case in paths


# --- recording & blocking ----------------------------------------------------------------------------

def note_block(reason: str) -> None:
    """Add the date and the rule to .case/blocks.jsonl, never the command, which may hold a secret."""
    if RECORD is None:
        return
    file, own = RECORD
    try:
        mine = next((f"project rule: {text}" for text in own if reason.startswith(f"project rule: {text}")), None)
        known = next((name for start, name in RULE_STARTS if reason.startswith(start)), None)
        rule = mine or known or next((name for part, name in RULES if part in reason), "other")
        file.parent.mkdir(exist_ok=True)
        if file.exists() and file.stat().st_size > RECORD_MAX:
            lines = file.read_text(encoding="utf-8").splitlines(keepends=True)
            file.write_text("".join(lines[len(lines) // 2:]), encoding="utf-8")
        with file.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"date": date.today().isoformat(), "rule": rule}, ensure_ascii=False) + "\n")
    except Exception:  # a record that cannot be kept never changes what the hook decides
        pass


def block(reason: str) -> None:
    note_block(reason)
    sys.stderr.write(f"Blocked by the CASE safety hook: {reason}\n")
    sys.exit(2)


# --- path and command parsing helpers ----------------------------------------------------------------

def temp_folder(text: str) -> str:
    """In Git Bash, `/tmp` is the user's temporary folder. Only there: for Python or PowerShell it is `C:/tmp`."""
    return re.sub(r"^/tmp(?=/|$)", lambda _: tempfile.gettempdir().replace("\\", "/"), text) if GIT_BASH else text


def norm(text: str) -> str:
    """Forward slashes, Git Bash /c/... turned into c:/..., and lower case on Windows."""
    text = str(text).replace("\\", "/")
    if os.name == "nt":
        text = re.sub(r"(^|[\s\"'=(])/([a-zA-Z])/", r"\1\2:/", text)
    return FOLD(text)


def resolve(raw: str, cwd: Path) -> Path:
    s = temp_folder(str(raw).replace("\\", "/"))
    m = re.match(r"^/([a-zA-Z])/(.*)$", s)
    if m and os.name == "nt":
        s = f"{m.group(1)}:/{m.group(2)}"
    p = Path(os.path.expanduser(s))
    return (p if p.is_absolute() else cwd / p).resolve()


def expand(text: str, variables: dict[str, str]) -> str:
    """$NAME, ${NAME}, $env:NAME and %NAME% with the values known here; the unknown ones stay as they are."""
    def value(m: re.Match) -> str:
        name = next(g for g in m.groups() if g)
        found = variables.get(name, os.environ.get(name))
        if found is None and name == "CASE_HOME":
            found = str(ENGINE)
        if found is None and name == "HOME":
            found = os.path.expanduser("~")
        return m.group() if found is None else found
    return re.sub(r"\$\{(\w+)\}|\$env:(\w+)|\$(\w+)|%(\w+)%", value, text, flags=re.I)


def git_call(words: list[str], at: Path) -> tuple[str, list[str], Path, set[str]] | None:
    """(verb, its arguments, folder it runs in, global options given) of a git command, or None if it is not one."""
    i = next((n for n, t in enumerate(words) if sh.base(t) == "git"), -1)
    if i < 0:
        return None
    folder, given = at, {m.group(1) for w in words[:i] if (m := re.match(r"^(GIT_\w+)=", w))}
    i += 1
    while i < len(words) and words[i].startswith("-"):
        flag, joined, value = words[i].partition("=")
        separate = flag in GIT_VALUE_FLAGS and not joined
        if separate:
            value = words[i + 1] if i + 1 < len(words) else ""
        if flag in ("-C", "--work-tree") and value:
            folder = resolve(value, folder)
        given.add("alias" if flag in ("-c", "--config-env") and value.lower().startswith("alias.") else flag)
        i += 2 if separate else 1
    return (words[i] if i < len(words) else ""), words[i + 1:], folder, given


def braces(text: str) -> list[str]:
    """`{a,b}/c` as the shell expands it: `a/c` and `b/c`."""
    m = re.search(r"(?<!\$)\{([^{}]*,[^{}]*)\}", text)
    return [w for part in m.group(1).split(",") for w in braces(text[:m.start()] + part + text[m.end():])] if m else [text]


def wildcards(token: str, at: Path, hidden: bool) -> list[Path]:
    """The files a word may name, with its braces and wildcards expanded as the shell would. PowerShell's `*` also takes
    the names that start with a dot (`hidden`)."""
    found = []
    for name in braces(token):
        path = resolve(name, at)
        there = [Path(p) for p in glob.iglob(str(path), include_hidden=hidden)] if re.search(r"[*?\[]", name) else []
        found += there or [path]
    return found


def name_tests(args: list[str]) -> list[tuple[bool, str, str]]:
    """The tests of `find` that choose by name: (denied, `name` or `path`, pattern)."""
    found = []
    for i, a in enumerate(args[:-1]):
        if a in FIND_RUN:
            break
        if m := re.fullmatch(r"-i?(name|path|wholename)", a):
            found.append((args[i - 1] in ("!", "-not") if i else False, "name" if m.group(1) == "name" else "path", args[i + 1]))
    return found


def without_excluded(words: list) -> list:
    """The words of a command without the names it is told to leave out (`--exclude=.env`, `zip … -x .env`)."""
    kept, skip = [], ""
    for w in words:
        text = w.text.lower()
        if skip and (skip == "all" and not text.startswith("-") or skip == "one"):
            skip = "" if skip == "one" else skip
            continue
        skip = ""
        if re.match(r"^--?(exclude|filter|ignore)", text):
            skip = "" if "=" in text else "one"
        elif text == "-x" and kept and sh.base(kept[0].text) == "zip":
            skip = "all"
        else:
            kept.append(w)
    return kept


def sent_files(words: list[str]) -> list[str]:
    """The files whose content curl, wget or Invoke-WebRequest send or read as config."""
    found = []
    for i, w in enumerate(words):
        following = words[i + 1] if i + 1 < len(words) else ""
        if re.fullmatch(r"-[TK]|--upload-file|--config|--(post|body)-file|-infile", w if w in ("-T", "-K") else w.lower()):
            found.append(following)
        elif m := re.match(r"^(?:-[TK]|--(?:upload|post|body)-file=|--config=|-infile:)(.+)$", w):
            found.append(m.group(1))
        elif re.match(r"^(-[dF]|--(data|form|json|url-query)\b)", w) or i and re.match(
                r"^-[a-zA-Z]*[dF]$|^--(data|form|json|url-query)[a-z-]*$", words[i - 1]):
            if m := re.search(r"(?:^|[=dF]|^[\w.-]+)[@<]([^;,]+)", w):
                found.append(m.group(1))
    return [f.strip("\"'") for f in found if f]


def find_runs(c) -> list[str]:
    """What `find … -exec <command> {} ;` runs, as one command per folder it starts from, with that folder for `{}`."""
    words = [w.text for w in c.words]
    h = sh.head(c)
    if h >= len(words) or sh.base(words[h]) != "find":
        return []
    starts = []
    for w in words[h + 1:]:
        if w.startswith("-") or w in ("(", "!"):
            break
        starts.append(w)
    runs, inside = [], None
    for w in words[h + 1:]:
        if inside is None:
            inside = [] if w in ("-exec", "-execdir", "-ok", "-okdir") else None
        elif w in (";", "+", "\\;"):
            runs.append(inside)
            inside = None
        else:
            inside.append(w)
    runs += [inside] if inside else []
    return [" ".join(shlex.quote(w.replace("{}", start.rstrip("/") + "/_")) for w in run)
            for run in runs for start in starts or ["."]]


def session_output(req: dict) -> list[Path]:
    """This session's own transcript and the long tool results Claude Code saves next to it. Only this session's:
    the folder also holds the project's other sessions."""
    session, transcript = str(req.get("session_id") or ""), str(req.get("transcript_path") or "")
    if not re.fullmatch(r"[A-Za-z0-9-]{8,}", session) or not transcript:
        return []
    path = Path(transcript).resolve()
    if path.stem != session or not is_within(path, Path.home().resolve() / ".claude" / "projects"):
        return []
    return [path, path.with_suffix("")]


def glob_base(pattern: str) -> str | None:
    """The folder where a glob pattern starts to look, if it is not simply the one it is run from."""
    s = str(pattern).replace("\\", "/")
    parts = s.split("/")
    if ".." in parts:  # as far up as it may go: `**` can be no folder at all, and any other wildcard is one folder
        up = parts[:len(parts) - parts[::-1].index("..")]
        return "/".join("x" if re.search(r"[*?\[{]", p) else p for p in up if p != "**")
    if not re.match(r"^([a-zA-Z]:/|/|~/)", s):
        return None
    cut = re.search(r"[*?\[{]", s)
    return s[: cut.start()] if cut else s


def names(cmd: str, path: Path) -> bool:
    return re.search(re.escape(norm(path).rstrip("/")) + r"(?=$|[/\s\"';|&)])", cmd) is not None


def globbed(token: str) -> str:
    """`../pay*/x` reads the folder `..`: the fixed part before the first wildcard."""
    fixed = re.split(r"[*?\[]", token, maxsplit=1)[0]
    return token if fixed == token or not re.search(r"[/\\]", fixed) else re.sub(r"[^/\\]*$", "", fixed)


def always(text: str, downloads: bool = True) -> None:
    for pattern, reason in ALWAYS:
        if (downloads or pattern != PIPED_DOWNLOAD) and re.search(pattern, norm(text), re.I):
            block(reason)


def code_of(c) -> list[str]:
    return [w.text for w in c.words if w.kind == "code"] + [d.body for d in c.heredocs if d.kind == "code"]


def prints_variables(c) -> bool:
    words = [w.text for w in c.words]
    h = sh.head(c)
    if h >= len(words):
        return "env" in words
    if any(w.kind == "shell" and re.search(r"\b(echo|printf)\b.*\$\{?[A-Za-z_]|\bprintenv\b", w.text) for w in c.words):
        return True
    name, args = sh.base(words[h]), words[h + 1:]
    if name in ("echo", "printf"):
        return any(re.search(r"\$\{?!?[A-Za-z_]", a) for a in args)
    if name == "set":
        return not args or any(re.match(r"^-[a-z]*[xv]|^(xtrace|verbose)$", a) for a in args)
    return name == "printenv" or name in ("export", "declare", "typeset") and (
        not args or any(re.match(r"^-[a-zA-Z]*p", a) for a in args))


def reads_stdin(c, position: int) -> bool:
    """Whether this interpreter runs what it gets through the pipe: no script, module or inline code given."""
    if c.heredocs:  # its input is the heredoc, checked as code
        return False
    rest = [w.text for w in c.words[position + 1:]]
    while rest:
        arg = rest.pop(0)
        if arg in ("-", "/dev/stdin"):
            return True
        if arg in ("-W", "-X"):
            rest = rest[1:]
        elif arg == "-m" or arg in sh.CODE_FLAGS or not arg.startswith("-"):
            return False
    return True


def check_download(c, every: list) -> None:
    position, run = sh.runner(c)
    if not run:
        return
    def fetches(cmds: list) -> bool:
        return any(w.kind == "path" and sh.base(w.text) in sh.FETCHERS for x in cmds for w in x.words)
    inside = sh.flatten([s for w in [*c.words, *c.inputs] for s in w.subs])
    if fetches(inside):
        block(DOWNLOADED)
    before = [x for x in every[:every.index(c)] if x.pipeline == c.pipeline and x is not c]
    code = " ".join(w.text for w in c.words if w.kind == "code")
    if fetches(before) and (run in sh.SHELLS or reads_stdin(c, position) or CODE_RUNS_INPUT.search(code)):
        block(DOWNLOADED)


def write_kind(c) -> tuple[bool, bool, bool]:
    """(writes files, only reads its sources, changes files of a git repo)"""
    words = [w.text.lower() for w in c.words if w.kind == "path"]
    verbs = WRITE_WORDS.intersection(words)
    in_place = bool({"sed", "gsed", "perl"} & {sh.base(t) for t in words}) and any(
        re.match(r"^-[a-z]*i|^--in-place", t) for t in words)
    git = "git" in {sh.base(t) for t in words}
    return bool(verbs) or in_place, bool(verbs) and verbs <= COPY_WORDS, git and bool(GIT_WRITES.intersection(words))


def find_whole_starts(args: list[str]) -> list[str]:
    """The folders `find` starts from, when nothing in it chooses which files."""
    n = next((i for i, a in enumerate(args) if a.startswith("-") or a in ("(", "!")), len(args))
    end = next((i for i, a in enumerate(args) if a in FIND_RUN), len(args))
    chosen = any(a.startswith("-") and a not in FIND_ALL and args[i + 1:i + 2] != ["*"] for i, a in enumerate(args[:end]))
    return [] if chosen else args[:n] or ["."]


def ps_only_names(args: list[str]) -> list[str]:
    """PowerShell's -Include and -Filter: the names it is limited to."""
    found, inside = [], False
    for a in args:
        if a.startswith("-"):
            inside = bool(re.match(r"^-(inc|fil(t|$))", a.lower()))
            a = a.partition(":")[2]
        found += [n.strip("\"' ") for n in a.split(",") if n.strip("\"' ")] if inside else []
    return found


def plain_command(raw: str) -> str:
    return " ".join(re.sub(r"[\"',]", " ", norm(raw)).split())


def _colon_parts(token: str) -> list[str]:
    """Split `src:dst` or `rev:path` tokens (such as `docker -v .env:/x`) without splitting a Windows drive `C:`."""
    if ":" not in token or URL_SCHEME.match(token):
        return [token]
    head = token[:2] if len(token) >= 2 and token[0].isalpha() and token[1] == ":" else ""
    parts = token[len(head):].split(":")
    return [p for p in ([head + parts[0], *parts[1:]] if head else parts) if p]


def _option_value_ids(words: list, flags: set[str], stop_at: str = "") -> set[int]:
    """Word ids of the values passed to any option in `flags` (both `--flag val` and `--flag=val`)."""
    exempt: set[int] = set()
    for i, w in enumerate(words):
        if stop_at and w.text == stop_at:
            break
        flag, eq, _ = w.text.partition("=")
        if eq and flag in flags:
            exempt.add(id(w))
        elif w.text in flags and i + 1 < len(words):
            exempt.add(id(words[i + 1]))
    return exempt


def _options(args: list[str]) -> list[str]:
    """The options among `args`, up to `--`."""
    return [a for a in args[:args.index("--") if "--" in args else None] if a.startswith("-")]


def _dumps_env(tokens: list[str]) -> bool:
    """Whether a launched sub-command appears to print environment variables."""
    if not tokens:
        return True
    bases = [sh.base(t) for t in tokens]
    joined = " ".join(tokens)
    if any(b in ENV_DUMP_PROGS for b in bases) or re.search(r"/proc/[^\s/]+/environ", joined):
        return True
    if bases[0] in ("echo", "printf") and any(re.search(r"\$\{?!?[A-Za-z_]", t) for t in tokens[1:]):
        return True
    if any(b in sh.SHELLS for b in bases) and re.search(r"\b(env|printenv|set|export)\b|\$\{?[A-Za-z_]", joined):
        return True
    if "node" in bases and any(re.match(r"^(-[pe]|--(print|eval)\b)", t) for t in tokens):
        return True
    if any(b in sh.INTERPRETERS for b in bases) and re.search(r"\b(environ|getenv|process\.env|ENV)\b", joined):
        return True
    return False


def _skip_flags(words: list, texts: list[str], value_flags: set[str]) -> int:
    """Index of the first positional word in `words`, skipping flags (and values for `value_flags`)."""
    i = 0
    while i < len(texts):
        t = texts[i]
        if t == "--":
            return i + 1
        if t.startswith("-"):
            i += 2 if ("=" not in t and t in value_flags) else 1
            continue
        return i
    return len(texts)


def _secret_exempt_ids(c, prog: str, at: Path, values: dict, seen: list) -> set[int]:
    """Word ids in `c.words` allowed to name a secret file (metadata queries or env-file process loaders)."""
    h = sh.head(c)
    rest = c.words[h + 1:]
    texts = [expand(w.text, values) for w in rest]
    if prog == "git":
        call = git_call([expand(w.text, values) if w.kind == "path" else "_" for w in c.words], at)
        if call and (call[0] in SECRET_GIT_OK
                     or call[0] == "log" and all(GIT_LOG_NAMES_ONLY.fullmatch(a) for a in _options(call[1]))):
            return {id(w) for w in c.words}
        return set()
    if prog == "find":
        if any(t in FIND_RUN for t in texts):
            return set()
        later = [x for x, *_ in seen if x.pipeline == c.pipeline and x is not c]
        if any({sh.base(w.text) for w in x.words} & FIND_UNSAFE_PIPE for x in later):
            return set()
        # `cat $(find . -name .env)`: what it finds goes to another command.
        for x, *_ in seen:
            if any(s is c for w in x.words for s in w.subs):
                holder = sh.head(x)
                if holder >= len(x.words) or sh.base(x.words[holder].text) not in SECRET_META_OK:
                    return set()
        return _option_value_ids(rest, FIND_NAME_FLAGS)
    if prog in ("docker", "docker-compose"):
        if prog == "docker-compose":
            sub, sub_words, sub_texts = "compose", rest, texts
        else:
            idx = _skip_flags(rest, texts, DOCKER_GLOBAL_VAL)
            sub = texts[idx] if idx < len(texts) else ""
            sub_words, sub_texts = rest[idx + 1:], texts[idx + 1:]
        if sub == "compose":
            act_i = _skip_flags(sub_words, sub_texts, COMPOSE_VAL)
            action = sub_texts[act_i] if act_i < len(sub_texts) else ""
            if action in ("", "config", "convert"):
                return set()
            if action in ("run", "exec") and _dumps_env(sub_texts[act_i + 1:]):
                return set()
            return _option_value_ids(sub_words[:act_i], {"--env-file"})
        if sub == "run":
            ep = [sub_texts[i + 1] if "=" not in t and i + 1 < len(sub_texts) else t.partition("=")[2]
                  for i, t in enumerate(sub_texts) if t == "--entrypoint" or t.startswith("--entrypoint=")]
            if any(sh.base(e) in ENV_DUMP_PROGS for e in ep) or _dumps_env(sub_texts):
                return set()
            return _option_value_ids(sub_words, {"--env-file"})
        return set()
    if prog == "node":
        if any(re.match(r"^(-[pe]|--(print|eval)\b)", t) for t in texts):
            return set()
        if _skip_flags(rest, texts, {"--env-file", "--env-file-if-exists", "-r", "--require", "--import"}) >= len(texts):
            return set()
        return _option_value_ids(rest, {"--env-file", "--env-file-if-exists"})
    if prog == "uv":
        idx = _skip_flags(rest, texts, {"--directory", "--project", "--config-file", "--cache-dir"})
        if idx >= len(texts) or texts[idx] != "run":
            return set()
        run_words, run_texts = rest[idx + 1:], texts[idx + 1:]
        cmd_i = _skip_flags(run_words, run_texts, UV_RUN_VAL)
        if _dumps_env(run_texts[cmd_i:]):
            return set()
        return _option_value_ids(run_words[:cmd_i], {"--env-file"})
    if prog == "npx":
        pkg_i = _skip_flags(rest, texts, {"-p", "--package", "-c", "--call"})
        if pkg_i >= len(texts) or texts[pkg_i].split("@", 1)[0] not in ("dotenv", "dotenv-cli"):
            return set()
        pkg_words, pkg_texts = rest[pkg_i + 1:], texts[pkg_i + 1:]
        if "--" not in pkg_texts:
            return set()
        dash = pkg_texts.index("--")
        if _dumps_env(pkg_texts[dash + 1:]):
            return set()
        return _option_value_ids(pkg_words[:dash], {"-e", "--env"})
    return set()


# --- Guard -------------------------------------------------------------------------------------------

@dataclass
class Guard:
    tool: str
    data: dict
    cwd: Path
    project: Project | None
    slug: str
    home_dir: Path
    repos: list[Path]
    temp: Path
    write_roots: list[Path]
    read_roots: list[Path]
    foreign: list[Path]
    protected: list[Path]
    reviewer: str
    where: str
    readonly: bool
    gates_on: frozenset[str]

    @classmethod
    def from_request(cls, req: dict, tool: str, data: dict, cwd: Path, argv: list[str]) -> Guard | None:
        """Build the session guard from a hook request, or return None if a lost session ran its `cd` back."""
        global RECORD
        try:
            vaults = load_vaults()
            shared = load_shared()
            hub = hub_dir()
        except CaseError as exc:
            block(str(exc))
        temp = Path(tempfile.gettempdir()).resolve()
        shared_read = [s.path for s in shared]
        shared_write = [s.path for s in shared if s.access == "write"]
        projects, _ = scan(vaults)

        if "--hub" in argv:
            # The hub reads every project and writes only in its own folder.
            project, slug, repos = None, "the hub", []
            home_dir, wrong_folder = hub, "hub sessions must start in the hub folder (python scripts/case.py hub)."
            write_roots = [hub, temp, claude_memory_dir(hub), *shared_write]
            read_roots = [*write_roots, ENGINE, *[v.path for v in vaults], *shared_read]
            foreign: list[Path] = []
            protected = [hub / ".claude", hub / ".agents", hub / "CLAUDE.md", hub / "CLAUDE.local.md"]
        else:
            slug = os.environ.get("CASE_PROJECT", "").strip()
            if not slug:  # fall back to the workspace the session runs in
                here = next((p for p in projects if is_within(cwd, p.dir)), None)
                if here is None:
                    block("CASE_PROJECT is not set and this folder is not a project workspace. "
                          "Open the session from the project's workspace (case.py workspace --project <slug>).")
                slug = here.slug
            try:
                project = find_project(slug, vaults)
            except CaseError as exc:
                block(str(exc))
            RECORD = project.dir / ".case" / "blocks.jsonl", [r.text for r in project.rules]
            repos = [r.path for r in project.repos]
            home_dir = project.dir
            wrong_folder = f"this session's folder is not part of project '{slug}'. Start it from the project's workspace."
            write_roots = [project.dir, *repos, temp, claude_memory_dir(project.dir), *shared_write]
            read_roots = [*write_roots, ENGINE, *shared_read]
            # Other projects, their repos, other vaults and the hub are always off limits, even inside an allowed
            # root (for example, a vault kept under the temp folder).
            own = [project.dir, *repos]
            # The engine stays readable even when it is also another project's repo (the project that develops
            # CASE): it is never a write root, so leaving it out of `foreign` only lets sessions read and run it.
            foreign = [d for p in projects if p.slug != slug for d in (p.dir, *(r.path for r in p.repos))
                       if not any(is_within(o, d) or is_within(d, o) for o in own) and not is_within(d, ENGINE)]
            foreign += [v.path for v in vaults if not is_within(project.dir, v.path)]
            foreign += [claude_memory_dir(p.dir) for p in projects if p.slug != slug]
            foreign += [hub]
            # Briefs that case.py ask leaves for other projects' reviewers, and other projects' live status.
            foreign += [temp / "case-gemini" / p.slug for p in projects if p.slug != slug]
            foreign += [temp / LIVE_STATUS_DIR_NAME / f"{p.slug}.json" for p in projects if p.slug != slug]
            # The project's settings are the user's: an agent that could edit them could remove this hook or plant
            # a command that `case.py verify` would later run outside it.
            protected = [project.dir / ".claude", project.dir / ".agents", project.dir / "CLAUDE.md",
                         project.dir / "CLAUDE.local.md", project.dir / "GEMINI.md", project.dir / "GEMINI.local.md",
                         project.dir / "project.toml", project.dir / ".case"]
            foreign += [v.path / "holdout" for v in vaults]  # tests agents do not see, also before the folder exists
        foreign += [v.history for v in vaults if v.history]  # old versions of every project of the vault
        reviewer = str(req.get("agent_type") or "") if project else ""
        if reviewer not in REVIEWERS:
            reviewer = ""
        read_roots += session_output(req)
        readonly = os.environ.get("CASE_READONLY", "").strip() == "1"
        # A shell `cd` moves the session's folder, also to folders it may only read (the engine, a shared folder): it
        # goes on working there, because every path is checked against the same roots. Anywhere else it must come back.
        # The hub reads the vaults, but does not work from inside them.
        lost = (not any(is_within(cwd, root) for root in read_roots)
                or (project is None and any(is_within(cwd, v.path) for v in vaults) and not is_within(cwd, hub))
                or any(is_within(cwd, other) or is_within(other, cwd) for other in foreign))
        if lost:
            back = re.fullmatch(r"\s*(?:cd|Set-Location)\s+(\"[^\"$`]+\"|'[^']+'|[^\s\"'$`;|&<>()]+)\s*", str(data.get("command", "")))
            if readonly:
                block(wrong_folder)
            if not (tool in SHELL_TOOLS and back and is_within(resolve(back.group(1).strip("\"'"), cwd), home_dir)):
                block(f'{wrong_folder} If a `cd` left it here, come back with only: cd "{home_dir.as_posix()}"')
            return None
        return cls(
            tool=tool, data=data, cwd=cwd, project=project, slug=slug, home_dir=home_dir, repos=repos, temp=temp,
            write_roots=write_roots, read_roots=read_roots, foreign=foreign, protected=protected, reviewer=reviewer,
            where=f"project '{slug}'" if project else slug, readonly=readonly,
            gates_on=project.gates if project else frozenset(),
        )

    # --- path and policy predicates ------------------------------------------------------------------

    def writable(self, path: Path) -> bool:
        if not self.reviewer:
            return any(is_within(path, root) for root in self.write_roots)
        if self.reviewer == "case:refuter" and self.project and path.parent == self.project.dir / "research" and path.name.endswith("-refutation.md"):
            return True
        return is_within(path, self.temp) and not any(
            is_within(path, d) for d in ([self.project.dir, *self.repos] if self.project else []))

    def refuse_secret(self, path: Path) -> None:
        from leaks import is_secret_file
        if is_secret_file(path):
            block(f"{path.name} is off limits: {SECRET_REASON}")

    def refuse_secrets(self, token: str, at: Path) -> None:
        for path in wildcards(token, at, hidden=self.tool == "PowerShell"):
            self.refuse_secret(path)

    def check_path(self, raw: str | None, roots: list[Path], verb: str) -> None:
        if not raw:
            return
        path = resolve(raw, self.cwd)
        # A folder that contains another project (the temp folder holding its Gemini briefs, a vault root) is
        # off limits too: a search or a listing there would reach into it.
        if (any(is_within(path, other) or is_within(other, path) for other in self.foreign)
                or not any(is_within(path, root) for root in roots)):
            block(f"{verb} outside {self.where} is not allowed: {raw}")

    def is_protected(self, path: Path) -> bool:
        return any(is_within(path, p) for p in self.protected)

    def in_memory(self, path: Path) -> bool:
        return is_within(path, claude_memory_dir(self.home_dir))

    def is_setting(self, path: Path) -> bool:
        """The project's settings, by path or, inside the project, by name. Those of its repos are ordinary files."""
        if self.in_memory(path):
            return False
        if self.is_protected(path):
            return True
        return is_within(path, self.home_dir) and any(
            part.lower() in SETTINGS_NAMES for part in path.parts[len(self.home_dir.parts):])

    def is_precious(self, path: Path) -> bool:
        """What no command deletes whole: a folder that holds the settings, the knowledge base or a repo."""
        keep = [*self.protected, self.home_dir]
        if self.project:
            keep += [self.project.dir / "project.md", *(self.project.dir / name for name in KNOWLEDGE),
                     *self.repos, *(r / ".git" for r in self.repos)]
        return any(is_within(k, path) for k in keep)

    def is_task(self, path: Path) -> bool:
        return bool(self.project and is_within(path, self.project.dir / "tasks") and path.suffix.lower() == ".md")

    def reaches_foreign(self, path: Path, listing: bool) -> bool:
        return any(is_within(path, other) or (listing and is_within(other, path)) for other in self.foreign)

    def paths(self, words: list, values: dict) -> list[str]:
        """What each word may point to: the word, the value of an option and, in PowerShell, each list item."""
        found = []
        for w in words:
            text = expand(w.text, values)
            pieces = [text] + ([text.split("=", 1)[1]] if "=" in text else [])
            pieces += re.findall(r"\$\{\w+:?[-=+]([^}]*)\}", text)  # ${NAME:-default}
            found += pieces + (text.split(",") if self.tool == "PowerShell" and "," in text else [])
        return [f for f in found if f and f not in HARMLESS]

    # --- dispatch ------------------------------------------------------------------------------------

    def check(self) -> None:
        if self.tool in READ_TOOLS:
            self.check_read()
        elif self.tool in WRITE_TOOLS:
            self.check_write()
        elif self.tool in SHELL_TOOLS:
            self.check_shell()

    def check_read(self) -> None:
        asked = self.data.get("file_path") or self.data.get("notebook_path") or self.data.get("path")
        self.check_path(asked, self.read_roots, "reading")
        if "secrets" in self.gates_on and self.tool != "Glob":  # Glob only gives names
            if any(n.startswith(".") and fnmatch.fnmatchcase(".env", n)
                   for n in braces(re.split(r"[/\\]", str(self.data.get("glob") or ""))[-1])):
                self.refuse_secret(Path(".env"))
            for raw in (asked, self.data.get("glob")):
                if raw and not str(raw).startswith("!"):
                    self.refuse_secret(resolve(str(raw), self.cwd))
        if self.tool == "Glob":
            for one in braces(str(self.data.get("pattern") or "").replace("$", "x")):  # here `$` is a letter, not a variable
                if (base := glob_base(one)) is not None:
                    self.check_path(str(resolve(base, resolve(str(asked), self.cwd) if asked else self.cwd)),
                                    self.read_roots, "reading")

    def check_write(self) -> None:
        if self.readonly:
            block(READONLY_REASON)
        raw = self.data.get("file_path") or self.data.get("notebook_path")
        self.check_path(raw, self.write_roots, "writing")
        if raw and self.is_protected(resolve(raw, self.cwd)):
            block(PROTECTED_REASON)
        if raw and self.reviewer and not self.writable(resolve(raw, self.cwd)):
            block(REVIEWER_REASON)
        if raw and "done" in self.gates_on and self.is_task(resolve(raw, self.cwd)):
            self.check_task_edit(resolve(raw, self.cwd))

    def check_task_edit(self, path: Path) -> None:
        from gates import becomes_done
        if self.tool == "Write":
            text = str(self.data.get("content", ""))
        else:
            # Tools of other hosts whose arguments are not known here: their whole text is what may be written.
            if "raw_text" in self.data and DONE_LINE.search(str(self.data["raw_text"])):
                block(ACCEPT_REASON)
            text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") if path.is_file() else ""
            for edit in self.data.get("edits") or [self.data]:
                old, new = (str(edit.get(k, "")).replace("\r\n", "\n") for k in ("old_string", "new_string"))
                text = text.replace(old, new, -1 if edit.get("replace_all") else 1) if old else text or new
        if becomes_done(path, text):
            block(ACCEPT_REASON)

    def check_shell(self) -> None:
        if self.readonly:  # no allowlist makes a shell read-only: read-only sessions get no shell at all
            block(READONLY_REASON)
        command = str(self.data.get("command", ""))
        try:
            if self.tool == "PowerShell":
                command = HERE.sub("$PWD", HERE.sub("$PWD", command))
            commands = sh.read(command, powershell=self.tool == "PowerShell")
        except (sh.ShellError, RecursionError):
            commands = None
        if commands is None:
            self.strict_shell(command)
        else:
            self.read_shell(command, commands, self.cwd)

    # --- shell checks --------------------------------------------------------------------------------

    def check_user_only(self, text: str) -> None:
        if m := USER_ONLY.search(text):
            cmd_name = m.group(1).split()[0]
            if cmd_name.lower() == "seal":
                block("only the user runs `casectl seal --manual`: ask them to, in their own terminal, or run "
                      "`casectl ask --role code_review --task <ID>` first")
            block(f"only the user runs `casectl {cmd_name}`: ask them to, in their own terminal")
        for repo in (self.project.repos if self.project else []):
            if repo.eval and re.search(rf"(^|[ /]){re.escape(plain_command(repo.eval.command))}( |$)", plain_command(text)):
                block("an evaluation may cost money, so only the user starts it: ask them to run `casectl evaluate <ID>` in "
                      "their own terminal")

    def strict_shell(self, command: str) -> None:
        """The whole text is suspect: used when the command could not be read."""
        cmd = norm(command)
        if ACCEPT.search(cmd):
            block(ACCEPT_REASON)
        self.check_user_only(cmd)
        if self.reviewer and (WRITE_VERBS.search(cmd) or SELF_SEAL.search(cmd)):
            block(f"this command could not be read, and {REVIEWER_REASON}")
        if "secrets" in self.gates_on:
            if HIDDEN_COMMIT.search(cmd):
                block("this project checks each commit for secrets, and this command could not be read: run `git commit` "
                      "alone, with a simple message")
            for token in PATH_WORD.findall(command):
                self.refuse_secret(resolve(token.strip("\"'"), self.cwd))
        if "seal" in self.gates_on and HIDDEN_COMMIT.search(cmd):
            block("this project commits only sealed code, and this command could not be read: run `git commit` alone, "
                  "with a simple message")
        if re.search(r"(^|[\s;|&(])(" + "|".join(DELETES) + r")\s", cmd) and not re.search(r"\bgit\s+rm\b", cmd):
            for token in PATH_WORD.findall(command):
                if token.strip("\"'") and not token.startswith("-"):
                    self.refuse_delete(token.strip("\"'"), self.cwd)
        if WRITE_VERBS.search(cmd) or re.search(r"\bgit\b[^|;&]*\b(checkout|restore|reset|mv|rm)\b", cmd):
            for token in PATH_WORD.findall(command):
                token = token.strip("\"'")
                if token and self.is_protected(resolve(token, self.cwd)):
                    block(PROTECTED_REASON)
            if re.search(r"(^|[\s/\"'])(\.claude|\.agents|(claude|gemini)(\.local)?\.md|project\.toml)([\s/\"';|&)]|$)", cmd):
                block(PROTECTED_REASON)
        for pattern, reason in ALWAYS:
            if re.search(pattern, cmd, re.I):
                block(reason)
        for rule in (self.project.rules if self.project else []):
            for pattern in rule.deny:
                if re.search(pattern, cmd, re.I):
                    block(f"project rule: {rule.text}" + (f". Instead: {rule.hint}" if rule.hint else ""))
        for other in self.foreign:
            if names(cmd, other):
                block(f"the command names another project or vault ({other.name}); stay inside {self.where}")
        # Relative and absolute path-like words: none may point into another project, nor to a folder that
        # contains one (`..`, the vault root, a drive), since the command could then reach it.
        for token in PATH_WORD.findall(command):
            token = token.strip("\"'")
            if not token or token in HARMLESS or not re.search(r"[/\\~]|^\.\.?$", token):
                continue
            path = resolve(token, self.cwd)
            if any(is_within(path, other) or is_within(other, path) for other in self.foreign):
                block(f"the command reaches outside {self.where} ({token}); stay inside it")
        if WRITE_VERBS.search(cmd):
            self._strict_write_targets(command)

    def _strict_write_targets(self, raw_cmd: str) -> None:
        # Any path-like word of a writing command must be writable, except read-only paths that are not the
        # target of a redirection (a script run from the engine, for example). A copy or move into a
        # read-only folder is a known gap: the engine is a git repo, so it can be undone.
        targets = {m.group(2) for m in re.finditer(r">{1,2}(?!&)\s*([\"']?)([^\s\"';|&<>]+)", raw_cmd)}
        for token in PATH_WORD.findall(raw_cmd):
            token = token.strip("\"'")
            if (not token or token in HARMLESS or token.startswith("-") or re.fullmatch(r"/[A-Za-z]{1,4}", token)
                    or not (re.search(r"[/\\~]|^\.\.?$", token) or token in targets)):
                continue
            path = resolve(token, self.cwd)
            if any(is_within(path, other) for other in self.foreign):
                block(f"this command may write outside {self.where}: {token}")
            if any(is_within(path, root) for root in self.write_roots):
                continue
            if token in targets or not any(is_within(path, root) for root in self.read_roots):
                block(f"this command may write outside {self.where}: {token}")

    def read_shell(self, command: str, commands: list, start: Path) -> None:
        """Check a command that could be read. `start` is the folder it runs in."""
        every = sh.flatten(commands)
        self._check_dangerous_and_rules(command, every)
        self._check_foreign_text(command)
        seen = self._resolve_commands(every, start)

        for c, at, values in seen:
            expanded = " ".join(re.sub(r"[;|&]", "_", expand(w.text, values)) for w in c.words if w.kind != "text")
            self.check_user_only(norm(expanded))
            shells = (find_runs(c) or [w.text for w in c.words if w.kind == "shell"]) + [d.body for d in c.heredocs if d.kind == "shell"]
            for inner in shells:
                try:
                    self.read_shell(expand(inner, values), sh.read(inner, powershell=self.tool == "PowerShell"), at)
                except (sh.ShellError, RecursionError):
                    self.strict_shell(inner)
            for token in self.paths([w for w in [*c.words, *c.inputs, *c.outputs] if w.kind == "path"], values):
                if re.search(r"[/\\~]|^\.\.?$", token) and self.reaches_foreign(resolve(globbed(token), at), listing=True):
                    block(f"the command reaches outside {self.where} ({token}); stay inside it")
            for code in code_of(c):
                self.check_code(code, at)

        if self.reviewer:
            self.check_reviewer(seen)
        self.check_writes(seen)
        self.check_deletes(seen)
        if "done" in self.gates_on:
            self.check_done(seen)
        if self.gates_on & {"seal", "secrets"}:
            self.check_commit(seen)
        if "secrets" in self.gates_on:
            self.check_secrets(seen)

    def _check_dangerous_and_rules(self, command: str, every: list) -> None:
        """1. Dangerous commands, user-only commands and project `deny` rules, over words (not carried text)."""
        runs_text = any(
            run in sh.SHELLS or (run and reads_stdin(c, pos))
            for c in every for pos, run in [sh.runner(c)]
        )
        # What the project's own rules see: the whole command or, if it carries text, everything but that text.
        kept = command
        if not runs_text and any(p.kind == "text" for c in every for p in [*c.words, *c.heredocs]):
            kept = "\n".join(" ".join([w.text for w in [*c.words, *c.outputs, *c.inputs] if w.kind != "text"]
                                      + [d.body for d in c.heredocs if d.kind != "text"]) for c in every)

        visible, last = "", None
        for c in every:
            if c.marker:
                continue
            words = [w.text if not re.search(r"\s", w.text) else "_" for w in c.words if w.kind == "path"]
            visible += (" | " if c.pipeline == last else "\n") + " ".join(words)
            last = c.pipeline
        always(visible, downloads=False)  # check_download tells running a download from reading it
        if runs_text:
            always(command)
        for c in every:
            check_download(c, every)
            run = sh.runner(c)[1]
            script = run in sh.INTERPRETERS or (bool(c.outputs) and all(SCRIPT_FILE.search(w.text) for w in c.outputs))
            for code in code_of(c):
                if script and not CODE_STARTS.search(code):
                    continue
                for pattern, reason in ALWAYS:
                    text = norm(code)
                    if reason == SYSTEM:
                        pattern = CODE_SYSTEM.pattern
                    else:  # os.system('…') and run(["git", "push", …]) alike
                        text = re.sub(r"[\"'`,]", " ", text)
                    if re.search(pattern, text, re.I):
                        block(reason)
        if ACCEPT.search(norm(visible)) or any(ACCEPT.search(norm(t)) for c in every for t in code_of(c)):
            block(ACCEPT_REASON)
        whole = [" ".join(w.text for w in c.words if w.kind != "text") for c in every]
        for text in [visible, *whole, *(t for c in every for t in code_of(c))]:
            self.check_user_only(norm(text))
        if self.reviewer and (SELF_SEAL.search(norm(visible)) or any(SELF_SEAL.search(norm(t)) for c in every for t in code_of(c))):
            block("a reviewer does not seal its own review: give the verdict and the fingerprint, and pm seals them")
        for rule in (self.project.rules if self.project else []):
            for pattern in rule.deny:
                if re.search(pattern, norm(kept), re.I) or re.search(pattern, norm(visible), re.I | re.M):
                    block(f"project rule: {rule.text}" + (f". Instead: {rule.hint}" if rule.hint else ""))

    def _check_foreign_text(self, command: str) -> None:
        """2. Other projects: named anywhere in the text, or reached by any path-like word."""
        cmd = norm(command)
        for other in self.foreign:
            if names(cmd, other):
                block(f"the command names another project or vault ({other.name}); stay inside {self.where}")
        for token in PATH_WORD.findall(command):
            token = token.strip("\"'")
            if re.search(r"[/\\~]", token) and self.reaches_foreign(resolve(token, self.cwd), listing=False):
                block(f"the command reaches outside {self.where} ({token}); stay inside it")

    @staticmethod
    def _resolve_commands(every: list, start: Path) -> list[tuple]:
        """3. Follow `cd`, subshells and simple variable assignments across simple commands."""
        variables: dict[str, str] = {}
        folder, stack, seen = start, [], []
        for c in every:
            if c.marker == "(":
                stack.append(folder)
            elif c.marker == ")":
                folder = stack.pop() if stack else folder
            if c.marker:
                continue
            for w in c.words:
                if m := re.match(r"^\$?(\w+)=(.*)$", w.text, re.S):
                    variables[m.group(1)] = expand(m.group(2), variables)
                else:
                    break
            seen.append((c, folder, {"PWD": folder.as_posix(), "pwd": folder.as_posix(), **variables}))
            h = sh.head(c)
            if h < len(c.words) and c.words[h].text.lower() in ("cd", "chdir", "pushd", "set-location", "sl"):
                target = next((w.text for w in c.words[h + 1:] if not w.text.startswith("-")), "~")
                moved = resolve(expand(target, variables), folder)
                if "$" not in expand(target, variables) and moved.is_dir():
                    folder = moved
        return seen

    # --- specialized shell checks --------------------------------------------------------------------

    def check_secrets(self, seen: list) -> None:
        from leaks import is_secret_file
        loads = ""
        for c, at, values in seen:
            for token in self.paths(c.inputs, values):
                self.refuse_secrets(token, at)
            words = without_excluded([w for w in c.words if w.kind == "path"])
            h = sh.head(c)
            prog = sh.base(c.words[h].text) if h < len(c.words) else ""
            if prog in ("source", "."):
                if h + 1 < len(c.words) and is_secret_file(resolve(expand(c.words[h + 1].text, values), at)):
                    loads = c.words[h + 1].text
                continue
            if prog in SECRET_META_OK:
                continue
            if prog in SENDS:
                for token in sent_files([expand(w.text, values) for w in c.words]):
                    self.refuse_secrets(token, at)
                continue
            exempt = _secret_exempt_ids(c, prog, at, values, seen)
            shown = [w for w in words if id(w) not in exempt]
            if len(shown) > 2 and prog in COPY_WORDS:
                # `cp .env.example .env` prepares a repo: it reads the example, and there is nothing to lose.
                into = next((i + 1 for i, w in enumerate(shown) if re.fullmatch(r"-t|--target-directory|-dest\w*", w.text.lower())), -1)
                if into < len(shown):
                    target = resolve(expand(shown[into].text, values), at)
                    keeps = {"-n", "--no-clobber"} & {w.text for w in shown}
                    if not target.exists() or target.is_file() and keeps:
                        shown = [w for w in shown if w is not shown[into]]
            for token in self.paths(shown, values):
                if not URL_SCHEME.match(token):
                    self.refuse_secrets(token, at)
                    mounted = re.findall(r"\b(?:src|source)=([^,]+)", token) if prog == "docker" else []
                    for part in [*_colon_parts(token), *mounted]:
                        try:
                            self.refuse_secrets(part, at)
                        except NotADirectoryError:  # a piece of a longer text, not a path
                            continue
        if loads and any(prints_variables(c) for c, *_ in seen):
            block(f"this command loads {loads} and prints variables, so it would show secrets. Load it and run the "
                  "program, without printing anything")

    def refuse_delete(self, token: str, at: Path) -> None:
        for name in braces(token):
            path = resolve(name, at)
            gone = [path]
            if re.search(r"[*?\[]", name):
                fixed, last = path.parent, path.name
                gone = [Path(p) for p in glob.glob(str(path))]
                # `tasks/*` or, in a repo, `*`: everything in a folder is the folder.
                if not re.search(r"[*?\[]", str(fixed)) and fixed.is_dir() and self.is_precious(fixed):
                    there = [p for p in fixed.iterdir() if not p.name.startswith(".")]
                    if last in ("*", "*.*", "**") or len(there) > 1 and {p.name for p in there} <= {p.name for p in gone}:
                        gone.append(fixed)
            if any(self.is_precious(p) for p in gone):
                block(f"it would delete {token}, which holds the project's knowledge base, its settings or a whole repo. "
                      "Name the files to delete, or ask the user to do it")

    def refuse_by_name(self, start: str, at: Path, tests: list, either: bool, kind: str = "") -> None:
        """`find . -name '*.md' -delete`: nothing says so, but it takes the whole knowledge base. `tests` as in
        `name_tests`; `either`, whether one of them is enough; `kind`, only files (f) or folders (d)."""
        root = resolve(start, at)
        if not self.project or not tests:
            return

        def taken(path: Path) -> bool:
            if not is_within(path, root) or kind and path.exists() and kind != ("d" if path.is_dir() else "f"):
                return False
            tail = "/".join(path.parts[len(root.parts):]) or "."  # relative_to minds the case, is_within may not
            shown = start.replace("\\", "/").rstrip("/") + ("" if tail == "." else f"/{tail}")
            results = [denied != fnmatch.fnmatchcase((path.name if what == "name" else shown).lower(), pattern.lower())
                       for denied, what, pattern in tests]
            return any(results) if either else all(results)

        folders = [self.project.dir / name for name in KNOWLEDGE]
        keep = [*self.protected, self.project.dir / "project.md", *folders, *(p for r in self.repos for p in (r, r / ".git"))]
        lost = next((p for p in keep if p.exists() and taken(p)), None)
        for folder in folders if lost is None else []:
            there = [p for p in folder.iterdir() if not p.name.startswith(".")] if folder.is_dir() else []
            if len(there) > 1 and all(taken(p) for p in there):
                lost = folder
        if lost:
            block(f"it would delete {lost.name}, which is part of the project's knowledge base, its settings or a whole repo. "
                  "Name the files to delete, or ask the user to do it")

    def _find_deletes(self, args: list[str], folder: Path) -> None:
        for start in find_whole_starts(args):
            self.refuse_delete(start, folder)
        starts = args[:next((i for i, a in enumerate(args) if a.startswith("-") or a in ("(", "!")), len(args))]
        kind = args[args.index("-type") + 1:][:1] if "-type" in args else []
        for start in starts or ["."]:
            self.refuse_by_name(start, folder, name_tests(args), bool({"-o", "-or"} & set(args)), "".join(kind))

    def _refuse_chosen(self, args: list[str], chosen: list[str], folder: Path) -> None:
        start = next((a for i, a in enumerate(args) if not a.startswith("-") and a not in chosen
                      and not re.match(r"^-(inc|fil(t|$)|exc)", args[i - 1].lower() if i else "")), ".")
        start = re.sub(r"(^|[/\\])\*$", "", start) or "."
        self.refuse_by_name(start, folder, [(False, "name", n) for n in chosen], True)

    def check_deletes(self, seen: list) -> None:
        """Deleting the project's folder, its knowledge base or a repo. There is no other copy of the first two."""
        before, loops = None, {}
        for c, at, values in seen:
            h = sh.head(c)
            program = sh.base(c.words[h].text) if h < len(c.words) else ""
            args = [expand(w.text, values) for w in c.words[h + 1:]]
            piped, before = before if before and before[0] == c.pipeline else None, (c.pipeline, at, program, args)
            if program == "for" and args[1:2] == ["in"]:
                loops[args[0]] = args[2:]
            if program == "find":
                if "-delete" in args or any(a in FIND_RUN and sh.base(b) in DELETES for a, b in zip(args, args[1:])):
                    self._find_deletes(args, at)
                continue
            words = [w for w in c.words if w.kind == "path" or program == "cmd"]
            texts = [sh.base(w.text) for w in words]
            verb = next((i for i, t in enumerate(texts) if t in DELETES), None)
            if verb is None or program not in DELETES | RUNS_ANOTHER:
                continue
            if chosen := ps_only_names(args):
                self._refuse_chosen(args, chosen, at)
                continue
            targets = [w for w in words[verb + 1:] if not w.text.startswith("-")]
            tokens = self.paths([w for w in targets if not w.subs], values)
            tokens += [w.text.replace("$()", at.as_posix()) for w in targets  # the reader leaves `$()` where `$(pwd)` was
                       if [[x.text for x in s.words] for s in w.subs] == [["pwd"]]]
            for token in tokens:
                name = next((n for n in loops if re.search(rf"\$(\{{{n}\}}|{n}\b)", token)), None)
                for value in loops[name] if name else [""]:
                    self.refuse_delete(re.sub(rf"\$(\{{{name}\}}|{name}\b)", lambda _: value, token) if name else token, at)
            if piped and not targets:  # `ls | xargs rm -rf`, `Get-ChildItem | Remove-Item`
                _, folder, lister, given = piped
                if lister == "find":
                    self._find_deletes(given, folder)
                elif lister in ("get-location", "gl", "pwd"):
                    self.refuse_delete(".", folder)
                elif lister in LISTS and (chosen := ps_only_names(given)):
                    self._refuse_chosen(given, chosen, folder)
                elif lister in LISTS:
                    for token in [a for a in given if not a.startswith("-")] or ["."]:
                        self.refuse_delete(token if re.search(r"[*?\[]", token) else token.rstrip("/\\") + "/*", folder)

    def check_reviewer(self, seen: list) -> None:
        """What an agent that only reports may not run, besides writing with the commands check_writes knows."""
        for c, at, values in seen:
            words = [expand(w.text, values) if w.kind == "path" else "_" for w in c.words]
            names_run = {sh.base(w) for w in words}
            if call := git_call(words, at):
                verb, args = call[0], call[1]
                # A name after `git branch` creates it, unless an option says that the name is there to search.
                listing = all(a.startswith("-") for a in args) or any(
                    re.match(r"^(-l$|--(list|contains|no-contains|merged|no-merged|points-at)\b)", a) for a in args)
                changes = any(re.match(r"^(-[a-zA-Z]*[dDmMcCfut]|--(delete|move|copy|force|set-up|unset|edit|track|output))", a)
                              for a in args)
                looks = verb in ("", "config") and (not verb or any(
                    re.match(r"^(--get(-all|-regexp|-urlmatch)?|--list|-l|get|list)$", a) for a in args[:3]))
                if not (looks or verb in REVIEWER_GIT and (verb != "branch" or listing and not changes)
                        ) or any(a.startswith("--output") for a in args) or "alias" in call[3]:
                    block(f"{REVIEWER_REASON} (git {verb})")
            if found := (REVIEWER_WORDS & names_run or {"xargs", "-exec", "-execdir", "-ok", "-okdir"} & names_run and (WRITE_WORDS | {"git", "sed"}) & names_run):
                block(f"{REVIEWER_REASON} ({sorted(found)[0]})")
            h = sh.head(c)
            if words[h:] and words[h].lower() in WRITE_WORDS and all(w.startswith("-") for w in words[h + 1:]):
                block(f"{REVIEWER_REASON} ({words[h]})")  # what it changes comes through the pipe

    def check_done(self, seen: list) -> None:
        """Commands that can be recognised as closing a task. A program that edits the file is not one of them."""
        for c, at, values in seen:
            written = [*c.outputs, *([w for w in c.words if w.kind == "path"] if write_kind(c)[0] else [])]
            touches = any(self.is_task(resolve(t, at)) or (self.project and resolve(t, at) == self.project.dir / "tasks")
                          for t in self.paths(written, values))
            if touches:
                near = [x for x, *_ in seen if x.pipeline == c.pipeline]
                carried = [d.body for x in near for d in x.heredocs] + [
                    w.text for x in near for w in x.words if w.quoted or w.text.lower() != "done"]
                if any(re.search(r"\bdone\b", t, re.I) and (not re.search(r"\n", t) or DONE_LINE.search(t))
                       for t in carried):
                    block(ACCEPT_REASON)
            for code in code_of(c):
                if "tasks" in code and CODE_WRITE.search(code) and CODE_CLOSES.search(code):
                    block(ACCEPT_REASON)

    def check_commit(self, seen: list) -> None:
        """What a commit takes in is checked before the command runs, so nothing else may happen in between."""
        import gates
        only = ("this project commits only sealed code" if "seal" in self.gates_on
                else "this project checks each commit for secrets")
        adds, other = [], ""
        for c, at, values in seen:
            words = [expand(w.text, values) for w in c.words]
            h = sh.head(c)
            verb, args, folder, given = git_call([w if x.kind == "path" else "_" for w, x in zip(words, c.words)], at) or (
                "", [], at, set())
            args = words[len(words) - len(args):]  # with their own text
            if verb and verb not in GIT_LOOKS | GIT_WRITES and re.search(
                    r"\bcommit\b", gates.try_git(folder, "config", "--get", f"alias.{verb}")):
                block(f"{only}: write `git commit`, not its alias `{verb}`")
            if "alias" in given:
                block(f"{only}: run git without defining an alias")
            if verb == "commit":
                if other:
                    block(f"{only}: run `git commit` in its own command, not after `{other}`")
                if given & GIT_ELSEWHERE or any(g.startswith("GIT_") for g in given):
                    block(f"{only}: say where with `git -C <repo> commit`, without --git-dir, --work-tree, --namespace or "
                          "GIT_ variables")
                try:
                    problem = gates.commit_problem(self.project, folder, adds, args, self.gates_on)
                except CaseError as exc:
                    problem = f"it could not be checked ({exc})"
                if problem:
                    block(f"{only}, and {problem}")
            elif verb == "add":
                adds.append((folder, args))
            elif c.outputs or not (verb in GIT_LOOKS or (
                    h < len(words) and words[h].lower() in ("cd", "echo", "ls", "pwd", "true", "cat", "head", "tail", "set-location"))):
                other = other or (words[h] if h < len(words) else "another command")
            if any(HIDDEN_COMMIT.search(t) for t in [*code_of(c), *(w.text for w in c.words if w.kind == "shell"),
                                                     *(d.body for d in c.heredocs if d.kind == "shell")]):
                block(f"{only}: run `git commit` directly, not from another program")

    def check_code(self, code: str, at: Path) -> None:
        """Inline code: a path into another project, a listing of a folder above, or a write to the settings."""
        if self.foreign and CODE_ROOT.search(code):
            block(f"the code lists a folder outside {self.where}; stay inside it")
        for token in CODE_WORD.findall(code):
            token = token.replace("\\\\", "\\")
            if not re.search(r"[/\\~]|^\.\.$", token):
                continue
            # `/`, `\n` or `/users` are more often a division, an escape or a route than a folder.
            above = re.match(r"^(\.\.([/\\]|$)|~([/\\]|$)|[A-Za-z]:[/\\])", token) is not None
            if self.reaches_foreign(resolve(globbed(token) if above else token, at), listing=above):
                block(f"the command reaches outside {self.where} ({token}); stay inside it")
        for token in CODE_DELETES.findall(code):
            self.refuse_delete(token.replace("\\\\", "\\"), at)
        if CODE_WRITE.search(code):
            for token in CODE_WORD.findall(code):
                if self.is_protected(resolve(token.replace("\\\\", "\\"), at)):
                    block(PROTECTED_REASON)

    def _block_outside_write(self, token: str) -> None:
        if self.reviewer:
            block(f"{REVIEWER_REASON} ({token})")
        block(f"this command may write outside {self.where}: {token}")

    def check_writes(self, seen: list) -> None:
        everything: set[int | None] = set()  # pipelines to check whole; None: all of them
        for c, at, values in seen:
            for w in c.outputs:
                for token in self.paths([w], values):
                    path = resolve(token, at)
                    if self.is_setting(path):
                        block(PROTECTED_REASON)
                    if "$" in token:  # its value is not known here
                        everything.add(None)
                    elif not self.writable(path):
                        self._block_outside_write(token)
            writes, copies, git = write_kind(c)
            words = [w for w in c.words if w.kind == "path"]
            if git:
                args = [w.text for w in words]
                call = git_call([expand(a, values) for a in args], at)
                repo = call[2] if call else at
                if not self.writable(repo):
                    self._block_outside_write(str(repo))
                if GIT_FILE_VERBS.intersection(args):
                    for token in self.paths(words, values):
                        if self.is_setting(resolve(token, repo)):
                            block(PROTECTED_REASON)
            if not writes:
                continue
            words_lower = {w.text.lower() for w in words}
            if "xargs" in words_lower or not WRITE_WORDS & words_lower <= CONTENT_WORDS:
                everything.add(c.pipeline)
            if any("$" in expand(w.text, values) or w.subs for w in words):
                everything.add(None)
            start = next((i for i, w in enumerate(words) if w.text.lower() in WRITE_WORDS), 0)
            into = next((i for i, w in enumerate(words) if re.fullmatch(r"-t|--target-directory|-dest\w*", w.text.lower())), None)
            target = words[into + 1] if into is not None and into + 1 < len(words) else None
            targets = [w for w in words[start + 1:] if not w.text.startswith("-") and not re.fullmatch(r"/[A-Za-z]{1,4}(:\d+)?", w.text)]
            for i, w in enumerate(targets):
                source = copies and (w is not target if target else i < len(targets) - 1)
                for token in self.paths([w], values):
                    path = resolve(token, at)
                    if self.is_setting(path) and not source:
                        block(PROTECTED_REASON)
                    path_like = re.search(r"[/\\~]|^\.\.?$", token) or not self.writable(at)
                    if not path_like or self.writable(path):
                        continue
                    if not (source and any(is_within(path, root) for root in self.read_roots)):
                        self._block_outside_write(token)
        for c, at, values in seen:  # what feeds a writing command (`find … | xargs rm`, `rm $f`)
            if None not in everything and (c.pipeline not in everything or write_kind(c)[0]):
                continue
            for token in self.paths([w for w in [*c.words, *c.inputs] if w.kind == "path"], values):
                if token.startswith("-") or re.fullmatch(r"/[A-Za-z]{1,4}", token):
                    continue
                path = resolve(token, at)
                if self.is_setting(path):
                    block(PROTECTED_REASON)
                if re.search(r"[/\\~]|^\.\.?$", token) and not self.writable(path) and (
                        self.reviewer or not any(is_within(path, r) for r in self.read_roots)):
                    self._block_outside_write(token)


# --- entry point -------------------------------------------------------------------------------------

def main() -> None:
    try:
        req = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        block("the hook could not read the tool call")
    tool = req.get("tool_name", "")
    data = req.get("tool_input") or {}
    cwd = Path(req.get("cwd") or os.getcwd()).resolve()
    global GIT_BASH, RECORD
    GIT_BASH = os.name == "nt" and tool == "Bash"
    RECORD = None

    if "--engine-root" in sys.argv:
        # Installed in the engine's own settings. Developing CASE itself is fine; a project session is not:
        # it must run in the project's workspace, where the full guard and the project's folders apply.
        if os.environ.get("CASE_PROJECT", "").strip():
            block("project sessions must start in the project's workspace, not in the CASE engine folder. "
                  "Use the folder printed by: python scripts/case.py workspace --project <slug>")
        sys.exit(0)

    guard = Guard.from_request(req, tool, data, cwd, sys.argv)
    if guard is not None:
        guard.check()
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # Claude Code lets the call through when a hook crashes: fail closed instead
        block(f"the hook failed while checking this call ({type(exc).__name__}: {exc}). Try a simpler command, and "
              "tell the user: it is a bug in CASE")
