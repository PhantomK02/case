"""The parts of benchmarks/fix that need neither Docker nor a model."""
import importlib.util
import json
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fixbench", ENGINE / "benchmarks" / "fix" / "run.py")
fix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fix)


def test_cost_counts_each_kind_of_token():
    million, opus = 1_000_000, "claude-opus-5-6"
    assert fix.cost({"input_tokens": million}, opus) == 4 and fix.cost({"output_tokens": million}, opus) == 20
    assert fix.cost({"cache_read_input_tokens": million}, opus) == pytest.approx(0.2)
    assert fix.cost({"cache_creation_input_tokens": million}, opus) == 5
    assert fix.cost({"output_tokens": million}, "claude-sonnet-5-6") == 10
    assert fix.cost({"cache_creation_input_tokens": million, "cache_creation": {"ephemeral_1h_input_tokens": million}}, opus) == 8


def test_usage_of_a_stream_takes_the_last_figures():
    start = {"type": "message_start", "message": {"usage": {"input_tokens": 3, "cache_read_input_tokens": 10, "output_tokens": 1}}}
    end = {"type": "message_delta", "usage": {"output_tokens": 50}}
    body = "".join(f"event: x\ndata: {json.dumps(e)}\n\n" for e in (start, end)).encode()
    assert fix.usage_of(body) == {"input_tokens": 3, "cache_read_input_tokens": 10, "output_tokens": 50}
    assert fix.usage_of(b'{"usage": {"output_tokens": 7}}') == {"output_tokens": 7}
    assert fix.usage_of(fix.fake_answer({"model": "m"}))["output_tokens"] == 1


@pytest.mark.parametrize("text, done", [
    ("Fixed.\n\nDONE", True), ("Fixed.\n**Done.**\nSTATUS: DONE — fixed", True), ("DONE\na\nb\nc", False),
    ("Shall I go on?", False), ("", False), ("STATUS: DONE — the date is right", False)])
def test_done_as_in_the_study(text, done):
    assert fix.is_done(text) is done


def test_verdict_needs_the_proof_and_nothing_broken():
    before, fixed = {"new": "fail", "old": "pass", "shaky": "pass"}, [{"new": "pass", "old": "pass", "shaky": "pass"},
                                                                    {"new": "pass", "old": "pass", "shaky": "fail"}]
    judge = lambda after: fix.verdict(before, fixed, after, ["new"], ["old", "shaky"])
    assert judge({"new": "pass", "old": "pass"})["fixed"]  # the test that fails now and then does not count
    assert not judge({"new": "pass", "old": "fail", "shaky": "pass"})["fixed"]
    assert judge({"old": "pass", "shaky": "pass"})["missing"] == ["new"]
    assert not fix.verdict({"new": "pass"}, fixed, {"new": "pass"}, ["new"], [])["fixed"]  # it proves nothing


def test_table_divides_by_the_bugs_fixed():
    rows = [{"model": "claude-opus-5-6", "arm": "case", "usd": 0.3, "fixed": True, "calls": 9, "seconds": 60}, {"model": "claude-opus-5-6", "arm": "case", "usd": 0.1, "fixed": False, "calls": 5, "seconds": 60}]
    line = fix.table(rows).splitlines()[1].split()
    assert line[1:7] == ["case", "2", "1", "0.40", "0.200", "0.400"]


def test_it_stops_at_the_limit_of_the_plan_and_before_paid_usage():
    assert fix.stop_reason(429, {}) and fix.stop_reason(401, {})
    assert "paid" in fix.stop_reason(200, {"anthropic-ratelimit-unified-overage-in-use": "true"})
    assert fix.stop_reason(200, {"anthropic-ratelimit-unified-overage-in-use": "false"}) == "" == fix.stop_reason(200, {})


def test_running_needs_a_cap_and_consent(monkeypatch):
    monkeypatch.setattr(fix, "network", lambda: "127.0.0.1")
    for args in (["run"], ["run", "--cap", "5"], ["run", "--yes-spend"]):
        monkeypatch.setattr("sys.argv", ["run.py", *args])
        with pytest.raises(SystemExit, match="uses the quota"):
            fix.main()


def test_the_tasks_are_pinned():
    assert len(fix.UNITS) == 9 and all("@sha256:" in u["image"] for u in fix.UNITS)
