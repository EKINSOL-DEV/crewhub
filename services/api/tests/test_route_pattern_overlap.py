"""CL-606: the start refuses two patterns of the host list, or of the pairing list, that can match the same method and
path; and it refuses what it cannot judge: a table regex or a template segment outside the plain shapes, a placeholder its
table does not know. In memory: the pure check, and one start of the real app (no server, no port).

THREAT MODEL: an honest builder adds a host or pairing route, or edits a placeholder's regex, so that two patterns
overlap and the list's order (first match admits) would silently decide. THE INVARIANT: such a list stops the start,
with one sentence."""

from pathlib import Path
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends

from crewhub_loops.api import declare, security
from crewhub_loops.api.main import create_app
from crewhub_loops.api.routers import cli_logins
from crewhub_loops.api.security import (
    HOST_ROUTE_PARAMS,
    PAIRING_ROUTE_PARAMS,
    assert_route_patterns_apart,
    host_routes,
    pairing_routes,
    route_pattern_problem,
)
from crewhub_loops.auth.deps import Principal, require_pairing
from crewhub_loops.settings import Settings
from test_automations import CONFIG

TODAY = list(pairing_routes())


def problem(
    routes: list[tuple[str, str]], params: dict[str, str] = PAIRING_ROUTE_PARAMS
) -> str | None:
    return route_pattern_problem("pairing", routes, params, "PAIRING_ROUTE_PARAMS")


def with_request_id(regex: str) -> str | None:
    """Today's pairing list, with the table's `request_id` regex replaced."""
    return problem(TODAY, {**PAIRING_ROUTE_PARAMS, "request_id": regex})


def test_todays_lists_pass_and_every_placeholder_is_known() -> None:
    assert len(host_routes()) == 11 and len(pairing_routes()) == 14
    assert_route_patterns_apart()  # raises on an overlap, a shape it cannot judge, an unknown placeholder


@pytest.mark.parametrize(
    ("a", "b"),
    [
        # a {slug} segment against a literal it can be: GET /api/projects/by-root exists today
        (("GET", "/api/projects/{slug}"), ("GET", "/api/projects/by-root")),
        # the same placeholder at the same place
        (
            ("POST", "/api/owner-requests/{request_id}/pane"),
            ("POST", "/api/owner-requests/{request_id}/pane"),
        ),
    ],
)
def test_an_overlapping_pair_is_refused_with_both_named(
    a: tuple[str, str], b: tuple[str, str]
) -> None:
    said = problem([a, b])
    assert said is not None
    assert f"{a[0]} {a[1]} and {b[0]} {b[1]} can match the same request" in said
    assert "give a placeholder a fixed prefix or a narrower regex in PAIRING_ROUTE_PARAMS" in said


def test_the_same_pattern_under_another_method_is_no_overlap() -> None:
    assert (
        problem([("GET", "/api/projects/{slug}/start"), ("POST", "/api/projects/{slug}/start")])
        is None
    )


def test_two_placeholders_whose_fixed_prefixes_differ_do_not_meet() -> None:
    routes = [
        ("POST", "/api/hosts/{host_id}/pane-work/{work_id}/x"),
        ("POST", "/api/hosts/{host_id}/pane-work/{lease_id}/x"),
    ]
    assert route_pattern_problem("host", routes, HOST_ROUTE_PARAMS, "HOST_ROUTE_PARAMS") is None


def test_a_placeholder_the_table_does_not_know_is_refused() -> None:
    said = problem([("GET", "/api/owner-requests/{ticket_key}")])
    assert said == (
        "pairing route GET /api/owner-requests/{ticket_key}: the placeholder {ticket_key} is not in"
        " PAIRING_ROUTE_PARAMS: add its regex there (CL-606)"
    )


# Round 1 of the review: each situation the check reasoned about wrongly is now refused at the start, as a shape it
# cannot judge (or a class that matches '/'), before any comparison.


def test_an_alternation_in_a_named_group_is_refused() -> None:  # P2 "unsound fixed prefixes"
    said = with_request_id("(?P<request_id>ab_x|cd_y)")
    assert said is not None and said.startswith(
        "PAIRING_ROUTE_PARAMS['request_id'] is '(?P<request_id>ab_x|cd_y)', not a shape the start can judge"
    )


def test_an_optional_group_is_refused() -> None:  # P2 "unsound fixed prefixes", its second half
    said = with_request_id("(?P<request_id>ab)?")
    assert said is not None and "not a shape the start can judge" in said


def test_an_ungrouped_alternation_is_refused() -> (
    None
):  # P2 "ungrouped alternation escapes the segment"
    said = with_request_id("ab_x|cd_y")
    assert said is not None and "not a shape the start can judge" in said


def test_a_class_outside_plain_characters_is_refused() -> None:  # P2 "slash detection": [!-~]+
    said = with_request_id("[!-~]+")
    assert said is not None and "not a shape the start can judge" in said


def test_a_plain_spelled_class_that_matches_a_slash_is_refused_by_the_fact() -> (
    None
):  # [--9] holds '/'
    said = with_request_id("[--9]+")
    assert said == (
        "PAIRING_ROUTE_PARAMS['request_id'] is '[--9]+': its class [--9] matches '/', and a"
        " placeholder is one path segment (CL-606)"
    )


@pytest.mark.parametrize("segment", ["[a-z]+", "a.", "x{slug}", ""])
def test_a_template_segment_that_is_not_plain_text_or_one_placeholder_is_refused(
    segment: str,
) -> None:  # P2 "template literals are regex languages"; a mixed segment; an empty one
    template = f"/api/projects/{segment}/start"
    said = problem([("GET", "/api/projects/{slug}/start"), ("GET", template)])
    assert said == (
        f"pairing route GET {template}: the segment {segment!r} is neither plain text of"
        " [A-Za-z0-9_-] nor one whole {placeholder} (a path starts with '/' and has no empty"
        " segment) (CL-606)"
    )


def test_an_overlapping_list_stops_the_real_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mounted pairing route GET /api/cli-logins/{slug}, declared in ACCESS: every earlier start check passes, and
    this one refuses it (it can match GET /api/cli-logins/me). The router and the joined tables are put back after."""
    extra = APIRouter(prefix="/api")

    @extra.get("/cli-logins/{slug}")
    def overlapping(
        slug: str, login: Annotated[Principal, Depends(require_pairing)]
    ) -> dict[str, str]:
        return {}

    cached = (declare.access_tables, security.pairing_routes, security._pairing_route_res)
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    access = {
        **cli_logins.ACCESS,
        "pairing": [*cli_logins.ACCESS["pairing"], ("GET", "/api/cli-logins/{slug}")],
    }
    try:
        with monkeypatch.context() as patch:
            patch.setattr(cli_logins, "ACCESS", access)
            patch.setattr(cli_logins.router, "routes", [*cli_logins.router.routes, *extra.routes])
            for function in cached:
                function.cache_clear()
            with pytest.raises(RuntimeError) as refused:
                create_app(settings)
    finally:
        for function in cached:
            function.cache_clear()
    assert str(refused.value) == (
        "pairing routes GET /api/cli-logins/me and GET /api/cli-logins/{slug} can match the same"
        " request, so the list's order would decide who is admitted: make the paths differ, or give"
        " a placeholder a fixed prefix or a narrower regex in PAIRING_ROUTE_PARAMS (CL-606)"
    )
    assert ("GET", "/api/cli-logins/{slug}") not in pairing_routes()  # the real tables are back
