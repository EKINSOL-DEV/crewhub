"""CL-856: the roads of Intake that only the project roles decide, one by one, over HTTP.

Each road refuses a person without the role it needs, also one with another administrator's right,
and does not refuse the person who has it. `test_permission_parity.py` holds the same set."""

from dataclasses import replace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import ApiError, install_error_handlers
from crewhub_loops.api.intake_application import application_routes
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import permission_catalogue as cat
from crewhub_loops.auth import write_boundary as boundary
from crewhub_loops.auth.deps import Principal, current_principal, require_agent, require_human
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.domain import plugin_receipts
from crewhub_loops.domain.intake_desk import LeadDesk
from crewhub_loops.domain.intake_navigation import directory
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.plugin_intake_runs import LeadRuns
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins import intake_package
from test_intake_lead import LEAD
from test_intake_service import ADMIN, OTHER, PROJECT, REQUESTER, SECOND, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_intake_host import change_roles, mount
from test_plugin_permissions import _switch

ROOT = "/api/intake/{project_id}"
SCOPE = {
    "projectId": PROJECT,
    "requestId": "r1",
    "revision": 1,
    "policyRevision": 0,
    "promptRevision": 0,
}
CLASSES = {"scope": SCOPE, "classes": ["copy"], "reason": "Read"}
# road, its body, the roles that reach it, and administrators whose right is another one
PROJECT_ADMIN = ("project_admin",)
TRIAGE = ("triager",)
ROADS = {
    ("POST", "/requests"): ({"title": "T", "body": "B"}, ("intake",)),
    ("POST", "/requests/{request_id}/reply"): ({"revision": 1, "body": "B"}, ("intake",)),
    ("POST", "/requests/{request_id}/withdraw"): (None, ("intake",)),
    ("POST", "/questions"): ({"scope": SCOPE, "body": "B"}, TRIAGE),
    ("POST", "/notes"): ({"scope": SCOPE, "body": "B"}, TRIAGE),
    ("POST", "/followups"): ({"scope": SCOPE, "replyRevision": 1}, TRIAGE),
    ("POST", "/followups/new"): ({"scope": SCOPE, "replyRevision": 1}, TRIAGE),
    ("POST", "/followups/refuse"): ({"scope": SCOPE, "replyRevision": 1, "reason": "No"}, TRIAGE),
    ("POST", "/clarifications"): (CLASSES, TRIAGE),
    ("POST", "/corrections"): (CLASSES, TRIAGE),
    ("POST", "/confirmations"): (SCOPE, ("sensitive_reviewer",)),
    ("POST", "/refusals"): ({"scope": SCOPE, "reason": "No"}, ("sensitive_reviewer",)),
    ("POST", "/retractions"): (SCOPE, TRIAGE),
    ("POST", "/acceptances"): ({"scope": SCOPE, "destination": "planned"}, TRIAGE),
    ("POST", "/declines"): ({"scope": SCOPE, "reason": "No"}, TRIAGE),
    ("PUT", "/visibility"): ({"revision": 0, "visibility": "outcome"}, PROJECT_ADMIN),
    ("POST", "/requests/{request_id}/erase"): ({"revision": 1}, PROJECT_ADMIN),
    ("POST", "/requests/{request_id}/files/{attachment_id}/remove"): (
        {"revision": 1},
        PROJECT_ADMIN,
    ),
    ("POST", "/policies"): ({"revision": 0, "rules": {"copy": "allow"}}, ()),
    ("POST", "/prompts"): ({"revision": 0, "text": "Rules"}, ()),
    ("POST", "/prompts/restore"): ({"revision": 1, "sourceRevision": 1}, ()),
}


# The project's lead, with its own key (CL-857)
LEAD_ROADS = {("POST", "/lead/next"), ("POST", "/lead/runs/{run_id}")}

OTHER_ROLES = ("project_admin", "intake", "triager", "sensitive_reviewer")


def test_every_road_of_these_actions_is_judged_here() -> None:
    new = {a.id for a in cat.actions(status="by_roles")}
    judged = {(m, ROOT + p) for m, p in {*ROADS, *LEAD_ROADS}}
    judged.add(("POST", ROOT + "/files"))  # an upload: `test_intake_files.py`
    assert judged == {road for road, actions in cat.ROADS.items() if new & set(actions)}


@pytest.mark.parametrize("road", ROADS, ids=lambda r: r[1])
def test_a_road_refuses_everybody_without_its_role(app: AppState, road: tuple[str, str]) -> None:
    host, _ = mount(app, intake_package.validate, ours=intake_package.MANIFEST)
    with write_tx(app.db, app.bus) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Title", "Text")
    body, needs = ROADS[road]
    web = FastAPI()
    web.state.chl = app
    install_error_handlers(web)
    web.include_router(application_routes(host))
    path = (ROOT + road[1]).format(project_id=PROJECT, request_id="r1", attachment_id="f1")

    def status(actor: Principal, *roles: str) -> int:
        with write_tx(app.db) as tx:
            change_roles(tx, actor.id, *roles)
        web.dependency_overrides[require_human] = lambda: actor
        return client.request(road[0], path, json=body).status_code

    client = TestClient(web, raise_server_exceptions=False)
    before = app.db.query_one("SELECT count(*) AS n FROM p_intake_history")
    assert status(TRIAGER) == 403
    assert status(TRIAGER, *(r for r in OTHER_ROLES if r not in needs)) == 403
    if needs and needs != PROJECT_ADMIN:  # an administrator of the installation has no other right
        assert status(ADMIN) == 403
        assert status(ADMIN, "project_admin") == 403
    assert status(replace(TRIAGER, restricted=True), *needs) == 404  # not what this session is
    assert app.db.query_one("SELECT count(*) AS n FROM p_intake_history") == before
    # Past the door for who has it. Of a reply: somebody else's request, so there is none for them
    # Of a yes or a no: there is no open proposal, so there is none for them either
    own = road[1].endswith(("/reply", "/withdraw", "/confirmations", "/refusals", "/remove"))
    assert status(TRIAGER if needs else ADMIN, *needs) in ((404,) if own else (200, 204, 409))


def test_switched_off_a_triager_still_reads_the_requests_and_nobody_changes_one(
    app: AppState,
) -> None:
    host, _ = mount(app, intake_package.validate, ours=intake_package.MANIFEST)
    with write_tx(app.db, app.bus) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Kept", "Text")
    _switch(app, "plugins", False, 1, ADMIN, plugin="intake")
    web = FastAPI()
    web.state.chl = app
    install_error_handlers(web)
    web.include_router(application_routes(host))
    client = TestClient(web, raise_server_exceptions=False)
    web.dependency_overrides[require_human] = lambda: TRIAGER
    [kept] = client.get("/api/intake/pr_1/inbox").json()["requests"]
    assert kept["request"]["view"]["title"] == "Kept"
    [project] = client.get("/api/intake").json()["projects"]
    assert not project["active"] and project["pages"] == ["inbox"]
    assert (
        not any(project[k] for k in project if k.startswith("can")) and not project["destinations"]
    )
    with write_tx(app.db) as tx:  # every role, so only the switch refuses
        change_roles(tx, TRIAGER.id, *OTHER_ROLES)
        change_roles(tx, SECOND.id, "project_admin")
    before = app.db.query_one("SELECT count(*) AS n FROM p_intake_history")
    for (method, path), (body, _needs) in ROADS.items():
        if path.endswith(("/erase", "/remove")):
            continue  # what is kept can still be erased: at the end
        where = (ROOT + path).format(project_id=PROJECT, request_id="r1")
        assert client.request(method, where, json=body).status_code == 404, path
    assert app.db.query_one("SELECT count(*) AS n FROM p_intake_history") == before
    web.dependency_overrides[require_human] = lambda: SECOND
    [read] = client.get("/api/intake/pr_1/inbox").json()["requests"]
    assert kept.pop("erase") is None and read.pop("erase")["revision"] == 1
    # The project admin reads the words, and no more than while Intake is on
    assert read == kept | {"eraseOnly": True, "leadState": None}
    gone = client.post("/api/intake/pr_1/requests/r1/erase", json={"revision": 1})
    assert gone.status_code == 204, gone.text
    for other in (REQUESTER, replace(TRIAGER, restricted=True), OTHER, ADMIN):
        web.dependency_overrides[require_human] = lambda who=other: who
        assert client.get("/api/intake/pr_1/inbox").status_code == 404
        assert (
            client.get("/api/intake/pr_1/inbox").json()
            == client.get("/api/intake/pr_none/inbox").json()
        )
        assert client.get("/api/intake").json()["projects"] == []


def test_through_the_routes_a_restricted_person_gets_one_answer_to_every_refusal(
    app: AppState,
) -> None:
    """No project, archived, off, not approved, no role, or somebody else's request: the same
    status and the same text, on each road they reach."""
    host, request = mount(app, intake_package.validate, ours=intake_package.MANIFEST)
    with write_tx(app.db, app.bus) as tx:
        Intake(tx, OTHER, PROJECT, host).submit("r1", "Theirs", "Text")
        Intake(tx, REQUESTER, PROJECT, host).submit("r2", "Mine", "Text")
    web = FastAPI()
    web.state.chl = app
    install_error_handlers(web)
    web.include_router(application_routes(host))
    web.dependency_overrides[require_human] = lambda: REQUESTER
    client = TestClient(web, raise_server_exceptions=False)
    reply = {"revision": 1, "body": "B"}

    def answers(project: str = PROJECT, own: str = "r2") -> set[tuple[int, str]]:
        root = f"/api/intake/{project}/requests"
        sent = (
            client.get(root),
            client.post(root, json={"title": "T", "body": "B"}),
            client.post(f"{root}/{own}/reply", json=reply),
        )
        return {(r.status_code, r.text) for r in sent}

    one = answers("pr_none")
    assert len(one) == 1 and next(iter(one))[0] == 404
    for theirs in ("r1", "r-none"):  # somebody else's, and none at all
        r = client.post(f"/api/intake/{PROJECT}/requests/{theirs}/reply", json=reply)
        assert {(r.status_code, r.text)} == one
    with write_tx(app.db) as tx:
        change_roles(tx, REQUESTER.id)
    assert answers() == one
    with write_tx(app.db) as tx:
        change_roles(tx, REQUESTER.id, "intake")
    assert client.get(f"/api/intake/{PROJECT}/requests").status_code == 200
    plugin_receipts.record(app, ADMIN, request, decision="withdraw", expected_revision=2)
    assert answers() == one
    _switch(app, "plugins", False, 1, ADMIN, plugin="intake")
    assert answers() == one
    with write_tx(app.db) as tx:
        tx.execute("UPDATE projects SET archived_at='t' WHERE id='pr_1'")
    assert answers() == one


def test_people_with_the_role_have_their_own_requests_and_nobody_elses(app: AppState) -> None:
    host, _ = mount(app, intake_package.validate, ours=intake_package.MANIFEST)
    with write_tx(app.db, app.bus) as tx:
        change_roles(tx, TRIAGER.id, "intake")
        change_roles(tx, ADMIN.id, "intake")
        member, admin = (Intake(tx, who, PROJECT, host) for who in (TRIAGER, ADMIN))
        member.submit("r1", "Mine", "Text")
        admin.submit("r2", "Theirs", "Text")
        assert [r.request_id for r in member.own()] == ["r1"]
        assert [r.request_id for r in admin.own()] == ["r2"]
        assert member.reply_to("r1", 1, "More") == admin.reply_to("r2", 1, "More") == 2
        for actor in (TRIAGER, ADMIN):
            [project] = directory(tx, actor, host).projects
            assert "requests" in project.pages and project.can_reply
    refused = []
    for call in (Intake.requester, lambda s, r: s.reply_to(r, 1, "More")):
        for who, request in (
            (TRIAGER, "r2"),
            (ADMIN, "r1"),
            (TRIAGER, "r-none"),
            (ADMIN, "r-none"),
        ):
            with pytest.raises(ApiError) as answer, write_tx(app.db, app.bus) as tx:
                call(Intake(tx, who, PROJECT, host), request)
            refused.append((answer.value.status, answer.value.message))
    assert len(set(refused)) == 1


def test_a_person_starts_a_limited_number_of_previews_an_hour(app: AppState) -> None:
    host, _ = mount(app, intake_package.validate, ours=intake_package.MANIFEST)
    web = FastAPI()
    web.state.chl = app
    install_error_handlers(web)
    web.include_router(application_routes(host))
    web.dependency_overrides[require_human] = lambda: ADMIN
    client = TestClient(web, raise_server_exceptions=False)
    body = {"revision": 0, "text": "Rules", "example": "copy"}
    sent = [
        client.post("/api/intake/pr_1/prompts/preview", json=body).status_code for _ in range(21)
    ]
    assert 429 not in sent[:20] and sent[20] == 429


@pytest.mark.parametrize("answer", ["classes", "ask", "escalate"])
def test_the_roads_of_the_lead_refuse_everybody_else(app: AppState, answer: str) -> None:
    host, _ = mount(app, intake_package.validate, ours=intake_package.MANIFEST)
    with write_tx(app.db, app.bus) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Title", "Text")
    web = FastAPI()
    web.state.chl = app
    install_error_handlers(web)
    web.include_router(application_routes(host, desk=LeadDesk(LeadRuns(host))))
    web.dependency_overrides[write_boundary] = lambda: None  # judged in test_write_boundary.py
    client = TestClient(web, raise_server_exceptions=False)
    root = ROOT.format(project_id=PROJECT) + "/lead"
    body = {
        "result": answer,
        "question": "Which one?",
        "evidence": [{"name": "copy", "quote": "Text"}][: answer == "classes"],
    }

    def post(actor: Principal, path: str, *roles: str) -> Any:
        with write_tx(app.db) as tx:
            change_roles(tx, actor.id, *roles)
        web.dependency_overrides[require_agent] = lambda: actor
        return client.post(root + path, json=body if "runs" in path else None)

    every = ("lead_triage", *OTHER_ROLES)
    others = (LEAD, ()), (LEAD, OTHER_ROLES), (replace(LEAD, id="another"), ()), (ADMIN, every)
    for actor, roles in others:
        assert post(actor, "/next", *roles).status_code == 403
    run = post(LEAD, "/next", "lead_triage").json()["run"]["runId"]
    assert post(LEAD, f"/runs/{run}").status_code == 403  # the role went away meanwhile
    with write_tx(app.db) as tx:
        assert len(Intake(tx, TRIAGER, PROJECT, host).triage("r1").classes) == 0


def test_with_the_boundary_off_the_roads_of_the_lead_still_ask_for_the_lead(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page of the write boundary says so. `helper` is an agent with the very role of the lead
    here; only that it is not the project's lead refuses it. Intake needs the roles on, and then the
    boundary is on whatever its setting says: so it is taken away here."""
    host, _ = mount(app, intake_package.validate, ours=intake_package.MANIFEST)
    helper = replace(LEAD, id="helper")
    with write_tx(app.db, app.bus) as tx:
        for request in ("r1", "r2"):
            Intake(tx, REQUESTER, PROJECT, host).submit(request, "Title", "Text")
        tx.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " VALUES ('helper', 'agent', 'Helper', 't')"
        )
        tx.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('helper', 's', 'lead')"
        )
        for who in (LEAD, helper):
            change_roles(tx, who.id, "lead_triage")
    web = FastAPI()
    web.state.chl = app
    install_error_handlers(web)
    web.include_router(application_routes(host, desk=LeadDesk(LeadRuns(host))))
    client = TestClient(web, raise_server_exceptions=False)
    assert boundary._mode(app) == "on"
    monkeypatch.setattr(boundary, "_mode", lambda _: "off")

    def post(actor: Principal, path: str) -> tuple[int, Any]:
        for who in (require_agent, current_principal):
            web.dependency_overrides[who] = lambda: actor
        body = {"result": "escalate"} if "runs" in path else None
        got = client.post(ROOT.format(project_id=PROJECT) + "/lead" + path, json=body)
        return got.status_code, got.json()

    not_the_lead = {"code": "forbidden", "message": "Current project lead required", "detail": None}
    assert post(helper, "/next") == (403, {"error": not_the_lead})
    first, second = (post(LEAD, "/next")[1]["run"]["runId"] for _ in range(2))
    # Somebody else's run is no run of theirs; the same answer of the lead is saved.
    status, said = post(helper, f"/runs/{first}")
    assert (status, said["error"]["code"]) == (409, "conflict")
    assert post(LEAD, f"/runs/{first}") == (200, {"saved": True})
    with write_tx(app.db) as tx:  # whoever holds a run and is the lead no more
        tx.execute("UPDATE projects SET lead_id = 'helper' WHERE id = ?", (PROJECT,))
    assert post(LEAD, f"/runs/{second}") == (403, {"error": not_the_lead})
    assert post(LEAD, "/next") == (403, {"error": not_the_lead})
    assert post(helper, "/next")[0] == 200
