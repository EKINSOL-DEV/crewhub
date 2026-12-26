"""A class keeps the check it had when it was named: new rules that allow it change nothing for a
request that is open. Over the real routes; only what the lead says is written directly."""

import functools
import json
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import install_error_handlers
from crewhub_loops.api.intake_application import application_routes
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal, require_human
from crewhub_loops.domain import intake_rules
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins import intake_package
from starting_point import StartingPoint
from test_intake_service import ADMIN, BOTH, PROJECT, REQUESTER, SECOND, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_intake_host import bind, change_roles, switch_on

ROOT = f"/api/intake/{PROJECT}"
STRICT = {"billing": "needs_human", "copy": "allow"}
LOOSE = {"billing": "allow", "copy": "allow"}


@dataclass
class Desk:
    app: AppState
    web: FastAPI
    client: TestClient
    published: int = 0

    def call(self, who: Principal, method: str, path: str, body: object = None) -> Any:
        self.web.dependency_overrides[require_human] = lambda: who
        return self.client.request(method, ROOT + path, json=body)

    def ok(self, who: Principal, method: str, path: str, body: object = None) -> Any:
        answer = self.call(who, method, path, body)
        assert answer.status_code in (200, 201), (path, answer.text)
        return answer.json()

    def roles(self, who: Principal, *roles: str) -> None:
        with write_tx(self.app.db) as tx:
            change_roles(tx, who.id, *roles)

    def publish(self, rules: dict[str, str], who: Principal = ADMIN) -> None:
        self.ok(who, "POST", "/policies", {"revision": self.published, "rules": rules})
        self.published += 1

    def submit(self, who: Principal = REQUESTER) -> None:
        self.ok(who, "POST", "/requests", {"title": "Heading", "body": "Text"})

    def item(self, who: Principal = TRIAGER) -> Any:
        [item] = self.ok(who, "GET", "/inbox")["requests"]
        return item

    def lead(self, *classes: str, **binding: object) -> None:
        [row] = self.app.db.query("SELECT request_id FROM p_intake_requests")
        request = row["request_id"]
        with write_tx(self.app.db) as tx:
            at = store.history(tx, PROJECT, request)[-1].revision
            bound = {"request_revision": at, "policy_revision": self.published} | binding
            body = {"classes": list(classes), "evidence": {}, "prompt_revision": 0} | bound
            store.append(tx, PROJECT, request, at, "assess", "leader", body)

    def name(self, road: str, *classes: str, who: Principal = TRIAGER) -> Any:
        body = {"scope": self.item()["scope"], "classes": classes, "reason": "Read"}
        return self.call(who, "POST", road, body)

    def take_back(self, *proposed: str) -> None:
        assert self.name("/corrections", *proposed, who=ADMIN).status_code == 200
        scope = self.item()["scope"]
        assert self.call(BOTH, "POST", "/retractions", scope).status_code == 409  # not theirs
        self.ok(ADMIN, "POST", "/retractions", scope)
        assert not self.confirm()  # the version the second person read is gone
        item = self.item()
        assert (item["classes"], item["proposal"]) == (["billing"], None)

    def accept(self, who: Principal = TRIAGER) -> bool:
        body = {"scope": self.item()["scope"], "destination": "backlog"}
        answer = self.call(who, "POST", "/acceptances", body)
        assert answer.status_code in (200, 403, 409), answer.text
        return answer.status_code == 200

    def confirm(self, who: Principal = SECOND) -> bool:
        answer = self.call(who, "POST", "/confirmations", self.item()["scope"])
        assert answer.status_code in (200, 403, 404, 409), answer.text
        return answer.status_code == 200


@functools.cache
def _web() -> FastAPI:
    """The routes are the same for every test, so a worker builds them once. They find the host per
    request, as the routes of the server do."""
    web = FastAPI()
    install_error_handlers(web)
    web.include_router(application_routes(lambda _: web.state.host))
    return web


def web_of(app: AppState, host: IntakeHost) -> FastAPI:
    """The web of this test, with nothing left of the test before it. `Current` in the server
    refuses a host of another state. Not for a test of what the routes themselves count."""
    web = _web()
    web.dependency_overrides.clear()
    web.state.chl, web.state.host = app, host
    return web


# One for all files of a worker: `reach` refuses the `app` of a file that has other rows.
DESK = StartingPoint[None]()


@pytest.fixture
def desk(app: AppState) -> Desk:
    host, request = bind(app, intake_package.validate, ours=intake_package.MANIFEST)
    web = web_of(app, host)
    desk = Desk(app, web, TestClient(web, raise_server_exceptions=False))

    def prepare() -> None:
        switch_on(app, request)
        desk.publish(STRICT)

    DESK.reach(app.db, prepare)
    desk.published = 1
    return desk


def _answers(desk: Desk) -> None:
    [row] = desk.app.db.query("SELECT request_id FROM p_intake_requests")
    reply = {"revision": desk.item()["scope"]["revision"], "body": "Only a label"}
    desk.ok(REQUESTER, "POST", f"/requests/{row['request_id']}/reply", reply)


@pytest.mark.parametrize("before", ["named by the lead", "a proposal waits", "the second said no"])
@pytest.mark.parametrize("again", ["billing", "copy"])
def test_looser_rules_leave_an_open_request_its_second_person(
    desk: Desk, before: str, again: str
) -> None:
    desk.submit()
    desk.lead("billing")
    if before != "named by the lead":
        assert desk.name("/corrections", "copy").status_code == 200
    if before == "the second said no":
        no = {"scope": desk.item()["scope"], "reason": "It is about money"}
        desk.ok(SECOND, "POST", "/refusals", no)
    assert not desk.accept()
    desk.publish(LOOSE)
    assert not desk.accept()
    assert desk.name("/clarifications", again).status_code == 200
    assert not desk.accept()


def test_one_person_who_publishes_and_triages_accepts_nothing_alone(desk: Desk) -> None:
    desk.roles(ADMIN, "triager")
    desk.submit()
    desk.lead("billing")
    desk.publish(LOOSE)
    assert desk.name("/clarifications", "billing", who=ADMIN).status_code == 200
    assert not desk.accept(ADMIN)


@pytest.mark.parametrize("roles", [("triager",), ("triager", "sensitive_reviewer")])
def test_nobody_loosens_the_rules_for_their_own_request(desk: Desk, roles: tuple[str, ...]) -> None:
    """Also when the lead names the class again after the publishing."""
    desk.roles(ADMIN, "intake", *roles)
    desk.submit(ADMIN)
    desk.lead("billing")
    assert not desk.accept(ADMIN)
    desk.publish(LOOSE)
    desk.lead("billing")
    assert not desk.accept(ADMIN)


DETOURS: dict[str, Any] = {
    "the lead looks again": lambda d: d.lead("copy"),
    "a person names again": lambda d: d.name("/clarifications", "copy", who=ADMIN),
    "a proposal": lambda d: (d.lead("billing"), d.name("/corrections", "copy", who=ADMIN)),
    "the requester answers": lambda d: (_answers(d), d.lead("copy")),
    "proposed and taken back": lambda d: (d.lead("billing"), d.take_back("copy", "ledger")),
    "published twice": lambda d: (d.publish(STRICT), d.publish(LOOSE), d.lead("copy")),
}


@pytest.mark.parametrize("detour", DETOURS)
def test_no_detour_makes_an_open_request_looser(desk: Desk, detour: str) -> None:
    desk.roles(ADMIN, "triager")
    desk.submit()
    desk.lead("billing")
    desk.publish(LOOSE)
    DETOURS[detour](desk)
    assert not desk.accept(ADMIN)
    if desk.item()["pending"] is None:
        assert desk.name("/corrections", "copy", who=ADMIN).status_code == 200
    assert not desk.accept(ADMIN) and not desk.confirm(ADMIN)
    assert desk.confirm() and desk.accept(ADMIN)  # two people did it


def test_a_class_that_stood_only_in_a_proposal_taken_back_stays_held(desk: Desk) -> None:
    """One triager proposes `ledger` and takes it back; no one of them drops it alone later."""
    desk.roles(ADMIN, "triager")
    desk.submit()
    desk.lead("billing")
    desk.take_back("copy", "ledger")
    _answers(desk)
    assert desk.name("/clarifications", "copy").status_code == 200
    review = desk.ok(SECOND, "GET", f"/corrections/{desk.item()['request']['requestId']}")
    assert (review["before"], review["after"]) == (["billing", "ledger"], ["copy"])
    assert not desk.accept() and not desk.confirm(ADMIN)
    assert desk.confirm() and desk.accept()


def test_only_a_new_request_starts_with_the_looser_rules(desk: Desk) -> None:
    desk.publish(LOOSE)
    desk.submit()
    desk.lead("billing")
    assert desk.accept()


@pytest.mark.parametrize("damage", ["no number", "no such version", "cannot be read"])
def test_a_version_that_is_not_known_never_allows(desk: Desk, damage: str) -> None:
    desk.submit()
    wrong: dict[str, dict[str, object]] = {
        "no number": {"policy_revision": None},
        "no such version": {"policy_revision": 99},
    }
    desk.lead("copy", **wrong.get(damage, {}))
    if damage == "cannot be read":
        with write_tx(desk.app.db) as tx:
            saved = {"rules": ["copy"], "owner_id": "ada"}
            store.append(tx, PROJECT, "@policy", 1, "publish_policy", "ada", saved)
        desk.published += 1
    desk.publish(LOOSE)
    desk.lead("copy")
    assert not desk.accept() and desk.accept(BOTH)


def test_a_version_is_found_by_its_number_when_an_earlier_one_is_gone(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The storage refuses such a hole, so only damage from outside makes one."""
    rules = tuple(
        store.StoredEvent(n, "publish_policy", "ada", {"rules": kept}, "")
        for n, kept in ((2, STRICT), (3, LOOSE))
    )
    monkeypatch.setattr(store, "history", lambda *_: rules)
    named = store.StoredEvent(
        1, "assess", "leader", {"classes": ["billing"], "policy_revision": 2}, ""
    )
    found = intake_rules.for_request(app.db, PROJECT, (named,))
    assert found.rule("billing") == "needs_human"


def test_who_sent_or_named_it_is_never_the_second_person(desk: Desk) -> None:
    desk.roles(ADMIN, "intake", "sensitive_reviewer")
    desk.submit(ADMIN)
    assert desk.name("/clarifications", "billing", who=BOTH).status_code == 200
    assert not desk.accept(BOTH)
    desk.lead("billing")  # named again by the lead: they still named it once
    assert not desk.accept(BOTH)
    assert desk.name("/corrections", "copy").status_code == 200
    assert not desk.confirm(BOTH)
    assert not desk.confirm(ADMIN)
    assert desk.confirm()


def test_a_class_only_the_lead_named_needs_one_person_with_both_roles(desk: Desk) -> None:
    desk.submit()
    desk.lead("billing")
    assert not desk.accept() and desk.accept(BOTH)


def test_a_class_that_was_refused_stays_so_until_two_people_change_it(desk: Desk) -> None:
    """The other way out: declined, and sent in again under the rules of today."""
    desk.publish({"billing": "refuse", "copy": "allow"})
    desk.submit()
    desk.lead("billing")
    desk.publish(LOOSE)
    assert desk.name("/clarifications", "billing").status_code == 200
    assert not desk.accept() and not desk.accept(BOTH)
    assert desk.name("/corrections", "copy").status_code == 200
    assert not desk.accept()
    assert desk.confirm() and desk.accept()


def test_a_refused_request_that_is_sent_again_starts_with_the_rules_of_today(desk: Desk) -> None:
    desk.publish({"billing": "refuse", "copy": "allow"})
    desk.submit()
    desk.lead("billing")
    desk.publish(LOOSE)
    no = {"scope": desk.item()["scope"], "reason": "Send it in again"}
    desk.ok(TRIAGER, "POST", "/declines", no)
    desk.submit()
    [*_, new] = desk.app.db.query("SELECT request_id FROM p_intake_requests ORDER BY number")
    assert desk.item()["request"]["requestId"] == new["request_id"]
    assert desk.name("/clarifications", "billing").status_code == 200 and desk.accept()


def test_who_loosened_the_rules_may_be_the_second_person(desk: Desk) -> None:
    desk.roles(ADMIN, "sensitive_reviewer")
    desk.submit()
    desk.lead("billing")
    desk.publish(LOOSE)
    assert desk.name("/clarifications", "copy").status_code == 200
    assert not desk.accept()
    assert desk.confirm(ADMIN) and desk.accept()


def test_to_name_a_second_person_helps_a_request_that_waited_for_one(desk: Desk) -> None:
    desk.roles(BOTH)
    desk.roles(SECOND)
    desk.submit()
    desk.lead("billing")
    desk.publish(LOOSE)
    assert desk.name("/clarifications", "billing").status_code == 200
    assert not desk.accept()
    desk.roles(SECOND, "triager", "sensitive_reviewer")
    assert desk.accept(SECOND)


def _told(desk: Desk) -> list[tuple[str, dict[str, Any]]]:
    rows = desk.app.db.query(
        "SELECT payload FROM events WHERE type='intake.notice'"
        " AND json_extract(payload,'$.what')='rules_looser' ORDER BY seq"
    )
    found = [json.loads(r["payload"]) for r in rows]
    return [(p["recipientId"], {k: p[k] for k in ("classes", "held")}) for p in found]


def test_who_decides_on_sensitive_classes_hears_which_rules_became_looser(desk: Desk) -> None:
    desk.submit()
    desk.lead("billing")
    desk.submit()  # without classes: nothing of it is held
    before = len(_told(desk))
    desk.publish(STRICT | {"extra": "refuse"})
    assert len(_told(desk)) == before  # stricter
    desk.publish(LOOSE | {"extra": "refuse"})
    news = {"classes": ["billing"], "held": 1}
    assert _told(desk)[before:] == [(BOTH.id, news), (SECOND.id, news)]  # the owner did it


def test_before_publishing_the_page_knows_what_stays_held_and_that_nobody_decides(
    desk: Desk,
) -> None:
    def project() -> Any:
        answer = desk.client.get("/api/intake").json()["projects"]
        return next(p for p in answer if p["projectId"] == PROJECT)

    desk.submit()
    desk.lead("billing")
    desk.web.dependency_overrides[require_human] = lambda: ADMIN
    assert (project()["held"], project()["secondPersonMissing"]) == (1, False)
    desk.roles(BOTH)
    desk.roles(SECOND)
    assert project()["secondPersonMissing"]
    desk.publish(LOOSE)
    assert project()["held"] == 1
    desk.web.dependency_overrides[require_human] = lambda: TRIAGER
    assert (project()["held"], project()["secondPersonMissing"]) == (0, True)
    desk.web.dependency_overrides[require_human] = lambda: REQUESTER
    assert (project()["held"], project()["secondPersonMissing"]) == (0, False)


def test_a_triager_reads_what_stays_held_and_whether_anybody_is_left(desk: Desk) -> None:
    desk.submit()
    seen = desk.item(BOTH)
    assert (seen["nobody"], seen["nobodyAfter"]) == (False, True)  # nobody else has both roles
    assert not desk.item()["nobodyAfter"]
    assert desk.name("/clarifications", "billing", who=BOTH).status_code == 200
    seen = desk.item(BOTH)
    assert (seen["nobody"], seen["needsOther"], seen["kept"]) == (True, True, {})
    desk.publish(LOOSE)
    assert desk.item()["kept"] == {"billing": "needs_human"}
    desk.roles(SECOND, "triager", "sensitive_reviewer")
    assert desk.name("/clarifications", "billing").status_code == 200
    assert not desk.item()["nobody"] and desk.accept(SECOND)


@pytest.mark.parametrize("who", [REQUESTER, ADMIN])
def test_the_triagers_read_who_accepted_and_that_it_was_their_own(
    desk: Desk, who: Principal
) -> None:
    if who is ADMIN:
        desk.roles(ADMIN, "intake", "triager")
    desk.submit(who)
    desk.lead("copy")
    assert desk.item()["accepted"] is None and desk.accept(ADMIN if who is ADMIN else TRIAGER)
    [closed] = desk.ok(TRIAGER, "GET", "/inbox?closed=true")["requests"]
    name, own = ("ada", True) if who is ADMIN else ("Jo", False)
    assert (closed["accepted"]["author"], closed["accepted"]["own"]) == (name, own)
    assert closed["accepted"]["at"]
    assert "accepted" not in desk.ok(who, "GET", "/requests")["requests"][0]
