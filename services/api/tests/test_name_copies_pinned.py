"""CL-734 (part 2): the copies of a name rule that no test held: the web's three, the project contract's session pattern, and two copies that are LOOSER than the server's rule on purpose.
Read as TEXT, the way `test_host_name_copies_pinned.py` reads the host side (it supplies the helpers); in memory. Invariant, for honest mistakes (a copy edited on one side), not a hostile caller:
a web copy of an agent's name or a project slug is the server's own, and the two looser copies stay exactly as they are until someone decides otherwise (a change of either fails here).

The web: `apps/web/src/api/types.ts` `AGENT_NAME` (agent name, anchored), `components/settings/projects/wizard.ts` `SLUG_RE` (slug, anchored), `pages/setupRules.ts` (`ID_RE` is `AGENT_NAME`, and
the id inside a pasted `#code=...&id=...` link is the name WITHOUT anchors). The session copy of the web (`placement.ts`) is held by `test_session_name_rules.py`.
KNOWN LOOSER COPIES (not tightened; what they let through the server does not take: no such project for a slug it never stores (404), no running lane for a name longer than 32 (`agent_unknown`)): `clients/crewhub.py` `PROJECT_SLUG` (also upper case and dots: the command line's first look at `--project`) and `domain/scheduled_tasks.py` `_LANE`
(a scheduled task's lane name up to 40 characters, not 32)."""

import re

from crewhub_loops.domain import project_rules
from test_host_name_copies_pinned import AGENT, SLUG, _assigned, _once, _text, _unanchored

# the exact text of each known looser copy: a change of either fails the test below
LOOSE_SLUG = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
LOOSE_LANE = r"^[a-z0-9][a-z0-9-]{1,39}$"


def test_the_webs_copies_of_an_agents_name_and_a_project_slug_equal_the_servers() -> None:
    wrong = []
    agent_name = _once("apps/web/src/api/types.ts", r"^export const AGENT_NAME = /(.+)/;?$")
    slug_re = _once(
        "apps/web/src/components/settings/projects/wizard.ts", r"^export const SLUG_RE = /(.+)/;?$"
    )
    link_id = _once("apps/web/src/pages/setupRules.ts", r"\(\?:&id=\((.+?)\)\)\?\$/\.exec")
    for what, found, theirs in (
        ("types.ts AGENT_NAME", agent_name, AGENT),
        ("wizard.ts SLUG_RE", slug_re, SLUG),
        ("setupRules.ts the id of a pasted link (no anchors)", link_id, _unanchored(AGENT)),
    ):
        if found != theirs:
            wrong.append(f"{what}: the file holds {found!r}, the server's is {theirs!r}")
    assert not wrong, "a web copy differs from the server's: " + "; ".join(wrong)
    _once(
        "apps/web/src/pages/setupRules.ts", r"^export const (ID_RE) = AGENT_NAME;$"
    )  # `ID_RE` is the same constant: nothing of its own to differ


def test_the_project_contracts_session_pattern_is_rule_1() -> None:
    found = _once(
        "services/api/src/crewhub_loops/contracts/projects.py",
        r'^HerdrSession = Annotated\[str, Field\(pattern=r"([^"]+)"\)\]$',
    )
    assert found == project_rules.SESSION_RE.pattern, (
        "contracts/projects.py HerdrSession differs from rule 1 (project_rules.SESSION_RE)"
    )


def test_the_two_known_looser_copies_stay_as_they_are_and_the_server_does_not_take_what_they_let_through() -> (
    None
):
    assert _assigned("clients/crewhub.py", "PROJECT_SLUG") == LOOSE_SLUG, (
        "clients/crewhub.py PROJECT_SLUG changed: update this test and its comment on purpose"
    )
    assert (
        _assigned("services/api/src/crewhub_loops/domain/scheduled_tasks.py", "_LANE") == LOOSE_LANE
    ), "scheduled_tasks._LANE changed: update this test and its comment on purpose"
    slug, server_slug = re.compile(LOOSE_SLUG), re.compile(SLUG)
    lane, server_lane = re.compile(LOOSE_LANE), re.compile(AGENT)
    for name in ("a", "acme-ops", "a-b", "a" * 64):  # everything the server takes, the copy takes
        assert slug.fullmatch(name) and server_slug.fullmatch(name)
    for name in (
        "Acme-Ops",
        "my.project",
        "A1",
    ):  # upper case and dots: the copy lets them through; the server never stores such a slug, so a lookup is a 404
        assert slug.fullmatch(name) and not server_slug.fullmatch(name)
    for name in ("ab", "loop-lead", "a" * 32):
        assert lane.fullmatch(name) and server_lane.fullmatch(name)
    for name in (
        "a" * 33,
        "a" * 40,
    ):  # 33 to 40 characters: no lane has such a name (observed names are at most 32): the task is refused with agent_unknown
        assert lane.fullmatch(name) and not server_lane.fullmatch(name)
    assert not lane.fullmatch("a" * 41) and not slug.fullmatch("a" * 65)
    assert "known looser copy" in _text("clients/crewhub.py") and "known looser copy" in _text(
        "services/api/src/crewhub_loops/domain/scheduled_tasks.py"
    )  # the comments at the definitions
