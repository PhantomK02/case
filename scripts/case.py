"""CASE command line.

    python scripts/case.py status --json [--project <slug>]   read-only state for TARS (no local paths)
    python scripts/case.py board [--project <slug>]           the open tasks and what has been checked of each one
    python scripts/case.py workspace --project <slug>         prints the project's workspace folder
    python scripts/case.py sync [--project <slug>]            writes .claude/settings.json and CLAUDE.md (and the hub)
    python scripts/case.py hub                                prints the hub workspace folder
    python scripts/case.py shared [--id <id>]                 prints shared folders, or one folder's path
    python scripts/case.py project new <slug> --vault <id> --name "..." --prefix ABC [--git-provider ...]
    python scripts/case.py check [--project <slug>]           validates configuration, projects, tasks and plugin
    python scripts/case.py next-id [--project <slug>]         prints the next free task id
    python scripts/case.py verify --project <slug> [--task <id>]  runs the repos' test_command (0 pass, 1 fail)
    python scripts/case.py setup                              installs or updates the Claude Code plugin
    python scripts/case.py trust --project <slug> --yes       marks the project folder as trusted in ~/.claude.json

Exit codes: 0 ok, 1 validation problems, 2 unknown project or bad configuration.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reviewers  # noqa: E402
from case_core import (  # noqa: E402
    GEMINI_ROLES, GIT_PROVIDERS, CaseError, Project, Vault, find_project, holdout_dir, hub_dir, is_within,
    load_codex, load_shared, load_vaults, scan,
)
from checks import accept, check, verify  # noqa: E402
from plugin_setup import setup, trust, update, write_launchers  # noqa: E402
from reviewers import codex, gemini, image_out_dir, open_in_agy, review_context  # noqa: E402
from status import SCHEMA_VERSION, build_status  # noqa: E402
from workspace import new_project, sync_hub, sync_project  # noqa: E402


# --- tasks -------------------------------------------------------------------------------------------

def pick_project(vaults: list[Vault], slug: str | None) -> Project:
    """The project named, else CASE_PROJECT, else the project whose folder contains the current directory."""
    import os
    slug = slug or os.environ.get("CASE_PROJECT", "").strip()
    if slug:
        return find_project(slug, vaults)
    here = Path.cwd().resolve()
    for p in scan(vaults)[0]:
        if is_within(here, p.dir):
            return p
    raise CaseError("no project given: use --project <slug> or run inside a project folder")



def project_of(vaults: list[Vault], slug: str | None, task_id: str | None) -> Project:
    """The project of a task: the one named or open in this session; else, the only one with the prefix of its ID."""
    import os
    prefix = (task_id or "").rpartition("-")[0].upper()
    if not slug and not os.environ.get("CASE_PROJECT", "").strip():
        if found := next((p for p in scan(vaults)[0] if p.prefix == prefix), None):
            return found
    project = pick_project(vaults, slug)
    if prefix and prefix != project.prefix:
        raise CaseError(f"{task_id} is not a task of '{project.slug}', whose IDs start with {project.prefix}-")
    return project



def next_id(project: Project) -> str:
    pattern = re.compile(rf"^{re.escape(project.prefix)}-(\d{{3,}})(?:-|\.md$)")
    folder = project.dir / "tasks"
    numbers = [int(m.group(1)) for f in (folder.glob("*.md") if folder.is_dir() else []) if (m := pattern.match(f.name))]
    return f"{project.prefix}-{max(numbers, default=0) + 1:03d}"


# --- CLI ---------------------------------------------------------------------------------------------

def task_argument(command: argparse.ArgumentParser, about: str = "the task") -> None:
    command.add_argument("id_given", nargs="?", metavar="TASK", help=f"{about}, for example SHOP-012")
    command.add_argument("--task", metavar="TASK", help="the same, as an option")



def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="case.py", description="CASE command line")
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status", help="read-only state as JSON")
    st.add_argument("--json", action="store_true", help="JSON output (the only format for now)")
    st.add_argument("--project")
    bd = sub.add_parser("board", help="open tasks and what has been checked of each one, in the terminal")
    bd.add_argument("--project", help="default: the project you are in, or all of them")
    rt = sub.add_parser("retro", help="what has gone wrong more than once in a project, from its records (no model, changes nothing)")
    rt.add_argument("--project", help="default: CASE_PROJECT or the project folder you are in")
    rt.add_argument("--days", type=int, default=30, help="blocked calls of the last DAYS days (default 30)")
    ws = sub.add_parser("workspace", help="print a project's workspace folder")
    ws.add_argument("--project", required=True)
    sy = sub.add_parser("sync", help="regenerate workspace files")
    sy.add_argument("--project")
    pr = sub.add_parser("project", help="manage projects")
    prs = pr.add_subparsers(dest="action", required=True)
    pn = prs.add_parser("new")
    pn.add_argument("slug")
    pn.add_argument("--vault", required=True)
    pn.add_argument("--name", required=True)
    pn.add_argument("--prefix", required=True)
    pn.add_argument("--git-provider", default="none", choices=GIT_PROVIDERS)
    ck = sub.add_parser("check", help="validate configuration, projects and plugin")
    ck.add_argument("--project")
    vf = sub.add_parser("verify", help="run the tests of the project's repos (no model)")
    vf.add_argument("--project", help="default: the task's, CASE_PROJECT or the project folder you are in")
    task_argument(vf, "only the repo of this task")
    se = sub.add_parser("seal", allow_abbrev=False,
                        help="is the task's code still the one that was reviewed? (exit 0: yes)")
    se.add_argument("--approve", action="store_true", help="seal the reviewed code; needs a recorded review unless --manual")
    se.add_argument("--reviewed", metavar="FINGERPRINT", help="with --approve: what the reviewer saw (optional if recorded)")
    se.add_argument("--reviewer", help="with --approve --manual: who reviewed it, with the model")
    se.add_argument("--manual", action="store_true", help="with --approve (user only): seal without a recorded review from `case.py ask`")
    sb = sub.add_parser("sabotage", help="do the tests notice small faults in the task's changed lines? (Python, JavaScript, TypeScript)")
    sb.add_argument("--max", type=int, default=12, help="faults to try (default 12)")
    sb.add_argument("--seconds", type=int, default=90, help="total time (default 90)")
    for command in (se, sb):
        task_argument(command)
        command.add_argument("--project", help="default: CASE_PROJECT or the project folder you are in")
        command.add_argument("--repo", help="default: the task's repo")
        command.add_argument("--base", help="base branch (default: origin/HEAD, main, master or develop)")
    sb.add_argument("--tests", metavar="COMMAND", help="run only these tests instead of the repo's test_command")
    rd = sub.add_parser("ready", help="is a code task complete enough to implement it? (exit 0: yes)")
    pf = sub.add_parser("preflight", help="before a commit: identity, branch, secrets and seal of a task's change")
    pf.add_argument("--repo", help="default: the task's repo")
    pf.add_argument("--base", help="base branch (default: origin/HEAD, main, master or develop)")
    for command in (rd, pf):
        task_argument(command)
        command.add_argument("--project", help="default: CASE_PROJECT or the project folder you are in")
    sc = sub.add_parser("secrets", help="look for secrets in the last commits of the project's repos (never prints them)")
    sc.add_argument("--project", help="default: CASE_PROJECT or the project folder you are in")
    sc.add_argument("--repo", help="only this repo (default: all of them)")
    sc.add_argument("--commits", type=int, default=50, help="how many, counting every branch (default 50)")
    dm = sub.add_parser("demo", help="see the checks work on a made-up project, in a temporary folder (no model)")
    dm.add_argument("--pause", type=float, default=0, metavar="SECONDS", help="wait after each answer, to read or record it")
    dm.add_argument("--keep", action="store_true", help="do not delete the temporary folder")
    wt = sub.add_parser("worktree", help="a folder of its own for a task's branch, to work on two tasks at once; without "
                                         "a task, list them")
    task_argument(wt)
    wt.add_argument("--project", help="default: CASE_PROJECT, the project folder you are in or the task's prefix")
    wt.add_argument("--branch", help="the branch, if the task names none (it is written in the task)")
    wt.add_argument("--base", help="where a new branch starts (default: the repo's base)")
    wt.add_argument("--remove", action="store_true", help="remove the folder, if nothing in it would be lost; the branch stays")
    ac = sub.add_parser("accept", help="for the user: move a task from review to done")
    task_argument(ac)
    ac.add_argument("--project", help="default: CASE_PROJECT or the project folder you are in")
    ac.add_argument("--yes", action="store_true", help="do not ask")
    ev = sub.add_parser("evaluate", help="for the user: run the evaluation of a task's repo ([repos.eval]); it may cost money")
    task_argument(ev)
    ev.add_argument("--project", help="default: the task's project")
    ev.add_argument("--repo", help="default: the task's repo")
    ev.add_argument("--timeout", type=int, default=1800, help="seconds (default 1800)")
    ho = sub.add_parser("holdout", help="for the user: run the tests agents do not see, with their output")
    ho.add_argument("--project", help="default: the project you are in")
    ho.add_argument("--timeout", type=int, default=280, help="seconds for each repo (default 280)")
    hs = sub.add_parser("history", allow_abbrev=False, help="old versions of a project's notes and tasks (local, optional)")
    hs.add_argument("path", nargs="?", help="only this file or folder")
    hs.add_argument("--project", help="default: CASE_PROJECT or the project folder you are in")
    hs.add_argument("--save", action="store_true", help="save the current state now")
    hs.add_argument("--restore", action="store_true", help="for the user: bring back the last version of PATH, or the one of --at")
    hs.add_argument("--at", metavar="VERSION", help="with --restore: a version of the list")
    hs.add_argument("--on", metavar="VAULT", help="for the user: turn it on for a vault")
    hs.add_argument("--folder", help="with --on: where to keep it (default: case-history, next to the vault)")
    sub.add_parser("init", help="for the user: set up CASE for the git repo you are in, asking first")
    ni = sub.add_parser("next-id", help="print the next free task id of a project")
    ni.add_argument("--project", help="default: CASE_PROJECT or the project folder you are in")
    sub.add_parser("setup", help="install or update the case plugin in Claude Code")
    sub.add_parser("update", help="for the user: bring CASE up to date (git pull), then setup and sync")
    sub.add_parser("hub", help="print the hub workspace folder")
    sh = sub.add_parser("shared", help="print shared folders (or the path of one with --id)")
    sh.add_argument("--id")
    gm = sub.add_parser("ask", aliases=["gemini"],
                        help="ask the other model family for a read-only review or task in a project: Gemini (agy) or "
                             "Codex, whichever has the role in config.toml (`gemini`: always Gemini)")
    gm.add_argument("--role", required=True, choices=GEMINI_ROLES)
    gm.add_argument("--project", help="default: CASE_PROJECT or the project folder you are in")
    src = gm.add_mutually_exclusive_group()
    src.add_argument("--brief", help="what to do, with the files to read")
    src.add_argument("--brief-file", help="a file with the brief")
    gm.add_argument("--task", help="code_review: add the task's diff, commits, uncommitted work and test results")
    gm.add_argument("--base", help="code_review: base branch (default: origin/HEAD, main, master or develop)")
    gm.add_argument("--attach", action="append", default=[], help="a file it may read (repeatable): page images, a PDF, audio, video")
    gm.add_argument("--out", help="image: folder inside the project's artifacts/ where the images are saved")
    gm.add_argument("--model", help="override the model from config.toml")
    gm.add_argument("--timeout", type=int, default=900, help="seconds (default 900)")
    op = sub.add_parser("open", help="for you: open Claude Code in the project's folder, from its repo or from anywhere; after "
                                     "--, arguments for claude (casectl open -- --continue)")
    op.add_argument("target", nargs="?", help="a project or a task (default: the project of the folder you are in)")
    ag = sub.add_parser("agy", help="open a project in Antigravity (agy), the fallback host when Claude Code is not available")
    ag.add_argument("--project", help="default: CASE_PROJECT or the project folder you are in")
    ag.add_argument("agy_args", nargs=argparse.REMAINDER, help="after --: arguments for agy (for example --model)")
    tr = sub.add_parser("trust", help="mark a project folder as trusted in ~/.claude.json")
    tr.add_argument("--project", required=True)
    tr.add_argument("--yes", action="store_true", help="confirm the change to ~/.claude.json")
    argv = list(sys.argv[1:] if argv is None else argv)
    for_claude: list[str] = []
    if argv[:1] == ["open"] and "--" in argv:  # argparse would take the first one as the project
        cut = argv.index("--")
        argv, for_claude = argv[:cut], argv[cut + 1:]
    a = ap.parse_args(argv)
    if hasattr(a, "id_given"):
        if a.id_given and a.task and a.id_given.upper() != a.task.upper():
            ap.error(f"two tasks given: {a.id_given} and {a.task}")
        a.task = (a.id_given or a.task or "").upper() or None
        if not a.task and a.cmd not in ("verify", "worktree"):
            ap.error("give a task, for example SHOP-012")

    try:
        if a.cmd == "demo":
            import demo
            return demo.run_demo(max(0, a.pause), a.keep)
        if a.cmd == "setup":
            for line in [*setup(), *write_launchers()]:
                print(line)
            return 0
        if a.cmd == "update":
            return update()
        if a.cmd == "init":
            import init_repo
            return init_repo.init(Path.cwd())
        vaults = load_vaults()
        if a.cmd == "trust":
            project = find_project(a.project, vaults)
            if not a.yes:
                print(f"This marks {project.dir} as trusted in ~/.claude.json (a backup is kept as "
                      ".claude.json.case-backup). Run again with --yes to confirm.")
                return 1
            print(f"trusted {project.slug}: {trust(project)}")
            return 0
        if a.cmd == "status":
            try:
                out = build_status(vaults, a.project)
            except CaseError as exc:
                print(json.dumps({"schema_version": SCHEMA_VERSION, "error": str(exc)}))
                return 2
            print(json.dumps(out, ensure_ascii=False, indent=None if a.json else 2))
            return 0
        if a.cmd == "board":
            import board
            try:
                only = pick_project(vaults, a.project).slug
            except CaseError:
                if a.project or os.environ.get("CASE_PROJECT", "").strip():
                    raise
                only = None
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(errors="replace")  # a console that lacks some character of a title
            print(board.board(vaults, only))
            return 0
        if a.cmd == "retro":
            import retro
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(errors="replace")
            print(retro.retro(pick_project(vaults, a.project), max(1, min(a.days, 36500))))
            return 0
        if a.cmd in ("ask", "gemini"):
            project = pick_project(vaults, a.project)
            brief = Path(a.brief_file).read_text(encoding="utf-8") if a.brief_file else (a.brief or "")
            review_meta = None
            if a.task:
                reviewers.LAST_REVIEW_META = None
                ctx = review_context(project, a.task, a.base, tests=a.role != "red_team")
                review_meta = (reviewers.LAST_REVIEW_META if reviewers.LAST_REVIEW_META
                               and reviewers.LAST_REVIEW_META[:2] == (project.slug, a.task) else None)
                brief = (brief or f"Review task {a.task}.") + "\n\n" + ctx
            if not brief.strip():
                raise CaseError("give --brief, --brief-file or --task")
            attach = [Path(f) for f in a.attach]
            missing = [str(f) for f in attach if not f.is_file()]
            if missing:
                raise CaseError(f"attached file not found: {', '.join(missing)}")
            if (a.role == "image") != bool(a.out):
                raise CaseError("--out is required with --role image, and only valid with it")
            out_dir = image_out_dir(project, a.out) if a.out else None
            use_codex = a.cmd == "ask" and a.role in load_codex()
            if use_codex:
                code, text, report = codex(project, a.role, brief, a.model, a.timeout, attach, task_id=a.task)
            else:
                code, text, report = gemini(project, a.role, brief, a.model, a.timeout, attach, out_dir, task_id=a.task)
            if text:
                print(text)
            if code == 0 and a.role == "code_review" and a.task and review_meta:
                import gates
                verdict = gates.parse_verdict(text)
                m = re.search(r"\bmodel=(\S+)", report)
                who = f"{'Codex' if use_codex else 'Gemini'} ({m.group(1) if m else 'unknown'})"
                gates.record_review(project, a.task, review_meta[2], review_meta[3], who, verdict or "unparsed")
                report += f" review={verdict or 'unparsed'}"
            print(report, file=sys.stderr)
            return code
        if a.cmd == "workspace":
            print(find_project(a.project, vaults).dir)
            return 0
        if a.cmd == "sync":
            projects = [find_project(a.project, vaults)] if a.project else scan(vaults)[0]
            for p in projects:
                for note in sync_project(p):
                    print(note, file=sys.stderr)
                print(f"synced {p.slug}")
            if not a.project:
                print(f"synced hub: {sync_hub(vaults)}")
            return 0
        if a.cmd == "shared":
            folders = load_shared()
            if a.id:
                match = next((s for s in folders if s.id == a.id), None)
                if match is None:
                    raise CaseError(f"no shared folder '{a.id}' in config.toml")
                print(match.path)
            else:
                for s in folders:
                    print(f"{s.id}\t{s.access}\t{s.path}")
            return 0
        if a.cmd == "open":
            import open_session
            return open_session.open_session(vaults, a.target, for_claude)
        if a.cmd == "agy":
            extra = a.agy_args[1:] if a.agy_args[:1] == ["--"] else a.agy_args
            return open_in_agy(pick_project(vaults, a.project), extra)
        if a.cmd == "hub":
            print(hub_dir())
            return 0
        if a.cmd == "project":
            p = new_project(vaults, a.slug, a.vault, a.name, a.prefix, a.git_provider)
            print(f"created {p.slug} in vault {p.vault.id}: {p.dir}")
            return 0
        if a.cmd == "verify":
            code, text = verify(project_of(vaults, a.project, a.task), a.task)
            print(text)
            return code
        if a.cmd == "worktree":
            import worktrees
            if not a.task:
                if a.remove or a.branch or a.base:
                    raise CaseError("give a task, for example SHOP-012")
                print("\n".join(worktrees.listing(pick_project(vaults, a.project))))
                return 0
            project = project_of(vaults, a.project, a.task)
            print(worktrees.remove(project, a.task) if a.remove else
                  "\n".join(worktrees.create(project, a.task, a.branch, a.base)))
            return 0
        if a.cmd == "accept":
            return accept(project_of(vaults, a.project, a.task), a.task, a.yes)
        if a.cmd == "holdout":
            import gates
            project = pick_project(vaults, a.project)
            hidden = [r for r in project.repos if r.holdout_command]
            if not hidden:
                raise CaseError(f"no repo of '{project.slug}' has a holdout_command in project.toml")
            results = [gates.run_holdout(project, r, a.timeout, show=True) for r in hidden]
            for (ok, text), r in zip(results, hidden):
                print(f"{'PASS' if ok else 'FAIL'} {text} ({holdout_dir(project, r)})")
            return 0 if all(ok for ok, _ in results) else 1
        if a.cmd == "evaluate":
            import evals
            import gates
            project = project_of(vaults, a.project, a.task)
            return evals.evaluate(project, gates.task_repo(project, a.task, a.repo)[0], a.timeout)
        if a.cmd == "history":
            import history
            if a.on:
                return history.turn_on(vaults, a.on, a.folder)
            return history.command(pick_project(vaults, a.project), a.path, a.save, a.restore, a.at)
        if a.cmd == "sabotage":
            import gates
            import sabotage
            project = project_of(vaults, a.project, a.task)
            repo, _ = gates.task_repo(project, a.task, a.repo)
            before = gates.fingerprint(*gates.current_state(project, a.task, repo, a.base))
            code, text = sabotage.sabotage(repo, a.base, max(1, a.max), a.seconds, a.tests)
            print(text)
            if gates.fingerprint(*gates.current_state(project, a.task, repo, a.base)) == before:
                gates.keep_sabotage(project, a.task, repo, before, code, text)
            return code
        if a.cmd == "ready":
            import preflight
            missing = preflight.ready(project_of(vaults, a.project, a.task), a.task)
            print("\n".join([f"{a.task}: not ready", *(f"  {m}" for m in missing)]) if missing else f"{a.task}: ready")
            return 1 if missing else 0
        if a.cmd == "preflight":
            import preflight
            stops, notes = preflight.preflight(project_of(vaults, a.project, a.task), a.task, a.repo, a.base)
            for line in [*(f"STOP {s}" for s in stops), *(f"look {n}" for n in notes)]:
                print(line)
            print(f"{a.task}: " + ("do not commit yet" if stops else "ready to commit"))
            return 1 if stops else 0
        if a.cmd == "secrets":
            import gates
            import leaks
            project, total = pick_project(vaults, a.project), 0
            repos = [r for r in project.repos if a.repo in (None, r.name)]
            if a.repo and not repos:
                raise CaseError(f"no repo '{a.repo}' in {project.slug}: {', '.join(r.name for r in project.repos) or 'none'}")
            for r in repos:
                found = leaks.scan_history(gates.top_folder(r.path), max(1, a.commits))
                total += len(found)
                for line in leaks.describe(found, 50):
                    print(f"{r.name}: {line}")
            print(f"{total} possible secret(s) in the last {max(1, a.commits)} commits of each repo")
            return 1 if total else 0
        if a.cmd == "seal":
            import gates
            project = project_of(vaults, a.project, a.task)
            if a.approve:
                if a.manual:
                    if os.environ.get("CLAUDECODE") or os.environ.get("CODEX_THREAD_ID"):
                        raise CaseError("--manual is only for the user's own terminal, not an agent session")
                    if not a.reviewed or not (a.reviewer or "").strip():
                        raise CaseError("--approve --manual needs --reviewed <fingerprint> and --reviewer <who>")
                gates.approve(project, a.task, a.reviewed, (a.reviewer or "").strip(), a.repo, a.base,
                              require_review=not a.manual)
            code, text = gates.seal_report(project, a.task, a.repo, a.base)
            print(text)
            return code
        if a.cmd == "next-id":
            print(next_id(pick_project(vaults, a.project)))
            return 0
        if a.cmd == "check":
            problems = check(vaults, a.project)
            for line in problems:
                print(line)
            print(f"{len(problems)} problem(s)")
            return 1 if problems else 0
    except CaseError as exc:
        print(f"case: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
