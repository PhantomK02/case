"""Reads a Bash or PowerShell command well enough to tell its words from the text it merely carries.

case_guard.py used to search the whole command with regular expressions, so a `/` in a division, a commit message
or a heredoc looked like a path or a dangerous command. This module splits the command into simple commands and says
what each word is. It is not a full shell: anything it cannot read raises ShellError, and the guard then falls back
to the strict search over the whole text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


class ShellError(Exception):
    """The command could not be read (unbalanced quotes, an unfinished substitution…)."""


@dataclass
class Word:
    text: str                                       # without its quotes
    quoted: bool = False
    subs: list["Command"] = field(default_factory=list)  # commands inside $(...), `...` or <(...)
    kind: str = "path"                              # path | text | code | shell (see classify)


@dataclass
class Heredoc:
    body: str
    expands: bool        # an unquoted delimiter: $(...) inside the body runs
    kind: str = "code"   # text | code | shell


@dataclass
class Command:
    words: list[Word] = field(default_factory=list)
    outputs: list[Word] = field(default_factory=list)   # targets of > and >>
    inputs: list[Word] = field(default_factory=list)    # sources of <
    heredocs: list[Heredoc] = field(default_factory=list)
    pipeline: int = 0          # commands joined by | share a number
    marker: str = ""           # "(" or ")": a subshell starts or ends here; no words


OPERATORS = ("&&", "||", ";;", "|&", ";", "|", "&", "\n")


class _Reader:
    def __init__(self, text: str, powershell: bool, counter: list[int]):
        self.s, self.i, self.ps, self.counter = text, 0, powershell, counter

    def new_pipeline(self) -> int:
        self.counter[0] += 1
        return self.counter[0]

    def commands(self, closing: str = "") -> list[Command]:
        """Commands up to the end of the text, or up to `closing` when reading a substitution."""
        s, out, pending = self.s, [], []
        current = Command(pipeline=self.new_pipeline())
        depth = 0

        def finish(joined: bool = False) -> None:
            nonlocal current
            if current.words or current.outputs or current.inputs or current.heredocs:
                out.append(current)
            current = Command(pipeline=current.pipeline if joined else self.new_pipeline())

        while self.i < len(s):
            c = s[self.i]
            if c in " \t\r":
                self.i += 1
            elif s.startswith("\\\n", self.i) and not self.ps or s.startswith("`\n", self.i) and self.ps:
                self.i += 2
            elif c == "#":
                while self.i < len(s) and s[self.i] != "\n":
                    self.i += 1
            elif c == closing and depth == 0:
                if pending:
                    raise ShellError("heredoc without a body")
                self.i += 1
                finish()
                return out
            elif c in "()" or (self.ps and c in "{}"):
                # PowerShell groups are arguments as often as subshells: they stay in the same pipeline.
                self.i += 1
                depth += 1 if c in "({" else -1
                finish(joined=self.ps)
                if not self.ps:
                    out.append(Command(marker=c))
            elif (m := re.compile(r"(\d*|&)(>>|>\||>|<<<|<<-|<<|<)(&)?").match(s, self.i)) and not (
                    m.group(2) == "<" and s.startswith("<(", m.start(2)) or s.startswith(">(", m.start(2))):
                self.redirection(m, current, pending)
            elif op := next((o for o in OPERATORS if s.startswith(o, self.i)), None):
                self.i += len(op)
                joined = op in ("|", "|&")
                if op == "\n" and pending:
                    self.read_heredocs(pending)
                # A command that ends in a pipe continues on the next line.
                empty = not (current.words or current.outputs or current.inputs or current.heredocs)
                finish(joined=joined or (op == "\n" and empty))
            else:
                current.words.append(self.word())
        if closing:
            raise ShellError(f"missing {closing}")
        if pending:
            raise ShellError("heredoc without a body")
        finish()
        return out

    def redirection(self, m: re.Match, current: Command, pending: list) -> None:
        s, op = self.s, m.group(2)
        self.i = m.end()
        if op.startswith("<<") and self.ps:
            raise ShellError("heredoc in PowerShell")
        while self.i < len(s) and s[self.i] in " \t":
            self.i += 1
        if op in ("<<", "<<-"):
            raw = re.compile(r"[^\s;|&<>()]+").match(s, self.i)
            if not raw:
                raise ShellError("heredoc without a delimiter")
            self.i = raw.end()
            name = re.sub(r"[\"'\\]", "", raw.group())
            doc = Heredoc("", expands=name == raw.group())
            current.heredocs.append(doc)
            pending.append((doc, name, op == "<<-"))
            return
        target = self.word()
        if op == "<<<":
            current.heredocs.append(Heredoc(target.text, expands=False))
            current.inputs += [target] if target.subs else []
        elif op == "<":
            current.inputs.append(target)
        elif not (m.group(3) and re.fullmatch(r"\d+|-", target.text)):  # 2>&1 only joins streams
            current.outputs.append(target)

    def read_heredocs(self, pending: list) -> None:
        for doc, name, dashed in pending:
            lines = []
            while True:
                if self.i >= len(self.s):
                    raise ShellError("unfinished heredoc")
                end = self.s.find("\n", self.i)
                end = len(self.s) if end < 0 else end
                line = self.s[self.i:end].rstrip("\r")
                self.i = end + 1
                if (line.lstrip("\t") if dashed else line) == name:
                    self.i = min(end, len(self.s))  # leave the newline: it ends the command
                    break
                lines.append(line)
            doc.body = "\n".join(lines)
            if self.s.startswith("\n", self.i):
                self.i += 1
        pending.clear()

    def substitution(self, word: Word, closing: str) -> None:
        inner = _Reader(self.s, self.ps, self.counter)
        inner.i = self.i
        word.subs += inner.commands(closing)
        self.i = inner.i

    def dollar(self, word: Word) -> str:
        """At a `$`: arithmetic and substitutions; anything else is kept as it is."""
        s = self.s
        if s.startswith("$((", self.i) and not self.ps:
            depth, j = 0, self.i + 1
            while j < len(s):
                depth += {"(": 1, ")": -1}.get(s[j], 0)
                j += 1
                if depth == 0:
                    break
            if depth:
                raise ShellError("unfinished arithmetic")
            if "$(" in s[self.i + 3:j] or "`" in s[self.i + 3:j]:
                raise ShellError("a command inside arithmetic")
            self.i = j
            return "0"
        if s.startswith("$(", self.i):
            self.i += 2
            self.substitution(word, ")")
            return "$()"
        if s.startswith("${", self.i):
            end = s.find("}", self.i)
            if end < 0 or "$(" in s[self.i:end] or "`" in s[self.i:end]:
                raise ShellError("a variable that could not be read")
            text, self.i = s[self.i:end + 1], end + 1
            return text
        self.i += 1
        return "$"

    def backticks(self, word: Word) -> str:
        end = self.s.find("`", self.i + 1)
        if end < 0:
            raise ShellError("missing `")
        word.subs += _Reader(self.s[self.i + 1:end], False, self.counter).commands()
        self.i = end + 1
        return "$()"

    def word(self) -> Word:
        s, w, parts = self.s, Word(""), []
        start = self.i
        if self.ps and (m := re.compile(r"@(['\"])\r?\n(.*?)\r?\n\1@", re.S).match(s, self.i)):  # a here-string
            if m.group(1) == '"' and "$(" in m.group(2):
                raise ShellError("a command inside a here-string")
            self.i = m.end()
            return Word(m.group(2), quoted=True)
        while self.i < len(s):
            c = s[self.i]
            if s.startswith(("<(", ">("), self.i) and not self.ps:
                self.i += 2
                self.substitution(w, ")")
                parts.append("$()")
            elif c in " \t\r\n;|&<>()" or (self.ps and c in "{}"):
                break
            elif c == "'":
                w.quoted = True
                if parts and parts[-1] == "$" and not self.ps:  # $'...' has backslash escapes
                    parts.pop()
                    m = re.compile(r"'((?:\\.|[^'\\])*)'", re.S).match(s, self.i)
                elif self.ps:
                    m = re.compile(r"'((?:''|[^'])*)'").match(s, self.i)
                else:
                    m = re.compile(r"'([^']*)'").match(s, self.i)
                if not m:
                    raise ShellError("missing '")
                parts.append(m.group(1))
                self.i = m.end()
            elif c == '"':
                w.quoted = True
                self.i += 1
                self.double_quoted(w, parts)
            elif c == "$":
                parts.append(self.dollar(w))
            elif c == "`":
                if self.ps:
                    parts.append(s[self.i + 1:self.i + 2])
                    self.i += 2
                else:
                    parts.append(self.backticks(w))
            elif c == "\\" and not self.ps and s[self.i + 1:self.i + 2] in tuple("\\\"'$` ;|&<>()#"):
                parts.append(s[self.i + 1])
                self.i += 2
            else:  # a backslash before a letter is kept: people write Windows paths in Bash too
                parts.append(c)
                self.i += 1
        if self.i == start:
            raise ShellError(f"unexpected {s[self.i:self.i + 1]!r}")
        w.text = "".join(parts)
        return w

    def double_quoted(self, w: Word, parts: list[str]) -> None:
        s, escape = self.s, "`" if self.ps else "\\"
        while self.i < len(s):
            c = s[self.i]
            if c == '"':
                if self.ps and s.startswith('""', self.i):
                    parts.append('"')
                    self.i += 2
                    continue
                self.i += 1
                return
            if c == escape and (self.ps or s[self.i + 1:self.i + 2] in tuple("\\\"$`\n")):
                parts.append(s[self.i + 1:self.i + 2].strip("\n"))
                self.i += 2
            elif c == "$":
                parts.append(self.dollar(w))
            elif c == "`":
                parts.append(self.backticks(w))
            else:
                parts.append(c)
                self.i += 1
        raise ShellError('missing "')


# --- what each word is --------------------------------------------------------------------------------

SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "pwsh", "powershell", "cmd", "eval", "iex", "invoke-expression",
          "source", ".", "ssh", "wsl"}
INTERPRETERS = {"python", "py", "node", "deno", "bun", "perl", "ruby", "php"}
CODE_FLAGS = {"-c", "-e", "-p", "-r", "--eval", "--print"}
PREFIXES = {"sudo", "env", "time", "nohup", "command", "builtin", "exec", "then", "do", "else", "elif", "if", "while",
            "until", "!", "{", "&"}
SEARCHERS = {"grep", "egrep", "fgrep", "rg", "sed", "gsed", "awk", "gawk"}
SEARCH_VALUE_FLAGS = {"-A", "-B", "-C", "-m", "-g", "-t", "-F", "-v", "--include", "--exclude", "--exclude-dir",
                      "--glob", "--type", "-d"}
MESSAGE_FLAGS = {"-m", "-am", "--message", "--title", "--body", "--notes", "-t", "-b"}
# Short names that only PowerShell has. With their full name, the guard knows them.
PS_ALIASES = {"ri": "remove-item", "ni": "new-item", "mi": "move-item", "cpi": "copy-item", "rni": "rename-item",
              "sc": "set-content", "ac": "add-content", "clc": "clear-content", "tee-object": "tee"}
FETCHERS = {"curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod", "start-bitstransfer"}


def base(text: str) -> str:
    """`/usr/bin/python3.12` and `python.exe` are both `python`."""
    name = text.replace("\\", "/").rsplit("/", 1)[-1].lower() if text not in (".", "/") else text
    name = name.removesuffix(".exe")
    plain = re.sub(r"(?<=[a-z])[\d.]+$", "", name)
    return plain if plain in SHELLS | INTERPRETERS else name  # but `base64` is not `base`


def head(cmd: Command) -> int:
    """Index of the word that names the program, after assignments and prefixes such as `sudo`."""
    for i, w in enumerate(cmd.words):
        if not (re.match(r"^\w+=", w.text) or w.text.lower() in PREFIXES):
            return i
    return len(cmd.words)


def runner(cmd: Command) -> tuple[int, str]:
    """The first shell or interpreter among the words that are not text, or (-1, "")."""
    for i, w in enumerate(cmd.words):
        if w.text == "." and i != head(cmd):  # the current folder, not the command that runs a script
            continue
        if w.kind != "text" and base(w.text) in SHELLS | INTERPRETERS:
            return i, base(w.text)
    return -1, ""


def _mark(words: list[Word], index: int, kind: str) -> None:
    if index < len(words):
        words[index].kind = kind


def _classify_command(cmd: Command) -> None:
    words, h = cmd.words, head(cmd)
    if h >= len(words):
        return
    name, args = base(words[h].text), range(h + 1, len(words))
    if name in ("echo", "printf", "expr", "tr", "write-output", "write-host"):
        for i in args:
            if words[i].quoted or not re.search(r"[*?\[]", words[i].text):  # an open glob lists files
                words[i].kind = "text"
    elif name in ("git", "gh"):
        for i in args:
            if words[i].text in MESSAGE_FLAGS and i + 1 < len(words) and words[i + 1].quoted:
                words[i + 1].kind = "text"
            elif words[i].quoted and re.match(r"^--(message|title|body|notes)=", words[i].text):
                words[i].kind = "text"
    elif name in SEARCHERS:
        _classify_search(name, words, h)
    elif name == "find":  # what -exec runs is a command of its own
        for i in args:
            if words[i].text in ("-exec", "-execdir", "-ok", "-okdir"):
                end = next((n for n in range(i + 1, len(words)) if words[n].text in (";", "+")), len(words))
                _classify_command(Command(words=words[i + 1:end]))
    elif name in ("select-string", "sls"):
        for i in args:
            if words[i].text.lower() == "-pattern":
                _mark(words, i + 1, "text")
    r, run = runner(cmd)
    if r < 0:
        return
    for i in range(r + 1, len(words)):
        flag = words[i].text.lower()
        if run in INTERPRETERS and flag in CODE_FLAGS:
            _mark(words, i + 1, "code")
            break
        if run in SHELLS and (re.fullmatch(r"-[a-z]*c|/c|-command", flag) or run in ("eval", "iex", "invoke-expression")):
            for w in words[i if run in ("eval", "iex", "invoke-expression") else i + 1:]:
                w.kind = "shell"
            break


def _classify_search(name: str, words: list[Word], h: int) -> None:
    """The pattern (or script) of grep, rg, sed and awk is text; the rest are files."""
    explicit, first, i = False, None, h + 1
    while i < len(words):
        t = words[i].text
        if t in ("-e", "--regexp", "--expression") and name not in ("awk", "gawk"):
            explicit = True
            _mark(words, i + 1, "text")
            i += 1
        elif t in ("-f", "--file", "--files") or re.match(r"^--(regexp|expression|file)=", t):
            explicit = True
        elif t in SEARCH_VALUE_FLAGS and not (name in ("grep", "egrep", "fgrep", "sed", "gsed") and t in ("-F", "-v", "-t")
                                              or name == "rg" and t in ("-F", "-v")):
            i += 1
        elif not t.startswith("-") and first is None:
            first = i
        i += 1
    if not explicit and first is not None:
        words[first].kind = "text"


def flatten(commands: list[Command]) -> list[Command]:
    """Every command, with the ones inside substitutions right after the command that holds them."""
    out = []
    for cmd in commands:
        out.append(cmd)
        for w in [*cmd.words, *cmd.outputs, *cmd.inputs]:
            out += flatten(w.subs)
    return out


def read(text: str, powershell: bool = False) -> list[Command]:
    """The commands of `text`, with every word classified. Raises ShellError if it cannot be read."""
    commands = _Reader(text.replace("\r\n", "\n"), powershell, [0]).commands()
    every = flatten(commands)
    for cmd in every:
        if powershell and (h := head(cmd)) < len(cmd.words):
            cmd.words[h].text = PS_ALIASES.get(cmd.words[h].text.lower(), cmd.words[h].text)
        _classify_command(cmd)
        if powershell:  # `10 / 2` is a division, `ls /` is a folder
            for before, w, _ in zip(cmd.words, cmd.words[1:], cmd.words[2:]):
                if w.text == "/" and re.match(r"^[\d$]", before.text):
                    w.kind = "text"
    _classify_heredocs(every, commands)
    return commands


def _classify_heredocs(every: list[Command], top: list[Command]) -> None:
    """A heredoc is text when it is only saved or used as a message; for a shell it is a command; else, code."""
    carriers = {id(sub): cmd for cmd in every for w in [*cmd.words, *cmd.outputs, *cmd.inputs] for sub in flatten(w.subs)}
    for cmd in every:
        if not cmd.heredocs:
            continue
        run = runner(cmd)[1]
        kind = "shell" if run in SHELLS else "code"
        h = head(cmd)
        name = base(cmd.words[h].text) if h < len(cmd.words) else ""
        parent = carriers.get(id(cmd))
        if name in ("cat", "tee", "git", "gh") and not run:
            saved = [w.text for w in cmd.outputs] + [w.text for w in cmd.words[h + 1:] if name == "tee"]
            others = [w.text for c in every for w in [*c.words, *c.inputs] if c is not cmd]
            # A file that the same command goes on to use may be run by it: then its text is code.
            reused = any("$" in t or base_name(t) in o for t in saved for o in others)
            piped = any(c is not cmd and c.pipeline == cmd.pipeline for c in every)
            in_message = parent is None or base(parent.words[head(parent)].text if head(parent) < len(parent.words)
                                                else "") in ("git", "gh", "echo", "printf")
            if not reused and not piped and in_message:
                kind = "text"
        for doc in cmd.heredocs:
            risky = doc.expands and ("$(" in doc.body or "`" in doc.body)
            doc.kind = "code" if risky and kind == "text" else kind


def base_name(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or path
