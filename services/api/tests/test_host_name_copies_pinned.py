"""CL-697: the host tools' copies of an agent's name and of a project slug equal the server's (`ids.PRINCIPAL_ID_RE`, `ids.PROJECT_SLUG_RE`).

The server writes each shape once (CL-646, pinned on the server by `test_name_rules.py`). The tools that run on a person's computer are standard library only and cannot import it, so
each carries its own copy; until now nothing kept those copies equal (two were already one character off, the MCP tools' slug among them). Invariant, for honest mistakes (a copy
edited on one side), not for a hostile caller: a pattern a host tool checks a name with is the server's own, so the tool neither refuses a name the server takes nor lets through one it will refuse.

Read by the method of CL-690: the file's TEXT (the line `NAME = re.compile(r"...")`, or the one `re.fullmatch(r"...", slug)` call; `scripts/team-probe.sh` holds Python in a heredoc);
no module that starts something is imported (`crewhub_mcp` is: it only builds its tool table). A pattern written WITHOUT anchors is compared with the server's WITHOUT its anchors, and named in
`UNANCHORED` with its reason (its reader `fullmatch`es, or it is a fragment of a larger pattern); every other copy is compared by its exact text, anchors included. In memory.

ALREADY pinned elsewhere, so not read here: `clients/lane_sweep.py` `NAME_RE` (`test_lane_watch_pinned_to_the_contract.py`),
`clients/crewhub_lane.py` `NAME` (equal to the CLI's `AGENT_NAME`, `test_lane_runner.py`; the CLI's `AGENT_NAME` is pinned below).
LEFT OUT on purpose: the web's copies (`apps/web/src/api/types.ts`, `.../projects/wizard.ts`: a decision for later); `domain/scheduled_tasks.py` `_LANE` (a scheduled task's lane name may be up
to 40 characters: looser than an agent's name, harmless, since no longer name exists); the NAME OF A KEY (`{0,63}`: `appkeys.py`, `entry.py` `NAME_PATTERN`, `team-probe.py` `AGENT`, `gen-agent-key.sh`,
`service_keys.py`), another entity that has the slug's length by design; the docs, which repeat the patterns as text."""

import re
from pathlib import Path
from typing import Any

import crewhub_mcp
import pytest

from crewhub_loops import ids

ROOT = Path(__file__).resolve().parents[3]
AGENT = ids.PRINCIPAL_ID_RE.pattern  # ^[a-z0-9][a-z0-9-]{1,31}$
SLUG = ids.PROJECT_SLUG_RE.pattern  # ^[a-z0-9][a-z0-9-]{0,63}$


def _unanchored(pattern: str) -> str:
    return pattern.removeprefix("^").removesuffix("$")


def _text(relative: str) -> str:
    return (ROOT / relative).read_text()


def _once(relative: str, shape: str) -> str:
    """The one pattern text a line of the file gives. Fails loudly when it is not there exactly once (this test must never go quiet). Text, not a syntax tree: `clients/crewhub.py`
    is 12,000 lines and parsing it would take longer than the 50 ms a test may take."""
    found = re.findall(shape, _text(relative), flags=re.MULTILINE)
    assert len(found) == 1, f"{relative}: expected one match of {shape!r}, found {len(found)}"
    return str(found[0])


def _assigned(relative: str, name: str) -> str:
    """The pattern text of a module-level `NAME = re.compile(r"...")` or `NAME = r"..."`."""
    return _once(relative, rf'^{name} = (?:re\.compile\()?r"([^"]+)"')


def _fullmatch_of(relative: str, subject: str) -> str:
    """The pattern of the ONE `re.fullmatch(r"...", <subject>)` call on the variable `subject`."""
    return _once(relative, rf're\.fullmatch\(r"([^"]+)", {subject}\)')


# (what, where, how it is read, the server's pattern)
COPIES: list[tuple[str, str, Any, str]] = [
    (
        "clients/crewhub.py LANE_NAME",
        "agent name",
        lambda: _assigned("clients/crewhub.py", "LANE_NAME"),
        AGENT,
    ),
    (
        "clients/crewhub.py AGENT_NAME",
        "agent name",
        lambda: _assigned("clients/crewhub.py", "AGENT_NAME"),
        AGENT,
    ),
    (
        "clients/crewhub_mcp.py PRINCIPAL",
        "agent name",
        lambda: _assigned("clients/crewhub_mcp.py", "PRINCIPAL"),
        AGENT,
    ),
    (
        "apps/desktop/sidecar/entry.py OWNER_RE",
        "agent name",
        lambda: _assigned("apps/desktop/sidecar/entry.py", "OWNER_RE"),
        AGENT,
    ),
    (
        "scripts/team-probe.sh NAME",
        "agent name",
        lambda: _assigned("scripts/team-probe.sh", "NAME"),
        AGENT,
    ),
    (
        "scripts/team-probe.sh (the agents of the report)",
        "agent name",
        lambda: _once("scripts/team-probe.sh", r're\.fullmatch\(r"([^"]+)",name\)'),
        AGENT,
    ),
    (
        "clients/hostpath.py PROJECT_SLUG_RE",
        "project slug",
        lambda: _assigned("clients/hostpath.py", "PROJECT_SLUG_RE"),
        SLUG,
    ),
    (
        "clients/crewhub_mcp.py SLUG",
        "project slug",
        lambda: _assigned("clients/crewhub_mcp.py", "SLUG"),
        SLUG,
    ),
    (
        "clients/crewhub.py --project check",
        "project slug",
        lambda: _fullmatch_of("clients/crewhub.py", "slug"),
        SLUG,
    ),
]
# Written without anchors: compared without the server's, each with its reason.
UNANCHORED = {
    "clients/crewhub.py AGENT_NAME": "its readers `fullmatch` it (nine calls)",
    "clients/crewhub_mcp.py PRINCIPAL": "a fragment: the tool table `fullmatch`es it (`crewhub_mcp._check_value`)",
    "clients/crewhub_mcp.py SLUG": "a fragment: the tool table `fullmatch`es it (`crewhub_mcp._check_value`)",
    "scripts/team-probe.sh (the agents of the report)": "an inline `re.fullmatch`",
    "clients/crewhub.py --project check": "an inline `re.fullmatch`",
}


def test_every_host_copy_of_an_agents_name_and_of_a_project_slug_equals_the_servers() -> None:
    wrong = []
    for what, entity, read, theirs in COPIES:
        host = read()
        if what in UNANCHORED:
            theirs = _unanchored(theirs)
        if host != theirs:
            wrong.append(f"{what} ({entity}): the file holds {host!r}, the server's is {theirs!r}")
    assert not wrong, "a host copy differs from the server's: " + "; ".join(wrong)
    assert set(UNANCHORED) <= {what for what, _e, _r, _t in COPIES}, (
        "UNANCHORED names a copy this test does not read"
    )
    assert len(COPIES) == 9, (
        "the list of copies changed: this test names 9"
    )  # CL-672: OWNER_ID_SHAPE went with the Mac docker road


def test_the_mcp_tools_take_a_slug_and_a_name_as_long_as_the_server_does() -> None:
    """The pattern is not the field's only limit: the tool's own `maxLength` must be the longest string the pattern admits (the bug was a pattern AND a maxLength both one short)."""
    slug_longest = 64  # ids.PROJECT_SLUG_RE: one first character and 63 more
    name_longest = 32  # ids.PRINCIPAL_ID_RE: one first character and 1 to 31 more
    assert re.compile(ids.PROJECT_SLUG_RE).fullmatch("a" * slug_longest) and not re.compile(
        ids.PROJECT_SLUG_RE
    ).fullmatch("a" * (slug_longest + 1))
    assert re.compile(ids.PRINCIPAL_ID_RE).fullmatch("a" * name_longest) and not re.compile(
        ids.PRINCIPAL_ID_RE
    ).fullmatch("a" * (name_longest + 1))
    seen = {"slug": 0, "name": 0}
    for tool in crewhub_mcp.TOOLS:
        for name, param in tool.params.items():
            kind = {
                crewhub_mcp.SLUG: ("slug", slug_longest),
                crewhub_mcp.PRINCIPAL: ("name", name_longest),
            }.get(param.pattern or "")
            if kind is None:
                continue
            seen[kind[0]] += 1
            assert param.schema["maxLength"] == kind[1], (
                f"{tool.name}.{name}: maxLength {param.schema['maxLength']}, the server's {kind[0]} is {kind[1]} characters"
            )
    assert seen["slug"] == 3 and seen["name"] >= 1, (
        f"this test no longer finds the tool parameters it names: {seen}"
    )


@pytest.mark.parametrize(
    "tool,argument,extra",
    [
        ("board", "slug", {}),
        ("list_tickets", "project", {}),
        ("create_ticket", "project", {"title": "t", "bodyMarkdown": "b"}),
    ],
)
def test_each_mcp_tool_that_takes_a_slug_accepts_64_characters_and_refuses_65(
    tool: str, argument: str, extra: dict[str, str]
) -> None:
    crewhub_mcp.build_request(crewhub_mcp.BY_NAME[tool], {argument: "a" * 64, **extra}, "me")
    with pytest.raises(crewhub_mcp.ToolError):
        crewhub_mcp.build_request(crewhub_mcp.BY_NAME[tool], {argument: "a" * 65, **extra}, "me")
