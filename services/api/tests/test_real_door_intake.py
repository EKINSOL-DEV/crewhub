"""CL-856: Intake in the real app, with a real login. Each route of it tells a restricted person the same in every case
where they get nothing: no answer gives away that a project, a request or a switch exists."""

from dataclasses import replace
from typing import Any

import pytest

from crewhub_loops.api import security, shows_outside
from crewhub_loops.api.routers import intake
from crewhub_loops.domain import plugin_receipts
from crewhub_loops.domain.intake_advice import DEFAULT_PROMPT
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.plugin_permissions import AccessRequest
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.intake_package import current_host
from owner_id import OWNER_ID
from test_intake_service import ADMIN, OTHER
from test_outside_text import comment
from test_plugin_permissions import _switch

PROJECT = "pr_1"
OWNER = replace(ADMIN, id=OWNER_ID)
LIST = ("GET", "/api/intake")  # answers a list, empty when there is nothing
OWN = "/api/intake/{project_id}/requests"  # with the reply: what a restricted person reaches


def _roads(routes: Any) -> set[tuple[str, str]]:
    return {
        (method, route.path)
        for route in routes
        if route.path.startswith("/api/intake")
        for method in route.methods - {"HEAD"}
    }


ROADS = sorted(_roads(intake.router.routes) - {LIST})


def _roles(real_door: Any, revision: int, *holders: str, **others: str) -> None:
    kind = "seed" if revision == 1 else "save"
    with write_tx(real_door.db) as tx:
        tx.execute(
            "INSERT INTO project_access_revisions"
            " (project_id,revision,operation_id,plan_kind,saved_by,saved_at) VALUES (?,?,?,?,?,'t')",
            (PROJECT, revision, "seed" if revision == 1 else f"op-{revision}", kind, OWNER_ID),
        )
        tx.execute("UPDATE project_roles SET to_rev=? WHERE to_rev IS NULL", (revision,))
        for who, role in (dict.fromkeys(holders, "intake") | others).items():
            tx.execute(
                "INSERT INTO project_roles VALUES (?,?,?,'admin',?,NULL)",
                (PROJECT, who, role, revision),
            )


def _project(real_door: Any) -> None:
    with write_tx(real_door.db) as tx:
        tx.execute("INSERT INTO project_access_seed VALUES (1,'seed',?,'t')", (OWNER_ID,))
        tx.execute(
            "INSERT OR REPLACE INTO global_features VALUES ('roles_enforced','true',1,'t',?)",
            (OWNER_ID,),
        )
        tx.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at)"
            " SELECT 'pr_1','alpha','AL','Alpha',min(principal_id),'t','t' FROM agents"
        )


@pytest.fixture
def person(real_door: Any) -> Any:
    """`rina`, restricted, signed in; she and `rosa` are requesters of a project without Intake."""
    client = real_door.session("rina", role="member")
    client.headers["origin"] = real_door.origin
    with write_tx(real_door.db) as tx:
        tx.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('rosa','user','R','t')"
        )
        tx.execute("INSERT INTO users (principal_id,role,updated_at) VALUES ('rosa','member','t')")
        for i, who in enumerate(("rina", "rosa"), 1):
            tx.execute(
                "INSERT INTO restriction_events VALUES (?,?,'set','mark',?,'t')", (i, who, OWNER_ID)
            )
    _project(real_door)
    _roles(real_door, 1, "rina", "rosa")
    return client


def _on(real_door: Any) -> None:
    review = real_door.services["plugins"].get("intake").current_review()
    assert review is not None
    request = AccessRequest.declared(PROJECT, review)
    for n, decision in enumerate(("approve", "opt_in")):
        plugin_receipts.record(
            real_door.state, OWNER, request, decision=decision, expected_revision=n
        )
    _switch(real_door.state, "plugins", True, 0, OWNER, plugin="intake")


def test_the_app_serves_the_routes_judged_here(real_door: Any) -> None:
    assert _roads(security._walk(real_door.app.routes)) == {LIST, *ROADS}  # noqa: SLF001


@pytest.mark.parametrize("road", ROADS, ids="".join)
def test_a_route_gives_a_restricted_person_one_answer_to_every_refusal(
    real_door: Any, person: Any, road: tuple[str, str]
) -> None:
    method, path = road
    body = {"title": "T", "body": "B"} if path == OWN else {"revision": 1, "body": "B"}
    if path.endswith("/withdraw"):
        body = None

    def answer(project: str = PROJECT, request: str = "r-none") -> tuple[int, str]:
        url = path.replace("{project_id}", project).replace("{request_id}", request)
        r = person.request(method, url, json=None if method == "GET" else body)
        return r.status_code, r.text

    never = answer()
    assert never[0] == 404
    if path.startswith(OWN):  # and the same on each of them
        assert never[1] == person.get("/api/intake/pr_none/requests").text
    seen = {"unknown": answer("pr_none")}
    _on(real_door)
    if path.endswith(("/reply", "/withdraw")):
        with write_tx(real_door.db, real_door.state.bus) as tx:
            other = replace(OTHER, id="rosa")
            Intake(tx, other, PROJECT, current_host(real_door.state)).submit("r1", "T", "B")
        seen |= {"none": answer(), "somebody else's": answer(request="r1")}
    _roles(real_door, 2, "rosa")
    seen["no role"] = answer()
    _roles(real_door, 3, "rina")
    _switch(real_door.state, "plugins", False, 1, OWNER, plugin="intake")
    seen["off"] = answer()
    with write_tx(real_door.db) as tx:
        tx.execute("UPDATE projects SET archived_at='t' WHERE id=?", (PROJECT,))
    seen["archived"] = answer()
    assert seen == dict.fromkeys(seen, never)


def test_with_intake_on_the_person_sends_a_request_and_sees_it(real_door: Any, person: Any) -> None:
    assert person.get("/api/intake").json()["projects"] == []
    _on(real_door)
    root = f"/api/intake/{PROJECT}/requests"
    sent = person.post(root, json={"title": "T", "body": "B"})
    assert sent.status_code in (200, 201), sent.text
    assert len(person.get(root).json()["requests"]) == 1


def _ok(client: Any, method: str, path: str, **sent: Any) -> Any:
    answer = client.request(method, path, **sent)
    assert answer.status_code in (200, 201), (method, path, answer.text)
    return answer.json()


def _signed_in(real_door: Any, who: str, role: str) -> Any:
    client = real_door.session(who, role=role)
    client.headers["origin"] = real_door.origin
    return client


ROOT = f"/api/intake/{PROJECT}"
SWITCH = "/api/projects/alpha/plugins/intake"


def _send(person: Any) -> None:
    week = ("week.txt", b"mon 3", "text/plain")
    file = _ok(person, "POST", f"{ROOT}/files", files={"file": week})
    request = {"title": "Totals", "body": "Show them", "attachmentIds": [file["id"]]}
    _ok(person, "POST", f"{ROOT}/requests", json=request)


def test_the_real_approval_opens_intake_for_a_person_from_outside(real_door: Any) -> None:
    """The project role is written directly: no route gives one yet."""
    owner = _signed_in(real_door, OWNER_ID, "admin")
    rina = _signed_in(real_door, "rina", "member")
    restriction = "/api/users/rina/restriction"
    preview = _ok(owner, "POST", f"{restriction}/preview")
    _ok(owner, "POST", restriction, json={"hash": preview["hash"]})
    _project(real_door)
    _roles(real_door, 1, "rina")
    switch_on = {"enabled": True, "revision": 0}
    assert owner.put(SWITCH, json=switch_on).status_code >= 400  # not approved yet
    for decision in ("approve", "opt_in"):
        [review] = _ok(owner, "GET", "/api/projects/alpha/plugins/access")["reviews"]
        assert review["actions"][0] == decision
        chosen = {"decision": decision, **{k: review[k] for k in ("revision", "comparison")}}
        _ok(owner, "PUT", f"{SWITCH}/access/{review['channel']}", json=chosen)
    _ok(owner, "PUT", SWITCH, json=switch_on)
    _send(rina)
    [mine] = _ok(rina, "GET", f"{ROOT}/requests")["requests"]
    assert (mine["view"]["title"], len(mine["files"])) == ("Totals", 1)


@pytest.fixture
def tess(real_door: Any, person: Any) -> Any:
    """A triager, signed in; Intake is on in the project."""
    client = _signed_in(real_door, "tess", "member")
    _roles(real_door, 3, "rina", tess="triager")  # the new account made revision 2
    _on(real_door)
    return client


def test_a_request_is_asked_about_answered_and_accepted_and_outlives_the_switch(
    real_door: Any, person: Any, tess: Any
) -> None:
    _send(person)

    def seen() -> Any:
        [item] = _ok(tess, "GET", f"{ROOT}/inbox")["requests"]
        return item

    _ok(tess, "POST", f"{ROOT}/questions", json={"scope": seen()["scope"], "body": "Which week?"})
    [mine] = _ok(person, "GET", f"{ROOT}/requests")["requests"]
    assert [m["body"] for m in mine["messages"]] == ["Which week?"]
    reply = {"revision": mine["view"]["revision"], "body": "This one"}
    _ok(person, "POST", f"{ROOT}/requests/{mine['requestId']}/reply", json=reply)
    item = seen()
    assert [m["body"] for m in item["request"]["messages"]] == ["Which week?", "This one"]
    judged = {"scope": item["scope"], "classes": ["copy"], "reason": "Small"}
    revision = _ok(tess, "POST", f"{ROOT}/clarifications", json=judged)
    accept = {"scope": item["scope"] | {"revision": revision}, "destination": "backlog"}
    key = _ok(tess, "POST", f"{ROOT}/acceptances", json=accept)
    assert key == mine["view"]["key"]
    [mine] = _ok(person, "GET", f"{ROOT}/requests")["requests"]
    assert mine["view"]["outcome"]["status"] == "accepted"
    told = _ok(person, "GET", "/api/intake")["notices"]
    assert [(n["key"], n["what"]) for n in told] == [
        (key, "accepted")
    ]  # they answered the question

    _switch(real_door.state, "plugins", False, 1, OWNER, plugin="intake")
    ticket = _ok(tess, "GET", f"/api/tickets/{key}")["ticket"]
    assert (ticket["title"], ticket["fromOutside"]) == ("Totals", True)
    # with Intake off the triager still reads the file, and the person nothing
    [file] = mine["files"]
    assert tess.get(file["url"]).content == b"mon 3"
    assert person.get(file["url"]).status_code == 404


def test_to_propose_and_take_back_makes_nothing_looser(
    real_door: Any, person: Any, tess: Any
) -> None:
    """Over the real routes, also for a kind that stood in the proposal alone."""
    sam = _signed_in(real_door, "sam", "member")
    _roles(real_door, 5, "rina", tess="triager", sam="sensitive_reviewer")
    _send(person)

    def seen() -> Any:
        [item] = _ok(tess, "GET", f"{ROOT}/inbox")["requests"]
        return item

    def judge(road: str, *classes: str) -> None:
        body = {"scope": seen()["scope"], "classes": classes, "reason": "Read"}
        _ok(tess, "POST", f"{ROOT}/{road}", json=body)

    judge("clarifications", "billing", "copy")
    judge("corrections", "copy", "ledger")
    proposed = seen()["scope"]
    assert sam.post(f"{ROOT}/retractions", json=proposed).status_code == 403
    _ok(tess, "POST", f"{ROOT}/retractions", json=proposed)
    assert sam.post(f"{ROOT}/confirmations", json=proposed).status_code == 404
    item = seen()
    assert (item["proposal"], item["classes"]) == (None, ["billing", "copy"])
    accept = {"scope": item["scope"], "destination": "backlog"}
    assert tess.post(f"{ROOT}/acceptances", json=accept).status_code == 403
    # Naming the kinds afresh does not drop one alone either: both wait for the second person
    [mine] = _ok(person, "GET", f"{ROOT}/requests")["requests"]
    reply = {"revision": mine["view"]["revision"], "body": "It is only a label"}
    _ok(person, "POST", f"{ROOT}/requests/{mine['requestId']}/reply", json=reply)
    judge("clarifications", "copy")
    review = _ok(sam, "GET", f"{ROOT}/corrections/{mine['requestId']}")
    assert (review["before"], review["after"]) == (["billing", "ledger"], ["copy"])
    accept["scope"] = seen()["scope"]
    assert tess.post(f"{ROOT}/acceptances", json=accept).status_code == 409


def test_the_owner_hears_who_published_and_the_history_says_when(real_door: Any) -> None:
    owner = _signed_in(real_door, OWNER_ID, "admin")
    adam = _signed_in(real_door, "adam", "admin")
    _project(real_door)
    _roles(real_door, 1)
    _on(real_door)
    _ok(adam, "POST", f"{ROOT}/policies", json={"revision": 0, "rules": {"copy": "refuse"}})
    _ok(adam, "POST", f"{ROOT}/prompts", json={"revision": 0, "text": DEFAULT_PROMPT})
    _ok(owner, "POST", f"{ROOT}/prompts", json={"revision": 1, "text": DEFAULT_PROMPT})

    def heard(client: Any) -> list[tuple[str, str, str]]:
        asked = {"notify": "true", "types": "intake.notice"}
        events = _ok(client, "GET", "/api/events", params=asked)["events"]
        return [(e["actor"]["id"], e["payload"]["what"], e["notify"]) for e in events]

    assert heard(owner) == [
        ("adam", "policy_published", "intake"),
        ("adam", "rules_looser", "intake"),  # the first rules leave the database out
        ("adam", "prompt_published", "intake"),
    ]
    assert heard(adam) == []
    first, second = _ok(owner, "GET", f"{ROOT}/policies")
    assert (first["author"], first["publishedAt"]) == ("", None)
    assert second["author"] == "Adam" and second["publishedAt"]
    versions = _ok(owner, "GET", f"{ROOT}/prompts")["versions"]
    assert versions[0]["author"] == "Adam" and versions[0]["publishedAt"]


@pytest.fixture
def accepted(real_door: Any, person: Any, tess: Any) -> list[str]:
    """Every read of an accepted ticket that gives what `rina` wrote or sent."""
    _send(person)
    [item] = _ok(tess, "GET", f"{ROOT}/inbox")["requests"]
    judged = {"scope": item["scope"], "classes": ["copy"], "reason": "Small"}
    revision = _ok(tess, "POST", f"{ROOT}/clarifications", json=judged)
    accept = {"scope": item["scope"] | {"revision": revision}, "destination": "backlog"}
    ref = f"/api/tickets/{_ok(tess, 'POST', f'{ROOT}/acceptances', json=accept)}"
    ticket = _ok(tess, "GET", ref)["ticket"]
    edited = {"version": ticket["version"], "bodyMarkdown": "Show them all"}
    _ok(tess, "PATCH", ref, json=edited)
    [old] = _ok(tess, "GET", f"{ref}/body-revisions")["revisions"]
    with write_tx(real_door.db) as tx:
        comment(tx, ticket, "rina", "theirs")
        shown = {"commentId": "cm_theirs"}
        tx.emit("comment.created", actor_id="rina", ticket_id=ticket["id"], payload=shown)
    sent = {"file": ("a.txt", b"mon 3", "text/plain")}
    file = _ok(tess, "POST", "/api/attachments", files=sent)["attachment"]
    said = {"bodyMarkdown": "The file", "attachmentIds": [file["id"]]}
    _ok(tess, "POST", f"{ref}/comments", json=said)
    with write_tx(real_door.db) as tx:
        tx.execute("UPDATE attachments SET uploader_id='rina' WHERE id=?", (file["id"],))
    [asked] = _ok(tess, "GET", f"{ref}/request")["messages"]
    return [
        ref,
        f"{ref}/request",
        asked["files"][0]["url"],
        f"{ref}/comments",
        f"{ref}/body-revisions",
        f"{ref}/body-revisions/{old['id']}",
        f"{ref}/history",
        file["url"],
    ]


def test_a_program_that_does_not_say_it_shows_the_mark_gets_no_text_from_outside(
    real_door: Any, person: Any, tess: Any, accepted: list[str]
) -> None:
    """An agent with an older command line would read it as if one of us wrote it."""
    agent = real_door.key("boss", "lead")
    for road in accepted:
        refused = agent.get(road)
        assert (refused.status_code, refused.json()["error"]["code"]) == (409, "client_too_old")
        assert agent.get(road, headers={shows_outside.HEADER: "1"}).status_code == 200, road
        assert tess.get(road).status_code == 200, road  # a person reads it on the page
        assert person.get(road).status_code in (403, 404), road  # they have their own page
    for headers, excerpt in (({}, None), ({shows_outside.HEADER: "1"}, "theirs")):
        items = _ok(agent, "GET", "/api/activity", headers=headers)["items"]
        assert [i["excerpt"] for i in items if i["excerptFromOutside"]] == [excerpt]
    own = _ok(
        tess, "POST", "/api/tickets", json={"project": "alpha", "title": "Ours", "kind": "task"}
    )
    ours = f"/api/tickets/{own['ticket']['key']}"
    for road in (ours, f"{ours}/history"):
        assert agent.get(road).status_code == 200, road


def test_what_a_write_answers_leaves_the_text_from_outside_out_for_such_a_program(
    real_door: Any, tess: Any, accepted: list[str]
) -> None:
    """The write is done, so it is never refused: the program would do it again."""
    agent, ref = real_door.key("boss", "lead"), accepted[0]
    marks = {shows_outside.HEADER: "1"}
    made = {"project": "alpha", "title": "Ours", "kind": "task", "bodyMarkdown": "Our own"}
    own = _ok(tess, "POST", "/api/tickets", json=made)["ticket"]
    ours = f"/api/tickets/{own['key']}"

    def patch(road: str, version: int, headers: dict[str, str]) -> dict[str, Any]:
        sent = {"version": version, "priority": "high"}
        return dict(_ok(agent, "PATCH", road, json=sent, headers=headers)["ticket"])

    blocked = _ok(agent, "POST", f"{ref}/blockers", json={"by": own["key"]})["ticket"]
    changed = patch(ref, blocked["version"], {})
    for answer in (blocked, changed):
        assert answer["fromOutside"] is True
        assert (answer["body"], answer["bodyMarkdown"]) == (None, None)
    assert [b["key"] for b in changed["blockedBy"]] == [own["key"]]
    assert changed["priority"] == "high"  # and it is done
    assert patch(ref, changed["version"], marks)["bodyMarkdown"].strip() == "Show them all"
    version = _ok(tess, "GET", ours)["ticket"]["version"]
    assert patch(ours, version, {})["bodyMarkdown"].strip() == "Our own"
