"""CL-853: the calls behind the page of role contents refuse a choice made on an older page."""

from typing import Any

import pytest

from crewhub_loops.auth.service import SESSION_COOKIE
from test_permission_parity import PROJECT, WHO, World, alive_session, first_version
from test_permission_parity import world as world

URL = f"/api/projects/{PROJECT}/access/contents"
PLAN = "move:backlog>planned:open"


@pytest.mark.parametrize(
    "mine",
    [
        {"roles": {"contributor": ["ticket.move_plan"]}},
        {"rules": {"move:done>review:open": "none"}},
        {"roles": {"reviewer": None}},  # back to the standard
        {"rules": {}},
    ],
)
def test_the_server_itself_refuses_a_choice_made_on_an_older_page(world: World, mine: Any) -> None:  # noqa: F811
    def call(path: str, **body: Any) -> Any:
        cookie = {"cookie": f"{SESSION_COOKIE}=parity"}
        return world.admin("POST", URL + path, json=body, headers=cookie)

    with first_version(world):
        alive_session(world, WHO["admin"])
        old = world.admin("GET", URL).json()["contentsRevision"]
        theirs = {"roles": {"reviewer": ["ticket.close"]}, "rules": {PLAN: "none"}}
        shown = call("/preview", **theirs, contentsRevision=old).json()["hash"]
        said = {"reason": "A test", "acceptNobody": True}
        assert call("", **theirs, contentsRevision=old, hash=shown, **said).status_code == 200
        now = world.admin("GET", URL).json()
        known = call("/preview", **mine, contentsRevision=now["contentsRevision"]).json()["hash"]
        for path, more in (("/preview", {}), ("", {"hash": known, **said})):
            answer = call(path, **mine, **more, contentsRevision=old)
            assert answer.status_code == 409, answer.text
            error = answer.json()["error"]
            assert (error["code"], error["detail"]["reason"]) == ("stale", "contents_changed")
        assert call("", **mine, hash=known, **said).status_code == 400  # without the number
        assert world.admin("GET", URL).json() == now
        # back to the standard, for the next row: this world keeps what was saved
        at = now["contentsRevision"]
        back = {"roles": {"reviewer": None}, "rules": {}, "contentsRevision": at}
        assert call("", **back, hash=call("/preview", **back).json()["hash"], **said).is_success
