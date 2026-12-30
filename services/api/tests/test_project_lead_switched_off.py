"""CL-949: a project never gets a lead that is switched off, on any road of the real app: the
page of the owner, the command line with the admin key and the command line with a login."""

from typing import Any

import pytest

from roles_stand import roles_off

SAYS = "The lead must be an enabled lead agent"


@pytest.fixture
def owner(real_door: Any) -> Any:
    client = real_door.session(real_door.state.settings.owner_user_id, "admin")
    client.headers["origin"] = real_door.origin
    for name in ("first", "second"):
        made = {"name": name, "displayName": name, "herdrSession": "door"}
        assert client.post("/api/agents", json=made).status_code == 201
    return client


def _switch(owner: Any, name: str, *, on: bool) -> None:
    for revision in range(1, 20):  # the one that fits is the one of now
        body = {"revision": revision, "disabled": not on}
        done = owner.patch(f"/api/agents/{name}", json=body)
        if done.status_code != 409:
            break
    assert done.status_code == 200, done.text


def _make(caller: Any, lead: str) -> Any:
    body = {"slug": "gamma", "key": "GAM", "name": "Gamma", "leadId": lead}
    return caller.post("/api/projects", json=body)


def _project(caller: Any) -> dict[str, Any]:
    project: dict[str, Any] = caller.get("/api/projects/gamma").json()["project"]
    return project


def _patch(caller: Any) -> Any:
    body = {"revision": _project(caller)["revision"], "leadId": "second"}
    return caller.patch("/api/projects/gamma", json=body)


def _ask(login: Any) -> Any:
    """`crewhub project assign-lead` with a login."""
    found = login.get("/api/owner-requests/context/project", params={"slug": "gamma"}).json()
    payload = {"slug": "gamma", "revision": found["revision"], "leadId": "second"}
    body = {"operation": "project.lead", "payload": payload}
    return login.post("/api/owner-requests", json=body)


ROADS = {
    "the page": lambda door, owner: _patch(owner),
    "the command line, admin key": lambda door, owner: _patch(door.key("x", "lead", scope="admin")),
    "the command line, a login": lambda door, owner: _ask(door.login(owner)),
}


@pytest.mark.parametrize("road", ROADS)
def test_a_project_does_not_get_a_lead_that_is_off(real_door: Any, owner: Any, road: str) -> None:
    assert _make(owner, "first").status_code == 201
    _switch(owner, "second", on=False)
    refused = ROADS[road](real_door, owner)
    assert (refused.status_code, refused.json()["error"]["message"]) == (400, SAYS)
    assert _project(owner)["lead"]["id"] == "first"
    _switch(owner, "second", on=True)  # and the road itself is open
    if road == "the command line, admin key":  # with the project roles on: the owner's click
        click = ROADS[road](real_door, owner)
        assert click.status_code == 403
        assert click.json()["error"]["detail"] == {"reason": "owner_click"}
        assert _project(owner)["lead"]["id"] == "first"
        roles_off(real_door.db)
    assert ROADS[road](real_door, owner).status_code in (200, 201)


def test_a_lead_that_goes_off_after_the_owner_approved_is_not_given(
    real_door: Any, owner: Any
) -> None:
    assert _make(owner, "first").status_code == 201
    login = real_door.login(owner)
    request = _ask(login).json()["request"]["id"]
    assert owner.post(f"/api/owner-requests/{request}/approve").status_code == 200
    _switch(owner, "second", on=False)
    assert login.post(f"/api/owner-requests/{request}/execute").status_code in (400, 409)
    assert _project(owner)["lead"]["id"] == "first"


def test_a_new_project_does_not_get_a_lead_that_is_off(owner: Any) -> None:
    _switch(owner, "second", on=False)
    refused = _make(owner, "second")
    assert (refused.status_code, refused.json()["error"]["message"]) == (400, SAYS)
