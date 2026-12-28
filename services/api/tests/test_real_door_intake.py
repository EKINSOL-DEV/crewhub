"""CL-856: Intake in the real app, with a real login. Each route of it tells a restricted person the same in every case
where they get nothing: no answer gives away that a project, a request or a switch exists."""

from dataclasses import replace
from typing import Any

import pytest

from crewhub_loops.api import intake as intake_routes
from crewhub_loops.api import security, shows_outside
from crewhub_loops.api.routers import intake
from crewhub_loops.domain import (
    automation_run,
    intake_files,
    intake_mark,
    plugin_receipts,
    project_access,
    restriction,
    write_journal,
)
from crewhub_loops.domain.agents import MEMBERS_ADD, MEMBERS_REMOVE
from crewhub_loops.domain.intake_advice import DEFAULT_PROMPT
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.intake_standstill import Standstill
from crewhub_loops.domain.plugin_permissions import AccessRequest
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.intake_package import current_host
from crewhub_loops.uploads.store import INTAKE_MARK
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


def _roles(real_door: Any, revision: int, *holders: str, **others: str | tuple[str, ...]) -> None:
    kind = "seed" if revision == 1 else "save"
    start = real_door.db.query_one("SELECT operation_id FROM project_access_seed")["operation_id"]
    with write_tx(real_door.db) as tx:
        tx.execute(
            "INSERT INTO project_access_revisions"
            " (project_id,revision,operation_id,plan_kind,saved_by,saved_at) VALUES (?,?,?,?,?,'t')",
            (PROJECT, revision, start if revision == 1 else f"op-{revision}", kind, OWNER_ID),
        )
        tx.execute(
            "UPDATE project_roles SET to_rev=? WHERE to_rev IS NULL AND project_id=?",
            (revision, PROJECT),
        )
        for who, held in (dict.fromkeys(holders, "intake") | others).items():
            for role in (held,) if isinstance(held, str) else held:
                tx.execute(
                    "INSERT INTO project_roles VALUES (?,?,?,'admin',?,NULL)",
                    (PROJECT, who, role, revision),
                )


def _project(real_door: Any) -> None:
    """Without roles for anybody: each test says who has what."""
    assert project_access.position(real_door.db) == "on"
    with write_tx(real_door.db) as tx:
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


@pytest.fixture
def own_record(real_door: Any) -> None:
    """For a test that breaks the record of changes on purpose: what it misses then is not judged as
    a write of the product that nobody watched."""
    write_journal.sandbox(real_door.db)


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
    if path.startswith(OWN) and not path.endswith(
        ("/erase", "/remove")
    ):  # and the same on each of them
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


def test_a_triager_who_may_send_nothing_makes_a_request_of_a_reply(
    real_door: Any, person: Any, tess: Any
) -> None:
    """The project roles are On. Only the right of the requester counts, not that of who clicks."""
    assert project_access.position(real_door.db) == "on"
    own = {"title": "Mine", "body": "From the triager", "attachmentIds": []}
    assert tess.post(f"{ROOT}/requests", json=own).status_code == 403
    _ok(tess, "POST", f"{ROOT}/acceptances", json=_to_accept(person, tess))
    [mine] = _ok(person, "GET", f"{ROOT}/requests")["requests"]
    reply = {"revision": mine["view"]["revision"], "body": "Also the month"}
    _ok(person, "POST", f"{ROOT}/requests/{mine['requestId']}/reply", json=reply)
    [item] = _ok(tess, "GET", f"{ROOT}/inbox")["requests"]
    more = {"scope": item["scope"], "replyRevision": item["waitingModeration"][0]}

    def requests() -> int:
        return len(real_door.db.query("SELECT 1 FROM p_intake_requests"))

    _roles(real_door, 4, "rosa", tess="triager")  # the requester may not send any more
    assert tess.post(f"{ROOT}/followups/new", json=more).status_code == 403
    assert requests() == 1
    _roles(real_door, 5, "rina", tess="triager")
    _ok(tess, "POST", f"{ROOT}/followups/new", json=more)
    assert requests() == 2
    bodies = [r["body"] for r in _ok(person, "GET", f"{ROOT}/requests")["requests"]]
    assert sorted(bodies) == ["Also the month", "Show them"]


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
    """Every read of an accepted ticket that gives what `rina` wrote or sent. A triager accepts it;
    to change the ticket afterwards takes a role that may do that."""
    _roles(real_door, 4, "rina", tess=("triager", "contributor"))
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
    with write_tx(real_door.db) as tx:  # a member that may change tickets here
        tx.execute(
            "INSERT INTO agent_projects (agent_id,project_id,added_by,added_at)"
            " VALUES ('boss',?,?,'t')",
            (PROJECT, OWNER_ID),
        )
        restriction.roles_given(tx, "boss", PROJECT, actor_id=OWNER_ID, action=MEMBERS_ADD)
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


def test_while_no_change_can_be_recorded_everything_stays_readable_and_each_reads_why(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sam = _signed_in(real_door, "sam", "member")
    owner = _signed_in(real_door, "adam", "admin")
    _roles(real_door, 5, "rina", tess="triager", sam="sensitive_reviewer")
    _send(person)

    def project(client: Any) -> Any:
        return next(iter(client.get("/api/intake").json()["projects"]), None)

    before = [_ok(person, "GET", f"{ROOT}/requests"), _ok(tess, "GET", f"{ROOT}/inbox")]
    assert project(person)["standstill"] is None
    monkeypatch.setenv("CHL_WRITE_JOURNAL", "off")
    after = [_ok(person, "GET", f"{ROOT}/requests"), _ok(tess, "GET", f"{ROOT}/inbox")]
    assert after == before
    ask = {"title": "T", "body": "B"}
    for client, words in (
        (person, "This cannot be done just now. Try again later."),
        (tess, "Nothing can be changed in Intake now. An admin of crewhub must solve this."),
        (owner, "Take the setting CHL_WRITE_JOURNAL=off away and start crewhub again."),
    ):
        refused = client.post(f"{ROOT}/requests", json=ask)
        error = refused.json()["error"]
        assert (refused.status_code, error["detail"]) == (503, {"reason": "standstill"})
        assert (
            error["message"].endswith(words) and project(client)["standstill"] == error["message"]
        )
    # Who has no page here does not hear that there is an Intake
    never = sam.post("/api/intake/pr_none/requests", json=ask)
    monkeypatch.setenv("CHL_WRITE_JOURNAL", "on")
    _roles(real_door, 6, "rina")
    monkeypatch.setenv("CHL_WRITE_JOURNAL", "off")
    assert (sam.post(f"{ROOT}/requests", json=ask).text, project(sam)) == (never.text, None)


def test_every_page_reads_the_same_while_no_change_can_be_recorded(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over every road that reads, so that a later one cannot be forgotten."""
    owner = _signed_in(real_door, OWNER_ID, "admin")
    _roles(real_door, 4, "rina", tess="triager")
    _send(person)
    [mine] = _ok(person, "GET", f"{ROOT}/requests")["requests"]
    names = {"project_id": PROJECT, "request_id": mine["requestId"]}
    names |= {"attachment_id": mine["files"][0]["id"], "ticket_id": "none"}
    pages = [path.format(**names) for method, path in ROADS if method == "GET"]

    def read() -> list[tuple[int, bytes]]:
        asked = {"setting": "policy"}  # of the owner's notices; the other pages do not look at it
        answers = [c.get(page, params=asked) for page in pages for c in (person, tess, owner)]
        return [(a.status_code, a.content) for a in answers]

    before = read()
    assert {status for status, _ in before} <= {200, 403, 404}
    opened = {pages[i // 3] for i, (status, _) in enumerate(before) if status == 200}
    # Every page opened for somebody, but for the correction: none is open
    assert set(pages) - opened == {f"{ROOT}/corrections/{mine['requestId']}"}
    monkeypatch.setenv("CHL_WRITE_JOURNAL", "off")
    assert read() == before


@pytest.mark.parametrize("change", ["accept", "send"])
@pytest.mark.usefixtures("own_record")
def test_when_the_record_stops_during_a_change_nothing_of_it_stays(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    file = _ok(person, "POST", f"{ROOT}/files", files={"file": ("w.txt", b"mon 3", "text/plain")})
    ask = {"title": "Totals", "body": "Show them", "attachmentIds": [file["id"]]}
    tables = ("tickets", "p_intake_requests", "p_intake_history", "p_intake_files", "events")
    client, road, body = person, "requests", ask
    if change == "accept":
        _ok(person, "POST", f"{ROOT}/requests", json=ask)
        [item] = _ok(tess, "GET", f"{ROOT}/inbox")["requests"]
        judged = {"scope": item["scope"], "classes": ["copy"], "reason": "Small"}
        revision = _ok(tess, "POST", f"{ROOT}/clarifications", json=judged)
        client, road = tess, "acceptances"
        body = {"scope": item["scope"] | {"revision": revision}, "destination": "backlog"}
    monkeypatch.setattr(write_journal, "_dead", [])
    place, name = (Intake, "accept") if change == "accept" else (intake_files, "join")
    real = getattr(place, name)

    def stops(first: Any, *args: Any, **more: Any) -> Any:
        done = real(first, *args, **more)
        tx = getattr(first, "tx", first)
        tx.write_journal_on = False  # as at every real place where it stops
        write_journal._fail(tx, "a test")  # noqa: SLF001
        return done

    def rows() -> list[Any]:
        return [[tuple(r) for r in real_door.db.query(f"SELECT * FROM {t}")] for t in tables]  # noqa: S608

    before = rows()
    monkeypatch.setattr(place, name, stops)
    refused = client.post(f"{ROOT}/{road}", json=body)
    assert (refused.status_code, refused.json()["error"]["detail"]) == (
        503,
        {"reason": "standstill"},
    )
    assert rows() == before


@pytest.mark.usefixtures("own_record")
def test_every_admin_hears_once_that_intake_stands_still(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _signed_in(real_door, OWNER_ID, "admin")
    adam = _signed_in(real_door, "adam", "admin")
    watch = Standstill(real_door.state)

    def heard(client: Any) -> list[str]:
        asked = {"notify": "true", "types": "intake.notice"}
        return [
            e["payload"]["what"] for e in _ok(client, "GET", "/api/events", params=asked)["events"]
        ]

    watch.sweep()
    assert heard(owner) == []
    monkeypatch.setattr(write_journal, "_dead", [write_journal.Failure("t", None)])
    for _ in range(3):
        person.post(f"{ROOT}/requests", json={"title": "T", "body": "B"})
        watch.sweep()
    assert heard(owner) == heard(adam) == ["record_stopped"]
    assert heard(tess) == []


AUTOMATIONS = "/api/projects/alpha/automations"
LEFT = (
    "tickets p_intake_requests p_intake_history p_intake_files attachments events comments"
    " automation_runs ticket_labels labels deliveries ticket_history"
    " p_intake_texts p_intake_file_names p_intake_removals"
).split()


@pytest.fixture
def owner(real_door: Any, person: Any, tess: Any) -> Any:
    """Signed in; in the project a real automation gives every new ticket a label."""
    client = _signed_in(real_door, OWNER_ID, "admin")
    _ok(client, "POST", "/api/projects/alpha/labels", json={"name": "board", "color": "coral"})
    _ok(client, "PUT", f"{AUTOMATIONS}/settings", json={"enabled": True, "version": 0})
    label = {"type": "add_label", "label": "board"}
    rule = {"name": "Label", "state": "on", "when": {"type": "created"}, "actions": [label]}
    _ok(client, "POST", AUTOMATIONS, json=rule)
    return client


def _fails(monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    """The record breaks once: after an automation wrote something, or in its own last tally."""
    monkeypatch.setattr(write_journal, "_dead", [])
    if where == "automation":
        real = automation_run._apply_add_label  # noqa: SLF001

        def stops(tx: Any, *args: Any) -> Any:
            done = real(tx, *args)
            assert tx.query("SELECT 1 FROM ticket_labels") and tx.write_journal_on
            tx.write_journal_on = False  # as at every real place where it stops
            write_journal._fail(tx, "a test")  # noqa: SLF001
            return done

        monkeypatch.setattr(automation_run, "_apply_add_label", stops)
    else:
        tally = write_journal.observe

        def breaks(tx: Any) -> None:
            if not write_journal._dead:  # noqa: SLF001
                tx.conn.execute("DROP TABLE temp.write_journal")
            tally(tx)

        monkeypatch.setattr(write_journal, "observe", breaks)


def _kept(real_door: Any) -> dict[str, list[Any]]:
    rows = {t: [tuple(r) for r in real_door.db.query(f"SELECT * FROM {t}")] for t in LEFT}  # noqa: S608
    folder = real_door.state.settings.uploads_dir
    # The mark of the folder is no file of anybody: the first upload makes it, and it stays
    files = (p for p in folder.rglob("*") if p.is_file() and p.name != INTAKE_MARK)
    return rows | {"disk": sorted(files)}


def _to_accept(person: Any, tess: Any) -> dict[str, Any]:
    _ok(person, "POST", f"{ROOT}/requests", json={"title": "Totals", "body": "Show them"})
    [item] = _ok(tess, "GET", f"{ROOT}/inbox")["requests"]
    judged = {"scope": item["scope"], "classes": ["copy"], "reason": "Small"}
    revision = _ok(tess, "POST", f"{ROOT}/clarifications", json=judged)
    return {"scope": item["scope"] | {"revision": revision}, "destination": "backlog"}


@pytest.mark.parametrize("where", ["automation", "tally"])
@pytest.mark.usefixtures("own_record")
def test_a_record_that_fails_at_the_very_end_takes_an_acceptance_back_and_no_ordinary_ticket(
    real_door: Any, person: Any, tess: Any, owner: Any, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    accept = _to_accept(person, tess)
    before = _kept(real_door)
    with monkeypatch.context() as broken:
        _fails(broken, where)
        refused = tess.post(f"{ROOT}/acceptances", json=accept)
        assert write_journal.status()["state"] == "failed"
        assert (refused.status_code, refused.json()["error"]["detail"]) == (
            503,
            {"reason": "standstill"},
        )
        assert _kept(real_door) == before
    # The record is back, as after a start: the same click works, and once
    key = _ok(tess, "POST", f"{ROOT}/acceptances", json=accept)
    after = _kept(real_door)
    more = {t: len(after[t]) - len(before[t]) for t in ("tickets", "automation_runs")}
    assert more == {"tickets": 1, "automation_runs": 1}
    assert tess.post(f"{ROOT}/acceptances", json=accept).status_code in (403, 409)
    assert _kept(real_door) == after
    labels = _ok(tess, "GET", f"/api/tickets/{key}")["ticket"]["labels"]
    assert [found["name"] for found in labels] == ["board"]

    # Everybody else's write goes on, with what the automation did
    with monkeypatch.context() as broken:
        _fails(broken, where)
        made = _ok(owner, "POST", "/api/tickets", json={"project": "alpha", "title": "Ordinary"})
        assert write_journal.status()["state"] == "failed"
    assert len(_kept(real_door)["automation_runs"]) == len(after["automation_runs"]) + 1
    shown = _ok(owner, "GET", f"/api/tickets/{made['ticket']['key']}")["ticket"]
    assert [found["name"] for found in shown["labels"]] == ["board"]


@pytest.mark.usefixtures("own_record")
def test_a_record_that_fails_at_the_very_end_takes_an_erase_back_with_every_file(
    real_door: Any, person: Any, tess: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    week = {"file": ("week.txt", b"mon 3", "text/plain")}
    file = _ok(person, "POST", f"{ROOT}/files", files=week)["id"]
    form = {"title": "Totals", "body": "Show them", "attachmentIds": [file]}
    _ok(person, "POST", f"{ROOT}/requests", json=form)
    [item] = _ok(tess, "GET", f"{ROOT}/inbox")["requests"]
    link = item["request"]["files"][0]["url"]
    path = f"{ROOT}/requests/{item['scope']['requestId']}/erase"
    body = {"revision": item["scope"]["revision"], "files": True}
    before = _kept(real_door)
    with monkeypatch.context() as broken:
        _fails(broken, "tally")
        refused = owner.post(path, json=body)
        assert (refused.status_code, refused.json()["error"]["detail"]) == (
            503,
            {"reason": "standstill"},
        )
        assert write_journal.status()["state"] == "failed" and _kept(real_door) == before
        # Still so for the next one, and what was not erased is still read
        assert owner.post(path, json=body).status_code == 503 and _kept(real_door) == before
        assert tess.get(link).content == b"mon 3"
    # The record is back, as after a start: now it goes, with the file
    assert owner.post(path, json=body).status_code == 204
    assert tess.get(link).status_code == 404
    assert len(_kept(real_door)["disk"]) == len(before["disk"]) - 1


@pytest.mark.usefixtures("own_record")
def test_a_file_whose_row_is_taken_back_leaves_nothing_on_disk(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _kept(real_door)
    week = {"file": ("week.txt", b"mon 3", "text/plain")}
    real, asked = intake_routes._recorded, []  # noqa: SLF001

    def at_the_end(tx: Any) -> None:
        asked.append(len(_kept(real_door)["disk"]))
        real(tx)

    monkeypatch.setattr(intake_routes, "_recorded", at_the_end)
    monkeypatch.setattr(write_journal, "_dead", [])
    tally = write_journal.observe

    def breaks(tx: Any) -> None:
        if tx.query_one("SELECT 1 FROM p_intake_files"):  # not at the question before the upload
            tx.conn.execute("DROP TABLE temp.write_journal")
        tally(tx)

    monkeypatch.setattr(write_journal, "observe", breaks)
    assert person.post(f"{ROOT}/files", files=week).status_code == 503
    assert asked[-1] == len(before["disk"]) + 1  # it was there
    assert _kept(real_door) == before


@pytest.mark.usefixtures("own_record")
def test_the_last_look_writes_nothing(
    real_door: Any, person: Any, tess: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    accept = _to_accept(person, tess)
    real, wrote = intake_routes._recorded, []  # noqa: SLF001

    def counted(tx: Any) -> None:
        before = tx.conn.total_changes
        try:
            real(tx)
        finally:
            wrote.append(tx.conn.total_changes - before)

    monkeypatch.setattr(intake_routes, "_recorded", counted)
    with monkeypatch.context() as broken:
        _fails(broken, "tally")
        assert tess.post(f"{ROOT}/acceptances", json=accept).status_code == 503
    _ok(tess, "POST", f"{ROOT}/acceptances", json=accept)
    assert wrote == [0, 0, 0, 0]  # Intake's own look and the last one, refused and saved


@pytest.mark.parametrize("what", ["Intake off", "role", "access", "account"])
@pytest.mark.usefixtures("own_record")
def test_taking_away_works_while_the_record_is_broken(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    owner = _signed_in(real_door, OWNER_ID, "admin")
    monkeypatch.setattr(write_journal, "_dead", [write_journal.Failure("t", None)])
    assert tess.get(f"{ROOT}/inbox").status_code == 200  # still open: only reading is left
    who, page = tess, "inbox"
    if what == "Intake off":
        _ok(owner, "PUT", SWITCH, json={"enabled": False, "revision": 1})
        who, page = person, "requests"  # who triages goes on reading what was asked
    elif what == "role":
        with write_tx(real_door.db) as tx:
            assert restriction.end_roles(
                tx, "tess", actor_id=OWNER_ID, action=MEMBERS_REMOVE, project_id=PROJECT
            )
    elif what == "access":
        road = "/api/users/tess/restriction"
        _ok(owner, "POST", road, json={"hash": _ok(owner, "POST", f"{road}/preview")["hash"]})
    else:
        _ok(owner, "PATCH", "/api/users/tess", json={"disabled": True})
    assert who.get(f"{ROOT}/{page}").status_code in (401, 403, 404)


@pytest.mark.usefixtures("own_record")
def test_only_what_really_shows_the_requester_less_stands_when_the_record_fails_at_the_end(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server compares in that very write; the same value again closes nothing."""
    _roles(real_door, 4, "rina", tess="project_admin")
    road = f"{ROOT}/visibility"

    def stands() -> tuple[str, int]:
        now = _ok(tess, "GET", road)
        return now["visibility"], now["revision"]

    def change(value: str, revision: int) -> int:
        with monkeypatch.context() as broken:
            _fails(broken, "tally")
            asked = {"visibility": value, "revision": revision, "opened": opened}
            status = tess.put(road, json=asked).status_code
            assert write_journal.status()["state"] == "failed"
        return int(status)

    opened = _ok(tess, "GET", road)["opened"]
    assert change("ticket", 0) == 503
    assert stands() == ("ticket", 0)
    assert change("outcome", 0) == 200
    assert stands() == ("outcome", 1)
    assert (change("outcome", 1), change("ticket", 1)) == (503, 503)
    assert stands() == ("outcome", 1)


@pytest.mark.usefixtures("own_record")
def test_intake_off_gives_somebody_from_outside_nothing_any_more_also_with_a_broken_record(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of a ticket that was accepted already: old links, files, the search, notices."""
    _roles(real_door, 4, "rina", tess=("triager", "contributor"))  # so that tess may comment
    owner = _signed_in(real_door, OWNER_ID, "admin")
    file = _ok(person, "POST", f"{ROOT}/files", files={"file": ("w.txt", b"zebra", "text/plain")})
    ask = {"title": "zebra", "body": "zebra", "attachmentIds": [file["id"]]}
    _ok(person, "POST", f"{ROOT}/requests", json=ask)
    [item] = _ok(tess, "GET", f"{ROOT}/inbox")["requests"]
    judged = {"scope": item["scope"], "classes": ["copy"], "reason": "Small"}
    revision = _ok(tess, "POST", f"{ROOT}/clarifications", json=judged)
    accept = {"scope": item["scope"] | {"revision": revision}, "destination": "backlog"}
    key = _ok(tess, "POST", f"{ROOT}/acceptances", json=accept)
    later = {"file": ("later.txt", b"zebra", "text/plain")}
    added = _ok(tess, "POST", "/api/attachments", files=later)["attachment"]["id"]
    said = {"bodyMarkdown": "zebra", "attachmentIds": [added]}
    _ok(tess, "POST", f"/api/tickets/{key}/comments", json=said)
    [mine] = _ok(person, "GET", f"{ROOT}/requests")["requests"]
    links = [f"{ROOT}/requests/{mine['requestId']}/files/{at}" for at in (file["id"], added)]
    assert [person.get(link).content for link in links] == [b"zebra", b"zebra"]
    assert _ok(person, "GET", "/api/intake")["notices"]

    monkeypatch.setattr(write_journal, "_dead", [write_journal.Failure("t", None)])
    _ok(owner, "PUT", SWITCH, json={"enabled": False, "revision": 1})
    directory = _ok(person, "GET", "/api/intake")
    assert (directory["projects"], directory["notices"]) == ([], [])
    pages = [f"{ROOT}/requests", f"/api/tickets/{key}", f"/api/tickets/{key}/comments"]
    pages += ["/api/tickets?q=zebra", "/api/board/alpha", "/api/events?notify=true"]
    pages += [f"/api/attachments/{at}/raw" for at in (file["id"], added)]
    for page in [*links, *pages]:
        answer = person.get(page)
        assert answer.status_code in (403, 404) and "zebra" not in answer.text, page


def test_who_cannot_show_the_requester_less_now_reads_what_does_close(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _signed_in(real_door, OWNER_ID, "admin")
    pam = _signed_in(real_door, "pam", "member")
    admins = {OWNER_ID: "project_admin", "pam": "project_admin"}
    _roles(real_door, 5, "rina", tess="triager", **admins)
    monkeypatch.setattr(write_journal, "_dead", [write_journal.Failure("t", None)])

    def said(client: Any, visibility: str = "outcome") -> str:
        asked = {"visibility": visibility, "revision": 0}
        refused = client.put(f"{ROOT}/visibility", json=asked)
        error = refused.json()["error"]
        assert (refused.status_code, error["detail"]) == (503, {"reason": "standstill"})
        return str(error["message"])

    none = "This cannot be saved now: crewhub keeps no record of changes. "
    assert said(owner) == none + (
        "To close it now, switch Intake off for this project. People from outside then read nothing"
        " of it any more; a page they have open closes within a minute, as long as crewhub answers."
        " Switch it on again and they see only the outcome, until somebody chooses here what they see."
    )
    assert said(pam) == none + (
        "An admin of crewhub can close it now by switching Intake off for this project."
    )
    # Only for who has that page, and only when it shows less
    asked = {"visibility": "outcome", "revision": 0}
    assert person.put(f"{ROOT}/visibility", json=asked).status_code == 404
    ask = "Nothing can be changed in Intake now. An admin of crewhub must solve this."
    assert said(tess) == said(pam, "ticket") == ask


def test_who_shows_only_the_outcome_already_is_not_told_to_close_it(
    real_door: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    road, less = f"{ROOT}/visibility", {"visibility": "outcome", "revision": 0}
    _ok(owner, "PUT", road, json=less)
    monkeypatch.setattr(write_journal, "_dead", [write_journal.Failure("t", None)])
    refused = owner.put(road, json=less | {"revision": 1})
    assert refused.status_code == 503
    assert refused.json()["error"]["message"].startswith("Nothing can be changed in Intake: ")


VISIBLE = f"{ROOT}/visibility"


def _off_on(real_door: Any, owner: Any) -> None:
    row = real_door.db.query_one("SELECT revision FROM project_plugins WHERE plugin_id='intake'")
    off = _ok(owner, "PUT", SWITCH, json={"enabled": False, "revision": row["revision"]})
    _ok(owner, "PUT", SWITCH, json={"enabled": True, "revision": off["revision"]})


def _decide(owner: Any, *decisions: str) -> None:
    for decision in decisions:
        [review] = _ok(owner, "GET", "/api/projects/alpha/plugins/access")["reviews"]
        assert decision in review["actions"]
        # Said at the approval that comes back, and only there
        assert review["chooseAgain"] == (
            "approve" in review["actions"] or "opt_in" in review["actions"]
        )
        chosen = {"decision": decision, **{k: review[k] for k in ("revision", "comparison")}}
        _ok(owner, "PUT", f"{SWITCH}/access/{review['channel']}", json=chosen)


def _approved_again(_: Any, owner: Any) -> None:
    _decide(owner, "revoke", "approve", "opt_in")


def _allowed_again(_: Any, owner: Any) -> None:
    _decide(owner, "withdraw", "opt_in")


def _archived(_: Any, owner: Any) -> None:
    for step in ("archive", "restore"):
        revision = _ok(owner, "GET", "/api/projects/alpha")["project"]["revision"]
        _ok(owner, "POST", f"/api/projects/alpha/{step}", json={"revision": revision})


@pytest.fixture
def seen(real_door: Any, person: Any, tess: Any) -> Any:
    """What `rina` reads of her accepted ticket: its words, a file and a comment on it, news."""
    _roles(real_door, 4, "rina", tess=("triager", "contributor"))  # so that tess may comment
    owner = _signed_in(real_door, OWNER_ID, "admin")
    _send(person)
    [item] = _ok(tess, "GET", f"{ROOT}/inbox")["requests"]
    judged = {"scope": item["scope"], "classes": ["copy"], "reason": "Small"}
    revision = _ok(tess, "POST", f"{ROOT}/clarifications", json=judged)
    accept = {"scope": item["scope"] | {"revision": revision}, "destination": "backlog"}
    key = _ok(tess, "POST", f"{ROOT}/acceptances", json=accept)
    later = {"file": ("later.txt", b"zebra", "text/plain")}
    file = _ok(tess, "POST", "/api/attachments", files=later)["attachment"]["id"]
    said = {"bodyMarkdown": "zebra", "attachmentIds": [file]}
    _ok(tess, "POST", f"/api/tickets/{key}/comments", json=said)
    [mine] = _ok(person, "GET", f"{ROOT}/requests")["requests"]

    def comment_again() -> None:
        _ok(tess, "POST", f"/api/tickets/{key}/comments", json={"bodyMarkdown": "zebra again"})

    def read() -> tuple[bool, bool, int]:
        page = person.get(f"{ROOT}/requests")
        [row] = page.json()["requests"]
        assert row["view"]["outcome"]["status"] == "accepted"  # never an error: the outcome stays
        shown = row["ticket"] is not None
        assert ("zebra" in page.text) == shown
        for path in (f"/api/tickets/{key}", f"/api/tickets/{key}/comments", "/api/tickets?q=zebra"):
            assert person.get(path).status_code in (403, 404), path
        notices = [n["what"] for n in _ok(person, "GET", "/api/intake")["notices"]]
        link = f"{ROOT}/requests/{mine['requestId']}/files/{file}"
        return shown, person.get(link).status_code == 200, notices.count("reply")

    read.owner, read.key, read.comment_again = owner, key, comment_again  # type: ignore[attr-defined]
    return read


def _finish(owner: Any, key: str) -> None:
    ticket = _ok(owner, "GET", f"/api/tickets/{key}")["ticket"]
    done = {"version": ticket["version"], "status": "done", "afterId": None}
    _ok(owner, "POST", f"/api/tickets/{key}/move", json=done)


@pytest.mark.parametrize("road", [_off_on, _approved_again, _allowed_again, _archived])
def test_after_intake_came_back_a_requester_sees_only_the_outcome_until_somebody_chooses(
    real_door: Any, person: Any, tess: Any, seen: Any, road: Any
) -> None:
    owner = seen.owner
    assert seen() == (True, True, 1)  # the first time on: the whole ticket
    before = _ok(owner, "GET", VISIBLE)
    assert (before["visibility"], before["choose"]) == ("ticket", None)
    if road is _archived:
        _finish(owner, seen.key)
    road(real_door, owner)
    seen.comment_again()
    assert seen() == (False, False, 1)  # and no news of a comment they are not shown
    now = _ok(owner, "GET", VISIBLE)
    assert (now["visibility"], now["choose"]) == ("outcome", {"accepted": 1, "comments": 1})

    def choose(client: Any) -> bool:
        [entry] = _ok(client, "GET", "/api/intake")["projects"]
        return bool(entry["choose"])

    assert [choose(c) for c in (owner, tess, person)] == [True, True, False]
    # Somebody who still has the page from before it closed
    stale = {"visibility": "ticket", "revision": 0}
    for sent in (stale, stale | {"opened": before["opened"]}):
        assert owner.put(VISIBLE, json=sent).status_code == 409
    assert seen() == (False, False, 1)
    full = {"visibility": "ticket", "revision": 0, "opened": now["opened"]}
    assert _ok(owner, "PUT", VISIBLE, json=full) == 1
    assert seen()[:2] == (True, True) and not choose(owner)
    road(real_door, owner)  # and once more: that choice is over too
    assert seen()[:2] == (False, False)
    less = {"visibility": "outcome", "revision": 1}  # needs no fresh page
    assert _ok(owner, "PUT", VISIBLE, json=less) == 2
    assert _ok(owner, "GET", VISIBLE)["choose"] is None
    assert seen()[:2] == (False, False)


def test_an_admin_who_approved_and_comes_back_is_a_way_back_too(
    real_door: Any, person: Any, tess: Any, seen: Any
) -> None:
    """Off and on again, or no admin for a while. A name or a password changes nothing."""
    owner = seen.owner
    amy = _signed_in(real_door, "amy", "admin")
    _signed_in(real_door, "bea", "admin")
    _decide(owner, "revoke")
    _decide(amy, "approve")
    _decide(owner, "opt_in")
    revision = 0

    def choose() -> None:
        nonlocal revision
        now = _ok(owner, "GET", VISIBLE)
        full = {"visibility": "ticket", "revision": revision, "opened": now["opened"]}
        revision = _ok(owner, "PUT", VISIBLE, json=full)
        assert seen()[0]

    choose()
    for sent in ({"displayName": "Amy B"}, {"password": "another-long-one"}, {"disabled": False}):
        _ok(owner, "PATCH", "/api/users/amy", json=sent)
        assert seen()[0], sent
    for step in ({"disabled": True}, {"disabled": False}):  # somebody who approved nothing here
        _ok(owner, "PATCH", "/api/users/bea", json=step)
        assert seen()[0]
    for off, on in (
        ({"disabled": True}, {"disabled": False}),
        ({"role": "member"}, {"role": "admin"}),
    ):
        _ok(owner, "PATCH", "/api/users/amy", json=off)
        assert _ok(person, "GET", "/api/intake")["projects"] == []  # closed
        _ok(owner, "PATCH", "/api/users/amy", json=on)
        assert seen()[:2] == (False, False)
        choose()


def test_only_an_admin_of_crewhub_hears_that_the_last_closing_is_not_written_down(
    real_door: Any, person: Any, tess: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _signed_in(real_door, OWNER_ID, "admin")
    clients = (owner, tess, person)
    said = [_ok(c, "GET", "/api/intake")["projects"][0]["unmarked"] for c in clients]
    assert said == [None, None, None]
    monkeypatch.setattr(intake_mark, "missing", lambda *_: True)
    said = [_ok(c, "GET", "/api/intake")["projects"][0]["unmarked"] for c in clients]
    assert said[0].startswith("crewhub could not write down that Intake was closed. If an older")
    assert said[1:] == [None, None]
