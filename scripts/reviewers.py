"""`case.py ask`: Gemini (agy) or Codex as a read-only reviewer from another model family, and what it gets to read."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import codex_review
from _vault import parse_frontmatter, read_text, split_frontmatter
from case_core import (
    ENGINE, CaseError, Project, clear_live_status, load_codex, load_gemini, load_shared, load_vaults,
    write_live_status,
)
from checks import check, verify
from plugin_setup import PLUGIN_SKILLS
from status import git_branch
from workspace import agy_command, agy_hooks

# The instructions Gemini receives for each role, from the plugin, so that both model families follow the same text.
ROLE_INSTRUCTIONS = {
    "refuter": PLUGIN_SKILLS / "refuter" / "SKILL.md",
    "code_review": PLUGIN_SKILLS / "code-reviewer" / "SKILL.md",
    "red_team": PLUGIN_SKILLS / "red-team" / "SKILL.md",
    "research": PLUGIN_SKILLS / "researcher" / "references" / "second-search.md",
    "image": PLUGIN_SKILLS / "html-designer" / "references" / "image-brief.md",
}
ROLE_INTRO = {
    "refuter": "an external refuter from another model family than the author of the work, so that the review does "
               "not share the author's blind spots",
    "code_review": "an external code reviewer from another model family than the author of the change, so that the "
                   "review does not share the author's blind spots",
    "red_team": "an offensive security auditor from another model family, running read-only to find "
                "concrete attack paths and specify mocked PoC regression tests",
    "research": "a second researcher from another model family, with your own web search, to find what the first "
                "search missed and what contradicts it",
    "image": "an image maker for a presentation or report, because the session's model cannot generate images",
    "cheap": "a helper for a short, simple task",
}
GEMINI_UNAVAILABLE = 3  # exit code: the other family could not answer; the caller falls back to its own model

GEMINI_HEADER = """You are Gemini, called by CASE as {intro}. Project: `{slug}`.

You work **read-only and without a shell**: the CASE safety hook blocks writing files and running commands. Read
whatever you need from the project folder and its repos with your file tools. What would need a command (diffs,
commits, test results) is already in the brief. Where your instructions say to run something, use what the brief
gives you instead; where they say to write something into a file, put it in your final answer, under the heading it
would have in that file. Your final answer is all the caller receives: make it complete and self-contained, and
write it in the language of the brief.
"""
CODEX_HEADER = """You are Codex, called by CASE as {intro}. Project: `{slug}`.

You work **read-only**: the sandbox of the system lets your commands read the project folder, its repos and what the
brief names, and denies everything else, writing and the network included. A denied read is expected: go on without
it, and say so if it leaves part of the work unchecked. The diffs, commits and test results you need are already in
the brief. Where your instructions say to run something that cannot run there, use what the brief gives you; where
they say to write something into a file, put it in your final answer, under the heading it would have in that file.
Your final answer is all the caller receives: make it complete and self-contained, and write it in the language of
the brief.
"""
GEMINI_IMAGE_NOTE = """
**One exception for this role:** you may generate images with your image tool (directly or through your image
subagent). agy saves them in its own folder and CASE copies them into the project after you finish. Write nothing
else, and name each image you made in your final answer.
"""
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}



def open_in_agy(project: Project, extra: list[str]) -> int:
    """Open a project in Antigravity, the fallback host: its workspace, repos, shared folders and the engine."""
    import os
    import subprocess
    cmd = agy_command()
    if not cmd:
        raise CaseError("the agy command was not found; install Antigravity")
    problems = [line for line in check(load_vaults(), project.slug) if "workspace out of date" in line]
    if problems:  # without its hook and rules, agy would run unguarded in this folder
        raise CaseError(f"the workspace is out of date; run case.py sync --project {project.slug}")
    dirs = [str(r.path) for r in project.repos if r.path.is_dir()] + [str(s.path) for s in load_shared()]
    args = [*cmd]
    for d in [*dirs, str(ENGINE)]:
        args += ["--add-dir", d]
    env = {**os.environ, "CASE_PROJECT": project.slug, "CASE_HOME": str(ENGINE), "CASE_HOST": "gemini"}
    for name in ("CASE_READONLY", "CASE_GEMINI_IMAGES", "CASE_HUB"):
        env.pop(name, None)
    return subprocess.call([*args, *extra], cwd=project.dir, env=env)


CONTEXT_LIMIT = 120_000  # characters per section of the review context
NEW_FILE_LIMIT = 30_000  # bytes of each new file in it



def git_out(repo: Path, *args: str) -> str:
    import subprocess
    try:
        res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"(git {' '.join(args)} failed: {exc})"
    return res.stdout if res.returncode == 0 else ""



def _capped(text: str) -> str:
    text = text.strip() or "(empty)"
    if len(text) > CONTEXT_LIMIT:
        return text[:CONTEXT_LIMIT] + f"\n… (cut at {CONTEXT_LIMIT} characters; read the files for the rest)"
    return text



def new_files(repo: Path) -> str:
    """The content of the files git does not track yet: `git diff` does not show them, and the seal covers them."""
    from leaks import is_secret_file
    parts = []
    for name in sorted(n for n in git_out(repo, "ls-files", "-z", "-o", "--exclude-standard").split("\0") if n):
        path = repo / name
        if is_secret_file(name):
            parts.append(f"--- {name} (not shown: this kind of file holds secrets)")
        elif path.is_symlink() or not path.is_file():
            parts.append(f"--- {name} (not a regular file)")
        else:
            with open(path, "rb") as f:
                data = f.read(NEW_FILE_LIMIT + 1)
            size = path.stat().st_size
            if b"\0" in data:
                parts.append(f"--- {name} (binary, {size} bytes)")
            else:
                cut = f"\n… (cut: {size} bytes; read the file for the rest)" if size > NEW_FILE_LIMIT else ""
                parts.append(f"--- {name}\n" + data[:NEW_FILE_LIMIT].decode("utf-8", "replace") + cut)
    return "\n".join(parts)


LAST_REVIEW_META: tuple[str, str, str, str] | None = None



def review_context(project: Project, task_id: str, base: str | None = None, tests: bool = True) -> str:
    """What a reviewer without a shell needs about a task's change: diff, commits, uncommitted work and tests."""
    global LAST_REVIEW_META
    import gates
    files = sorted((project.dir / "tasks").glob(f"{task_id}-*.md")) + sorted((project.dir / "tasks").glob(f"{task_id}.md"))
    if not files:
        raise CaseError(f"unknown task {task_id} in project '{project.slug}'")
    fm = parse_frontmatter(read_text(files[0])) or {}
    repo = gates.checkout(gates.repo_of(project, task_id, fm), task_id)
    if not repo.path.is_dir():
        raise CaseError(f"repo '{repo.name}' not found at {repo.path}")
    head = str(fm.get("branch") or "") or git_branch(repo.path) or "HEAD"
    base = gates.base_name(repo.path, base or repo.base)
    seal_note, mark = [], None
    try:  # taken before the tests run, so that the seal can only cover what is shown here
        start, changed = gates.current_state(project, task_id, repo, base)
        mark = gates.fingerprint(start, changed)
        seal_note = [f"## Fingerprint of the reviewed code\n\n`{mark}`: copy it in your answer, next to the verdict."]
    except CaseError:
        pass
    LAST_REVIEW_META = (project.slug, task_id, repo.name, mark) if mark else None
    lines = [f"## Task\n\nRead `tasks/{files[0].name}` in the project folder.",
             f"## Repo\n\n`{repo.name}` at `{repo.path}`. Head: `{head}`. Base: `{base or 'unknown'}`."]
    if base:
        lines.append("## Commits (git log base..head)\n\n```text\n" + _capped(git_out(repo.path, "log", "--oneline", "-50", f"{base}..{head}")) + "\n```")
        lines.append("## Committed change (git diff base...head)\n\n```diff\n" + _capped(git_out(repo.path, "diff", f"{base}...{head}")) + "\n```")
    lines.append("## Uncommitted work (git status --short; git diff HEAD)\n\n```text\n" + _capped(git_out(repo.path, "status", "--short")) + "\n```\n\n```diff\n" + _capped(git_out(repo.path, "diff", "HEAD")) + "\n```")
    if fresh := new_files(repo.path):
        lines.append("## New files, not yet in git\n\n````text\n" + _capped(fresh) + "\n````")
    lines += seal_note
    if not tests:
        return "\n\n".join(lines)
    code, out = verify(project, task_id)
    lines.append(f"## Tests (case.py verify, exit {code})\n\n```text\n" + _capped(out) + "\n```")
    return "\n\n".join(lines)



def gemini_prompt(project: Project, role: str, brief: str, header: str = GEMINI_HEADER) -> str:
    parts = [header.format(intro=ROLE_INTRO[role], slug=project.slug)
             + (GEMINI_IMAGE_NOTE if role == "image" else "")]
    source = ROLE_INSTRUCTIONS.get(role)
    if source:
        parts.append("## Your instructions\n\n" + split_frontmatter(read_text(source))[1].strip())
    parts.append("## Brief\n\n" + brief.strip())
    return "\n\n".join(parts) + "\n"



def agy_brain() -> Path:
    """Where agy keeps each conversation's files, generated images included. CASE_AGY_BRAIN overrides it (tests)."""
    import os
    override = os.environ.get("CASE_AGY_BRAIN", "").strip()
    return Path(override) if override else Path.home() / ".gemini" / "antigravity-cli" / "brain"



def generated_images(conversation: str, response: str, since: float) -> list[Path]:
    """The images a run produced: files in its conversation folder, plus paths in the answer under agy's brain."""
    brain = agy_brain().resolve()
    found: list[Path] = []
    folder = brain / conversation if conversation and re.fullmatch(r"[\w-]+", conversation) else None
    if folder and folder.is_dir():
        found += sorted(p for p in folder.rglob("*") if p.is_file())
    for m in re.finditer(r"[A-Za-z]:[\\/][^\s`'\"<>|*?)\]]+|(?<![\w/:])/[^\s`'\"<>|*?)\]]+", response):
        p = Path(m.group(0).rstrip(".,;:"))
        try:
            if p.is_file() and p.resolve().is_relative_to(brain):
                found.append(p)
        except (OSError, ValueError):
            pass
    out: list[Path] = []
    for p in found:
        try:
            fresh = p.stat().st_mtime >= since - 5
        except OSError:
            continue
        if p.suffix.lower() in IMAGE_SUFFIXES and fresh and p.resolve() not in {q.resolve() for q in out}:
            out.append(p)
    return out



def image_out_dir(project: Project, out: str) -> Path:
    """Generated images go only into the project's artifacts/."""
    path = Path(out)
    path = (path if path.is_absolute() else project.dir / path).resolve()
    if not path.is_relative_to((project.dir / "artifacts").resolve()):
        raise CaseError(f"--out must be inside the project's artifacts/ folder: {path}")
    return path



def save_images(images: list[Path], out_dir: Path) -> list[Path]:
    import shutil
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for src in images:
        dst, n = out_dir / src.name, 2
        while dst.exists():
            dst, n = out_dir / f"{src.stem}-{n}{src.suffix}", n + 1
        shutil.copyfile(src, dst)
        saved.append(dst)
    return saved



def _gemini_live_meta(role: str, task_id: str | None, name: str = "Gemini") -> tuple[str, str, str]:
    """Return (agent, phase, Spanish live message) for a role of the other family. No local paths or secrets."""
    t = f" {task_id}" if task_id else ""
    key = name.lower()
    table = {
        "code_review": ("code-reviewer", f"{key}_code_review", f"Revisando{t or ' cambios'} con {name}…"),
        "refuter": ("refuter", f"{key}_refuter", f"Refutando{t or ' informe'} con {name}…"),
        "red_team": ("red-team", f"{key}_red_team", f"Auditando seguridad{t} con {name}…"),
        "research": ("researcher", f"{key}_research", f"Buscando fuentes con {name}…"),
        "image": ("html-designer", f"{key}_image", f"Generando ilustraciones con {name}…"),
        "cheap": ("", f"{key}_cheap", f"Consultando a {name}…"),
    }
    return table.get(role, ("", f"{key}_{role}", f"Consultando a {name}…"))



def brief_folder(project: Project) -> Path:
    """One temporary folder per project, for either provider: the guard keeps the other projects out of it."""
    import tempfile
    return Path(tempfile.gettempdir()).resolve() / "case-gemini" / project.slug



def clean_briefs(inbox: Path) -> None:
    import shutil
    import time
    inbox.mkdir(parents=True, exist_ok=True)
    for old in inbox.iterdir():  # leftovers of runs that were killed
        try:
            if time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old) if old.is_dir() else old.unlink(missing_ok=True)
        except OSError:  # gone already, or still open elsewhere
            pass



def secret_among(attach: list[Path] | None) -> str | None:
    """The first attached file that holds secrets, by its own name or by that of the file it links to."""
    from leaks import is_secret_file
    return next((src.name for src in attach or [] if is_secret_file(src) or is_secret_file(src.resolve())), None)



def attach_files(brief: str, attach: list[Path], folder: Path) -> str:
    """Copies inside the project's own brief folder: its reviewer may read them, other projects may not."""
    import shutil
    folder.mkdir(exist_ok=True)
    copies = []
    for i, src in enumerate(attach, 1):
        dst = folder / f"{i:03d}-{src.name}"
        shutil.copyfile(src, dst)
        copies.append(dst)
    return brief.rstrip() + "\n\n## Attached files\n\n" + "\n".join(f"- `{p}`" for p in copies)



def codex(project: Project, role: str, brief: str, model: str | None = None, timeout: int = 900,
          attach: list[Path] | None = None, task_id: str | None = None) -> tuple[int, str, str]:
    """Run one read-only `codex exec` turn in the project's folder. Returns (exit code, answer, one-line report)."""
    import os
    import shutil
    import subprocess
    import uuid
    model = model or load_codex().get(role)
    if not model:
        return GEMINI_UNAVAILABLE, "", f"codex: no model for role '{role}' in [codex] of config.toml"
    if os.environ.get("CODEX_THREAD_ID", ""):  # Codex sets it for the commands it runs
        return GEMINI_UNAVAILABLE, "", "codex: this session is Codex already, so it would be the same model family"
    cmd = codex_review.codex_command()
    if not cmd:
        return GEMINI_UNAVAILABLE, "", "codex: the codex command was not found"
    if secret := secret_among(attach):
        return GEMINI_UNAVAILABLE, "", f"codex: {secret} was not attached: this kind of file holds secrets"
    inbox = brief_folder(project)
    folder = inbox / f"{role}-{uuid.uuid4().hex[:8]}"
    read = [r.path for r in project.repos if r.path.is_dir()] + [s.path for s in load_shared() if s.path.is_dir()]
    env = {**os.environ, "CASE_PROJECT": project.slug, "CASE_HOME": str(ENGINE), "CASE_READONLY": "1"}
    agent, phase, message = _gemini_live_meta(role, task_id, "Codex")
    try:
        clean_briefs(inbox)
        folder.mkdir()
        if attach:
            brief = attach_files(brief, attach, folder)
        started = write_live_status(project.slug, agent, phase, message, task=task_id, model=model)
        try:
            answer, report = codex_review.turn(
                cmd, model, gemini_prompt(project, role, brief, CODEX_HEADER), project.dir, read, folder,
                project.dir / "project.toml", env, timeout, web=role == "research")
        finally:
            clear_live_status(project.slug, agent=agent, task=task_id, model=model, started_at=started)
    except (OSError, CaseError, subprocess.TimeoutExpired) as exc:
        return GEMINI_UNAVAILABLE, "", f"codex: {model} did not answer ({type(exc).__name__}: {str(exc)[:300]})"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return 0 if answer else GEMINI_UNAVAILABLE, answer, f"codex: model={model} role={role} {report}"



def gemini(project: Project, role: str, brief: str, model: str | None = None, timeout: int = 900,
           attach: list[Path] | None = None, out_dir: Path | None = None,
           task_id: str | None = None) -> tuple[int, str, str]:
    """Run one read-only agy turn in the project's workspace. Returns (exit code, answer, one-line report)."""
    import os
    import shutil
    import subprocess
    import time
    import uuid
    if os.environ.get("CASE_HOST", "") == "gemini":
        return GEMINI_UNAVAILABLE, "", "gemini: this session is Gemini already, so it would be the same model family"
    model = model or load_gemini().get(role)
    if not model:
        return GEMINI_UNAVAILABLE, "", f"gemini: no model for role '{role}' in [gemini] of config.toml"
    cmd = agy_command()
    if not cmd:
        return GEMINI_UNAVAILABLE, "", "gemini: the agy command was not found"
    if secret := secret_among(attach):
        return GEMINI_UNAVAILABLE, "", f"gemini: {secret} was not attached: this kind of file holds secrets"
    hooks = project.dir / ".agents" / "hooks.json"
    try:
        synced = json.loads(hooks.read_text(encoding="utf-8")) == agy_hooks()
    except (OSError, json.JSONDecodeError):
        synced = False
    if not synced:  # without its hook, agy would run unguarded in this folder
        return GEMINI_UNAVAILABLE, "", f"gemini: the project's .agents/hooks.json is missing or out of date; run case.py sync --project {project.slug}"
    inbox, run_id = brief_folder(project), f"{role}-{uuid.uuid4().hex[:8]}"
    prompt_file = inbox / f"{run_id}.md"
    files_dir = inbox / run_id
    try:
        clean_briefs(inbox)
        if attach:
            brief = attach_files(brief, attach, files_dir)
        prompt_file.write_text(gemini_prompt(project, role, brief), encoding="utf-8")
        dirs = [str(r.path) for r in project.repos if r.path.is_dir()] + [str(s.path) for s in load_shared()]
        args = [*cmd, "-p", f"Read {prompt_file} and follow it exactly.", "--model", model, "--output-format", "json",
                "--print-timeout", f"{timeout}s"]
        for d in [*dirs, str(inbox)]:
            args += ["--add-dir", d]
        env = {**os.environ, "CASE_PROJECT": project.slug, "CASE_HOME": str(ENGINE), "CASE_READONLY": "1"}
        env.pop("CASE_GEMINI_IMAGES", None)
        if role == "image":
            env["CASE_GEMINI_IMAGES"] = "1"
        started = time.time()
        live_agent, live_phase, live_msg = _gemini_live_meta(role, task_id)
        live_started = write_live_status(project.slug, live_agent, live_phase, live_msg,
                                         task=task_id, model=model)
        try:
            res = subprocess.run(args, cwd=project.dir, env=env, capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=timeout + 60)
        finally:
            clear_live_status(project.slug, agent=live_agent, task=task_id, model=model, started_at=live_started)
    except (OSError, CaseError, subprocess.TimeoutExpired) as exc:
        return GEMINI_UNAVAILABLE, "", f"gemini: {model} did not answer ({type(exc).__name__}: {exc})"
    finally:
        try:
            prompt_file.unlink(missing_ok=True)
            shutil.rmtree(files_dir, ignore_errors=True)
        except OSError:
            pass
    try:
        out = json.loads(res.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        tail = (res.stderr or res.stdout).strip().splitlines()[-1:] or ["no output"]
        return GEMINI_UNAVAILABLE, "", f"gemini: {model} failed (exit {res.returncode}): {tail[0][:300]}"
    usage = out.get("usage") or {}
    report = (f"gemini: model={model} role={role} status={out.get('status')} tokens={usage.get('total_tokens', '?')} "
              f"seconds={round(float(out.get('duration_seconds') or 0), 1)}")
    if out.get("status") != "SUCCESS" or not str(out.get("response", "")).strip():
        return GEMINI_UNAVAILABLE, "", report + f" error={str(out.get('error', ''))[:300]}"
    answer = str(out["response"]).strip()
    if role == "image":
        images = generated_images(str(out.get("conversation_id") or ""), answer, started)
        if not images:
            return GEMINI_UNAVAILABLE, answer, report + " error=no image was produced"
        if out_dir is not None:
            try:
                images = save_images(images, out_dir)
            except OSError as exc:
                return GEMINI_UNAVAILABLE, answer, report + f" error=could not save the images ({exc})"
        answer += "\n\n## Images saved\n\n" + "\n".join(f"- `{p}`" for p in images)
        report += f" images={len(images)}"
    return 0, answer, report
