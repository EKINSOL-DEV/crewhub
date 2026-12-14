"""CL-734: a work session's name has two rules, and each is written in several homes that must stay equal (in memory; the files are read as text where they cannot be imported).

RULE 1, what a person types and postman delivers to: `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` (a project's and the lead's session, the client's `NAME`, the web's form).
RULE 3, what the lane watch observes: `^[a-z][a-z0-9_-]{0,31}$` (lane reports, runtime, the watcher's own copy).
They guard different things and are NOT one rule: every rule-3 name passes rule 1, and a rule-1 name may fail rule 3 (never watched; the watcher's refusal says which name and why).
This test keeps each home equal to the others and says the one-way relation on a table of names. Rule 4 (the team snapshot's ident, a superset of rule 1) and the client's loosest shell check are other things."""

import re
from pathlib import Path

import crewhub
import lane_sweep

from crewhub_loops import settings
from crewhub_loops.contracts import lanes
from crewhub_loops.domain import project_rules, runtime

ROOT = Path(__file__).resolve().parents[3]


def _web_session_name() -> str:
    found = re.findall(
        r"^export const SESSION_NAME = /(.+)/;$",
        (ROOT / "apps/web/src/components/placement/placement.ts").read_text(),
        flags=re.MULTILINE,
    )
    assert len(found) == 1, "placement.ts: the SESSION_NAME line is not there exactly once"
    return found[0]


def test_every_home_of_each_session_rule_is_equal_and_every_rule_3_name_passes_rule_1() -> None:
    rule_1 = {
        "project_rules.SESSION_RE": project_rules.SESSION_RE.pattern,
        "settings.LEAD_SESSION_PATTERN": settings.LEAD_SESSION_PATTERN,
        "crewhub.NAME (used for a session)": crewhub.NAME.pattern,
        "placement.ts SESSION_NAME": _web_session_name(),
    }
    rule_3 = {
        "contracts/lanes.SESSION_RE": lanes.SESSION_RE.pattern,
        "domain/runtime.SESSION_RE": runtime.SESSION_RE.pattern,
        "lane_sweep.SESSION_RE": lane_sweep.SESSION_RE.pattern,
    }
    assert len(set(rule_1.values())) == 1, f"rule 1 differs between its homes: {rule_1}"
    assert len(set(rule_3.values())) == 1, f"rule 3 differs between its homes: {rule_3}"
    watcher = (
        ROOT / "scripts/lane-watch"
    ).read_text()  # the watcher holds NO pattern of its own: it asks `lane_sweep.SESSION_RE`
    assert "lane_sweep.SESSION_RE.fullmatch" in watcher and "[a-z][a-z0-9_-]" not in watcher
    one, three = re.compile(next(iter(rule_1.values()))), re.compile(next(iter(rule_3.values())))
    both = [
        "a",
        "acme",
        "codex",
        "my_session",
        "a-b_c",
        "a" * 32,
    ]  # rule 3 names: every one passes rule 1
    only_one = [
        "Acme.Team",  # an upper-case letter and a dot
        "1abc",  # a digit first
        "A",  # upper case
        "a.b",  # a dot
        "a" * 33,  # 33 to 64 characters
        "a" * 64,
    ]
    neither = ["", "-x", "_x", "a b", "a/b", "a" * 65]
    assert all(three.fullmatch(n) and one.fullmatch(n) for n in both)
    assert all(one.fullmatch(n) and not three.fullmatch(n) for n in only_one), (
        "a name rule 1 takes and rule 3 refuses"
    )
    assert not any(one.fullmatch(n) or three.fullmatch(n) for n in neither)
