"""The write boundary's START CHECK refuses what it must refuse (CL-659, the coordinator: "a refactor of a safety net without a test of its refusals does not go live").

In memory, on a small app built here with planted routes: no server, no socket, no database. Four refusals, each with the sentence the check gives:
an unclassified write route, a covered route without `write_boundary`, a create that does not call `note_create`, and a stale exemption. Then the same
app with the four put right passes, so a refusal is not a pass for a wrong reason; and the real start path (`assert_write_boundary_routes`) RAISES on a
problem (a stale exemption only warns, by design)."""

import logging

import pytest
from fastapi import Depends, FastAPI

from crewhub_loops.auth import write_boundary
from crewhub_loops.auth.deps import current_principal, require_human

STALE = ("POST", "/api/planted/gone")


def build(*, right: bool) -> FastAPI:
    """Four planted write roads; `right=True` puts each of them right."""
    app = FastAPI()

    def unclassified() -> None:
        return None

    def covered() -> None:
        return None

    def create() -> None:
        return None

    # 1. a write road that nobody classified: it needs a principal, and is neither covered, exempt nor person-only (right: person-only)
    app.post(
        "/api/planted/open", dependencies=[Depends(require_human if right else current_principal)]
    )(unclassified)
    # 2. a covered road (`/api/comments/{comment_id}`) (right: it carries `write_boundary`)
    app.delete(
        "/api/comments/{comment_id}",
        dependencies=[Depends(write_boundary.write_boundary if right else current_principal)],
    )(covered)
    # 3. a create (`POST /api/tickets`) that carries `write_boundary` but does not call `note_create` (right: it says it does)
    app.post("/api/tickets", dependencies=[Depends(write_boundary.write_boundary)])(
        write_boundary.judged_in_route(create) if right else create
    )
    return app


@pytest.fixture(autouse=True)
def exemptions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The exemption list is the one seam the check reads (`exempt_by_route`, cached): planted here, the cache itself is never touched."""
    monkeypatch.setattr(write_boundary, "exempt_by_route", lambda: {STALE: "no_ticket"})


def test_the_start_check_refuses_each_planted_road_with_its_sentence_and_passes_when_they_are_put_right(
    caplog: pytest.LogCaptureFixture,
) -> None:
    problems, stale = write_boundary.route_problems(build(right=False))
    assert sorted(problems) == [
        "DELETE /api/comments/{comment_id}: covered but without write_boundary",
        "POST /api/planted/open: a write road nobody classified",
        "POST /api/tickets: a create that does not call note_create",
    ]
    assert stale == ["POST /api/planted/gone"]

    with pytest.raises(
        RuntimeError, match="^write boundary routes: "
    ) as refused:  # the real start path, not only the list
        write_boundary.assert_write_boundary_routes(build(right=False))
    for sentence in (
        "a write road nobody classified",
        "covered but without write_boundary",
        "a create that does not call note_create",
    ):
        assert sentence in str(refused.value)

    with caplog.at_level(
        logging.WARNING, logger=write_boundary.log.name
    ):  # a stale exemption only warns: it must never keep a production start from happening
        right = build(right=True)
        assert write_boundary.route_problems(right) == ([], ["POST /api/planted/gone"])
        write_boundary.assert_write_boundary_routes(right)
    assert "exempt route is not mounted: POST /api/planted/gone" in caplog.text

    right.post("/api/planted/gone", dependencies=[Depends(current_principal)])(
        lambda: None
    )  # the stale exemption put right: the route is mounted
    assert write_boundary.route_problems(right) == ([], [])
    write_boundary.assert_write_boundary_routes(right)
