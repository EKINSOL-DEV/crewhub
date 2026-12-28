"""CL-853: the route of the first filling: shut by the list in the code, the owner's click only, and one time."""

from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.routers import project_access as router
from crewhub_loops.domain import filling_obstacles, filling_open, project_access
from first_filling import NamedCopy, seed
from full_schema import full_schema  # noqa: F401  (a fixture)
from owner_id import OWNER_ID
from test_permission_parity import WHO
from test_real_door_roles_off import _switch
from test_real_door_roles_roads import HERE, LEAD, ok, previewed
from test_real_door_roles_roads import owner as owner

BEFORE_THE_ROLES = (
    "the first filling is for an installation that was there before the project roles"
)
pytestmark = pytest.mark.usefixtures("full_schema")  # a 400 answer asks for the schema

URL, REASON = "/api/access/first-filling", "The roles start here"


@pytest.fixture
def copies(monkeypatch: pytest.MonkeyPatch) -> list[NamedCopy]:
    asked: list[NamedCopy] = []

    def copy(*_: Path) -> NamedCopy:
        asked.append(NamedCopy())
        return asked[-1]

    monkeypatch.setattr(router, "CopyBefore", copy)
    return asked


def _body(door: Any, owner: Any) -> dict[str, str]:
    shown = owner.post("/api/permissions/preview", json={}, headers={"origin": door.origin})
    assert shown.status_code == 200, shown.text
    return {"reason": REASON, "version": shown.json()["version"]}


def _nothing(door: Any, copies: list[NamedCopy]) -> None:
    for table in ("project_access_seed", "project_access_revisions", "project_roles"):
        assert not door.db.query(f"SELECT 1 FROM {table}")  # noqa: S608
    assert not any(copy.kept for copy in copies)


def test_the_list_in_the_code_shuts_it_for_the_owner_too(
    real_door: Any, copies: list[NamedCopy], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filling_open, "OPEN", (filling_open.Line("x", "This is not done."),))
    monkeypatch.setattr(filling_obstacles, "of_report", lambda _: ())  # nobody loses anything
    owner = real_door.session(OWNER_ID)
    said = owner.post(URL, json=_body(real_door, owner), headers={"origin": real_door.origin})
    error = said.json()["error"]
    assert (said.status_code, error["code"]) == (409, "conflict")
    assert error["detail"]["reason"] == "filling_not_ready"
    assert "This is not done." in error["message"]
    _nothing(real_door, copies)


def test_only_the_owner_on_the_page_fills_in_the_roles(
    real_door: Any, copies: list[NamedCopy], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filling_obstacles, "of_report", lambda _: ())
    door, origin = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID)
    body = _body(door, owner)
    said = {
        "nobody": door.anonymous().post(URL, json=body, headers=origin),
        "another admin": door.session("ann").post(URL, json=body, headers=origin),
        "a member": door.session("mia", "member").post(URL, json=body, headers=origin),
        "the admin key": door.key("x", scope="admin").post(URL, json=body),
        "a lead": door.key("mate").post(URL, json=body),
        "a builder": door.key("hand", "builder").post(URL, json=body),
        "a reader": door.key("eyes", "reader").post(URL, json=body),
        "a terminal login": door.login(owner).post(URL, json=body),
        "without the page": owner.post(URL, json=body),
    }
    codes = {who: (r.status_code, r.json()["error"]["code"]) for who, r in said.items()}
    assert codes.pop("nobody") == (401, "unauthenticated")
    assert codes.pop("another admin") == (403, "owner_only")
    assert codes.pop("without the page") == (403, "origin_required")
    assert {status for status, _ in codes.values()} == {403}, codes
    card = {"operation": "access.first-filling", "payload": {}}
    assert door.login(owner).post("/api/owner-requests", json=card).status_code == 400
    assert not copies
    _nothing(door, copies)


def test_the_owner_fills_them_in_once_and_the_second_click_makes_no_copy(
    real_door: Any, copies: list[NamedCopy], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filling_obstacles, "of_report", lambda _: ())
    door, origin = real_door, {"origin": real_door.origin}
    owner = door.session(OWNER_ID)
    old = _body(door, owner)
    door.key("new-lead")  # an account more: another comparison than the owner read
    said = owner.post(URL, json=old, headers=origin)
    assert (said.status_code, said.json()["error"]["code"]) == (409, "stale")
    _nothing(door, copies)
    body = _body(door, owner)
    for wrong in ({"reason": "  "}, {"reason": "x" * 201}, {"version": "v"}):
        assert owner.post(URL, json=body | wrong, headers=origin).status_code == 400
    _nothing(door, copies)
    done = owner.post(URL, json=body, headers=origin)
    assert done.status_code == 200, done.text
    ((operation,),) = door.db.query("SELECT operation_id FROM project_access_seed")
    assert done.json() == {"operationId": operation, "copyName": "before-roles.db"}
    revisions = door.db.query(
        "SELECT DISTINCT operation_id, plan_kind FROM project_access_revisions"
    )
    assert [tuple(r) for r in revisions] == [(operation, "seed")]
    assert project_access.position(door.db) == "off"  # filled in is not on
    rows = len(door.db.query("SELECT 1 FROM project_roles"))
    again = owner.post(URL, json=_body(door, owner), headers=origin)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "conflict")
    assert "already" in again.json()["error"]["message"]
    assert not copies[-1].kept and copies[-1].made is None
    assert len(door.db.query("SELECT 1 FROM project_roles")) == rows


def fill(door: Any, version: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The product's own first filling, then on. In this world agents work in projects that are not theirs and lose that, which stops a real filling: not here."""
    with monkeypatch.context() as here:
        here.setattr(filling_obstacles, "refuse", lambda _: None)
        seed(door.state, WHO["admin"], expected_version=version)
    _switch(door.db, "true")
    assert project_access.position(door.db) == "on"


WRITERS = ("catalog-lead", LEAD)  # a lead of another project, and the lead of this one


def _new_tickets(keys: list[Any]) -> list[int]:
    sent = {"project": HERE, "title": "T"}
    return [key.post("/api/tickets", json=sent).status_code for key in keys]


@pytest.fixture
def compared(real_door: Any, owner: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """What the comparison shows about a new ticket by these two, while both may make one; then the roles are on."""
    url, shown = "/api/permissions/preview", dict.fromkeys(WRITERS, "")
    keys = [real_door.key(who) for who in WRITERS]
    assert _new_tickets(keys) == [201, 201]
    page = previewed(real_door.db, owner, url, json={})
    version = page["version"]
    while not all(shown.values()):
        for item in page["items"]:
            if item["project"] == HERE and item["principalId"] in shown:
                new = {c["id"]: c["proposed"] for c in item["changes"]}
                shown[item["principalId"]] = new.get("ticket.create", "same")
        if not all(shown.values()):
            assert page["nextOffset"] is not None, shown
            ask = {"offset": page["nextOffset"], "version": version}
            page = ok(owner.post(url, json=ask))
    fill(real_door, version, monkeypatch)
    return keys, list(shown.values())


def test_the_roles_decide_what_the_comparison_shows(compared: Any) -> None:
    keys, shown = compared
    assert shown == ["deny", "same"]
    assert _new_tickets(keys) == [404, 201]  # 404 `not_a_member`: it may read the project


def test_a_restriction_and_a_conversion_write_no_role_before_the_filling(
    real_door: Any, owner: Any
) -> None:
    """With the roles on: `test_real_door_restricted`."""
    real_door.session("rosa", role="member")
    url = "/api/users/rosa"
    marking = ok(owner.post(f"{url}/restriction/preview"))
    assert (marking["state"], marking["projects"]) == ("unseeded", [])
    ok(owner.post(f"{url}/restriction", json={"hash": marking["hash"]}))
    back = ok(owner.post(f"{url}/conversion/preview", json={"roles": []}))
    assert back["state"] == "unseeded"
    assert back["projects"] and all(p["visible"] and not p["granting"] for p in back["projects"])
    ok(owner.post(f"{url}/conversion", json={"roles": [], "hash": back["hash"]}))
    _nothing(real_door, [])
