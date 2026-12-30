"""CL-575 (outside review P2 on #1080): the two owner lane routes need an Origin from a signed-in session, as the owner's other web routes do (in memory, no process):
the permission mode is the owner's session with an Origin (`require_owner_session`); the account is also an operator key's, so only a SESSION needs the
Origin (`session_needs_origin`, the same refusal). Both are really on their routes."""

from typing import Any

import pytest
from starlette.requests import Request

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.agents import router
from crewhub_loops.auth import deps
from crewhub_loops.auth.deps import Principal
from owner_id import OWNER_ID

OWNER = OWNER_ID


def request(origin: str | None) -> Request:
    headers = [] if origin is None else [(b"origin", origin.encode())]
    request = Request({"type": "http", "method": "PUT", "headers": headers, "path": "/"})
    request.scope["app"] = type("App", (), {"state": type("S", (), {"chl": None})()})()
    return request


def person(via: str = "session") -> Principal:
    return Principal(id=OWNER, kind="user", display_name=OWNER, via=via, role="admin")  # type: ignore[arg-type]


def key() -> Principal:
    return Principal(id="lead", kind="agent", display_name="lead", via="key", role="lead")  # type: ignore[call-arg]


def code(call: Any) -> str:
    with pytest.raises(ApiError) as caught:
        call()
    return caught.value.code


def calls(path: str) -> set[Any]:
    route = next(r for r in router.routes if getattr(r, "path", "") == path and "PUT" in r.methods)  # type: ignore[attr-defined]
    found: set[Any] = set()

    def walk(dependant: Any) -> None:
        for sub in dependant.dependencies:
            found.add(sub.call)
            walk(sub)

    walk(route.dependant)  # type: ignore[attr-defined]
    return found


def test_a_session_without_an_origin_is_refused_on_every_lane_route() -> None:
    assert deps.require_owner_session in calls("/api/agents/{name}/lane/permission-mode")
    for lane_route in ("", "/account", "/model", "/program-dir"):  # CL-954: every one of them
        assert deps.session_needs_origin in calls("/api/agents/{name}/lane" + lane_route)
    assert code(lambda: deps.session_needs_origin(request(None), person())) == "origin_required"
    assert deps.session_needs_origin(request("https://crewhub.example"), person()).id == OWNER
    assert (
        deps.session_needs_origin(request(None), key()).id == "lead"
    )  # a key is judged by the domain, as before
