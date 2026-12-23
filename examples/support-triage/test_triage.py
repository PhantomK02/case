from triage import TEAMS, triage

assert triage("") in TEAMS
assert triage("Where is my parcel?") in TEAMS
