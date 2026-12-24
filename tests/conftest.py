"""Shared fixtures: a made-up world with two vaults, two projects and fake git repos."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ENGINE / "scripts"))


def pytest_runtest_logreport(report):
    """In GitHub Actions, name each failed test where anyone can see it: the full log needs an account."""
    if report.failed and os.environ.get("GITHUB_ACTIONS"):
        why = report.longreprtext.strip().splitlines()[-1:] or ["?"]
        print(f"\n::error title=failed test::{report.nodeid}: {why[0][:300]}")


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def fake_repo(path: Path, branch: str, url: str) -> Path:
    write(path / ".git" / "HEAD", f"ref: refs/heads/{branch}\n")
    write(path / ".git" / "config", f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n')
    write(path / "README.md", "# repo\n")
    return path


def task(folder: Path, tid: str, status: str, updated: str, pr: str = "", **extra) -> None:
    lines = [f"id: {tid}", f'title: "Task {tid}"', "template: task-v2", f"status: {status}", "priority: high",
             "agent: developer", "created: 2026-12-01", f"updated: {updated}", 'repo: ""', "branch: feature/x",
             f'pr: "{pr}"', "depends_on: []", *[f"{k}: {v}" for k, v in extra.items()]]
    write(folder / "tasks" / f"{tid}-x.md", "---\n" + "\n".join(lines) + f"\n---\n\n# {tid}\n")


@pytest.fixture
def world(tmp_path, monkeypatch):
    personal, work = tmp_path / "vault-personal", tmp_path / "vault-work"
    shop_repo = fake_repo(tmp_path / "repos" / "shop", "feature/cart", "git@github.com:someone/shop.git")
    billing_repo = fake_repo(tmp_path / "repos" / "billing", "develop", "https://jane@bitbucket.org/acme/billing.git")

    write(tmp_path / "config.toml", f"""
[[vaults]]
id = "personal"
name = "Personal"
path = "{personal.as_posix()}"

[[vaults]]
id = "work"
name = "Work"
path = "vault-work"

[hub]
path = "hub"

[[shared]]
id = "inbox"
path = "inbox"
access = "read"

[[shared]]
id = "library"
path = "library"
access = "write"
""")
    shop = personal / "projects" / "shop"
    write(shop / "project.toml", f"""
name = "Shop"
prefix = "SHOP"
git_provider = "github"
commit_email = "me@example.com"

[[repos]]
name = "shop"
path = "{shop_repo.as_posix()}"
""")
    billing = work / "projects" / "billing"
    write(billing / "project.toml", """
name = "Billing API"
prefix = "BIL"
git_provider = "bitbucket"

[[repos]]
name = "billing"
path = "../../../repos/billing"

[[rules]]
text = "No push except for PRO deploys"
level = "block"
deny = ['\\bgit\\b[^|;&]*\\bpush\\b']
""")
    task(billing, "BIL-001", "in_progress", "2026-12-10", "https://bitbucket.org/acme/billing/pull-requests/42", pr_state="open")
    task(billing, "BIL-002", "in_progress", "2026-12-12")
    task(billing, "BIL-003", "done", "2026-12-01")
    write(billing / "tasks" / "BIL-004-bad.md", "---\nid: BIL-004\nstatus: pending\n---\n")
    write(billing / "journal" / "2026-12-12.md",
          "---\ntemplate: journal-v2\n---\n\n## Registro\n\n- 10:00 BIL-001 — x\n\n## Cierre\n\n- **Foco**: retries in the importer\n")
    write(billing / "research" / "2026-12-10-queues.md", "---\ndate: 2026-12-10\ntopic: Queue options\n---\n\n# Queues\n")

    monkeypatch.setenv("CASE_CONFIG", str(tmp_path / "config.toml"))
    for folder in ("hub", "inbox", "library"):
        (tmp_path / folder).mkdir()
    write(tmp_path / "inbox" / "notes.pdf", "pdf")
    home = tmp_path / "home"  # fake user folder: never touch the real ~/.claude
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    return {"root": tmp_path, "shop": shop, "billing": billing, "shop_repo": shop_repo, "billing_repo": billing_repo,
            "personal": personal, "work": work, "home": home,
            "hub": tmp_path / "hub", "inbox": tmp_path / "inbox", "library": tmp_path / "library"}
