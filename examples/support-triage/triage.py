"""Sorts a support message. The model is simulated: it follows the word lists of the prompt literally."""

import re
from pathlib import Path

PROMPT = Path(__file__).parent / "prompts" / "triage.md"
TEAMS = ("billing", "delivery", "account")


def answer(prompt: str, message: str) -> str:
    """Stands in for the call to a model."""
    words = set(re.findall(r"[a-z]+", message.lower()))
    lists = {team: set(re.findall(r"[a-z]+", line)) for team, line in re.findall(r"(?m)^(\w+): (.*)$", prompt)}
    best = max(lists, key=lambda team: len(words & lists[team]), default="account")
    return best if words & lists.get(best, set()) else "account"


def triage(message: str) -> str:
    team = answer(PROMPT.read_text(encoding="utf-8"), message)
    return team if team in TEAMS else "account"
