from __future__ import annotations

import os
import subprocess
import sys

import demo
import pytest
import record_demo
from case_core import CaseError
from conftest import ENGINE


def test_demo_works_without_a_config_and_leaves_nothing(tmp_path):
    temp, home = tmp_path / "temp ñ", tmp_path / "home"
    temp.mkdir()
    home.mkdir()
    env = {**os.environ, "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp), "HOME": str(home),
           "USERPROFILE": str(home), "CASE_CONFIG": str(tmp_path / "missing.toml"), "CASE_PROJECT": "other",
           "PYTHONIOENCODING": "utf-8"}
    res = subprocess.run([sys.executable, str(ENGINE / "scripts" / "case.py"), "demo"], cwd=tmp_path, env=env,
                         capture_output=True, text=True, encoding="utf-8", timeout=110)
    assert res.returncode == 0, res.stderr
    out = " ".join(res.stdout.split())
    for text in ("Blocked by the CASE safety hook: force push", "stay inside it", "allowed", "2 not", " 0 not",
                 "seal: valid", "seal: EXPIRED", "covers this content: fees.py"):
        assert text in out
    assert str(tmp_path) not in res.stdout and tmp_path.as_posix() not in res.stdout  # fit for a recording
    assert not list(temp.iterdir()) and not list(home.iterdir())


def test_demo_does_not_hide_an_unexpected_answer(tmp_path):
    with pytest.raises(CaseError, match="did not go as expected"):
        demo.Demo(tmp_path / "d", 0).expect(2, (0, "allowed"))


def test_the_recording_keeps_colours_and_scrolls():
    screen = record_demo.Screen()
    screen.feed("\033[1m$ x\033[0m\n\033[31mno\n  way\033[0m\nok\n")
    command, no, way, ok = screen.visible()
    assert command[0] == ("$", record_demo.STRONG, True) and ok[0] == ("o", record_demo.TEXT, False)
    assert no[0][1] == way[-1][1] == record_demo.COLORS["31"]  # a colour lasts until it is reset
    screen.feed("line\n" * record_demo.ROWS)
    assert len(screen.visible()) == record_demo.ROWS and screen.visible()[0][0][0] == "l"
