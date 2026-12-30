"""CL-315: the membership rule, in memory through the real app and routers.

A hit outside both legs of the rule (member or project lead; the operator flag; the assignee on its ticket; a
mention or a wait on the ticket for a comment) is a record row, and in `log` (the default) the request goes on; in `on`
it is refused: with the reason for an agent that can read the target, else with the 404 of a missing one. One test per road family; the cap; the modes; a system write never meets
the predicate."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth import write_boundary, write_boundary_record
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from roles_stand import roles_off, roles_off_during

CONFIG = Path(__file__).resolve().parents[3] / "config"
PERSON = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


def agent(name: str, **kw: Any) -> Principal:
    return Principal(id=name, kind="agent", display_name=name, via="key", agent_role="lead", **kw)


LOOP_LEAD = agent("loop-lead")  # the lead of crewhub-loops: passes by the lead leg
REACH_LEAD = agent("reach-lead")  # leads acme-reach: a non-member of crewhub-loops
OPERATOR = agent("triage-lead", operator=True)


def make_client(tmp: Path) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost", headers={"origin": settings.public_url}) as c:
        yield c


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    yield from make_client(tmp_path_factory.mktemp("wb"))


@pytest.fixture
def own_client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """An app of its own (own database, own record file, own recorder and queue) for a test whose count must be its alone."""
    yield from make_client(tmp_path_factory.mktemp("wb-own"))


@pytest.fixture
def without_roles(client: TestClient) -> Iterator[None]:
    """For a test of the boundary's OWN setting, that asks for this by name: while the project roles are on, the boundary is on whatever that setting says."""
    with roles_off_during(client.app.state.chl.db):  # type: ignore[attr-defined]
        yield


REASON = {
    "error": {
        "code": "not_a_member",
        "message": "You can read this, but you cannot make this change: you are not a member of the"
        " project crewhub-loops. Ask its lead to do it. Only the owner of crewhub can make you a"
        " member.",
        "detail": None,
    }
}


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def rows(client: TestClient) -> list[dict[str, Any]]:
    """The hits, oldest first, from the record's own file (after the worker handled the queue)."""
    import sqlite3

    state = client.app.state.chl  # type: ignore[attr-defined]
    recorder = write_boundary.recorder_of(state)
    assert recorder is not None
    recorder.wait_idle()
    path = state.settings.state_dir / "write-boundary.db"
    if not path.is_file():
        return []
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        found = conn.execute(
            "SELECT actor, project, road, leg, note FROM hits ORDER BY id"
        ).fetchall()
    except sqlite3.OperationalError:  # the worker has not made the file's tables yet
        found = []
    finally:
        conn.close()
    return [
        {
            "actor_id": r["actor"],
            "target_id": r["project"],
            "road": r["road"],
            "leg": r["leg"],
            "note": r["note"],
        }
        for r in found
    ]


def clear(client: TestClient) -> None:
    pass  # the audit table is append-only: tests compare by length before and after


def patch(client: TestClient, key: str, **fields: Any) -> Any:
    version = client.get(f"/api/tickets/{key}").json()["ticket"]["version"]
    return client.patch(f"/api/tickets/{key}", json={"version": version, **fields})


def new_ticket(client: TestClient, who: Principal, **extra: Any) -> str:
    as_(client, who)
    made = client.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "Boundary", **extra}
    )
    assert made.status_code == 201, made.text
    return str(made.json()["ticket"]["key"])


@pytest.mark.usefixtures("without_roles")
def test_the_lead_and_the_operator_pass_and_a_non_member_is_recorded_and_not_refused(
    client: TestClient,
) -> None:
    before = len(rows(client))
    key = new_ticket(client, LOOP_LEAD)  # lead leg
    new_ticket(client, OPERATOR)  # the operator flag
    assert len(rows(client)) == before
    key2 = new_ticket(client, REACH_LEAD)  # create family: not refused (record-only), recorded
    assert key2 != key
    hit = rows(client)[-1]
    assert (hit["actor_id"], hit["target_id"], hit["road"], hit["leg"]) == (
        "reach-lead",
        "crewhub-loops",
        "/api/tickets",
        "no_standing",
    )


@pytest.mark.usefixtures("without_roles")
def test_patch_move_and_the_assignee_standing(client: TestClient) -> None:
    key = new_ticket(client, LOOP_LEAD)
    before = len(rows(client))
    as_(client, REACH_LEAD)
    assert patch(client, key, priority="high").status_code == 200
    version = client.get(f"/api/tickets/{key}").json()["ticket"]["version"]
    moved = client.post(
        f"/api/tickets/{key}/move", json={"status": "planned", "afterId": None, "version": version}
    )
    assert moved.status_code in (200, 409), moved.text  # judged by its own rules, never by this
    roads = [r["road"] for r in rows(client)[before:]]
    assert roads[:2] == ["/api/tickets/{ref}", "/api/tickets/{ref}/move"]
    as_(client, LOOP_LEAD)  # give it to reach-lead: the assignee may write on THAT ticket
    assert patch(client, key, assigneeId="reach-lead").status_code == 200
    after = len(rows(client))
    as_(client, REACH_LEAD)
    assert patch(client, key, title="Mine").status_code == 200
    assert len(rows(client)) == after  # the assignee standing: nothing recorded


def test_a_mention_is_comment_only_and_a_member_passes(client: TestClient) -> None:
    key = new_ticket(client, LOOP_LEAD)
    as_(client, LOOP_LEAD)
    posted = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "ping @reach-lead"})
    assert posted.status_code == 201, posted.text
    before = len(rows(client))
    as_(client, REACH_LEAD)
    answer = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "answer"})
    assert answer.status_code == 201, answer.text
    assert len(rows(client)) == before  # the mention standing: a comment is fine
    patch(client, key, priority="high")
    last = rows(client)[-1]
    # a mention is a comment-only standing: on any other road the answer is known without reading
    assert (last["road"], last["leg"]) == ("/api/tickets/{ref}", "no_standing")
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:  # a membership row is the first leg
        conn.execute(
            "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
            f" SELECT 'reach-lead', id, '{OWNER_ID}', '2026-10-10T00:00:00Z' FROM projects"
            " WHERE slug = 'crewhub-loops'"
        )
    count = len(rows(client))
    patch(client, key, priority="low")
    assert len(rows(client)) == count
    with state.db.write() as conn:
        conn.execute("DELETE FROM agent_projects WHERE agent_id = 'reach-lead'")


def test_progress_and_withdraw_are_judged_too(client: TestClient) -> None:
    key = new_ticket(client, LOOP_LEAD)
    before = len(rows(client))
    as_(client, REACH_LEAD)
    client.post(f"/api/tickets/{key}/progress", json={"text": "working"})
    client.post(f"/api/tickets/{key}/withdraw", json={})
    roads = {r["road"] for r in rows(client)[before:]}
    assert roads == {"/api/tickets/{ref}/progress", "/api/tickets/{ref}/withdraw"}


@pytest.mark.usefixtures("without_roles")
def test_the_mode_off_records_nothing_and_on_refuses(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = new_ticket(client, LOOP_LEAD)
    as_(client, PERSON)
    state = client.app.state.chl  # type: ignore[attr-defined]
    got = client.get("/api/features/global/agent_write_boundary").json()["feature"]
    assert got["value"] == "log"  # the default
    revision = got["revision"]
    off = client.put(
        "/api/features/global/agent_write_boundary", json={"value": "off", "revision": revision}
    )
    assert off.status_code == 200, off.text
    before = len(rows(client))
    as_(client, REACH_LEAD)
    patch(client, key, title="silent")
    assert len(rows(client)) == before
    as_(client, PERSON)
    shown = client.post("/api/write-boundary/before-on").json()
    on = client.put(
        "/api/features/global/agent_write_boundary",
        json={
            "value": "on",
            "revision": off.json()["feature"]["revision"],
            "list": {"since": shown["since"], "mark": shown["mark"]},
        },
    )
    assert on.status_code == 200, on.text  # the owner may set it (CL-315 slice 2)
    # `on`: a non-member that can read the ticket is told why, and the refusal is recorded
    as_(client, REACH_LEAD)
    version = client.get(f"/api/tickets/{key}").json()["ticket"]["version"]
    refused = client.patch(f"/api/tickets/{key}", json={"version": version, "title": "refused"})
    assert (refused.status_code, refused.json()) == (404, REASON)
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "refused"})
    assert (made.status_code, made.json()) == (404, REASON)
    comment = client.post(f"/api/tickets/{key}/comments", json={"body": "hello"})
    assert (comment.status_code, comment.json()) == (404, REASON)
    assert (
        client.get(f"/api/tickets/{key}").json()["ticket"]["title"] == "Boundary"
    )  # nothing written
    assert rows(client)[-1]["leg"] == "no_standing" and len(rows(client)) == before + 3
    # before validation and rights: an empty patch is refused for the same reason
    empty = client.patch(f"/api/tickets/{key}", json={})
    assert (empty.status_code, empty.json()) == (404, REASON)
    gone = client.patch("/api/tickets/CL-99999", json={})
    assert gone.status_code == 404 and gone.json()["error"]["message"] == "Ticket not found"
    rel = client.delete("/api/releases/rel_missing")
    assert rel.status_code == 404 and rel.json()["error"]["message"] == "Release not found"
    # a SECOND ticket named by a body or a path is judged too: reach-lead leads acme-reach and blocks crewhub-loops' ticket from its own
    own = client.post("/api/tickets", json={"project": "acme-reach", "title": "Mine"})
    assert own.status_code == 201, own.text
    mine = own.json()["ticket"]["key"]
    blocked = client.post(f"/api/tickets/{mine}/blockers", json={"by": key})
    missing_by = client.post(f"/api/tickets/{mine}/blockers", json={"by": "CL-99999"})
    assert (blocked.status_code, blocked.json()) == (404, REASON)
    assert missing_by.status_code == 404 and missing_by.json() == gone.json()
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["blocking"] == []  # no half write
    as_(
        client, OPERATOR
    )  # the operator may make the relation; reach-lead may not undo it from its side
    assert client.post(f"/api/tickets/{mine}/blockers", json={"by": key}).status_code == 201
    as_(client, REACH_LEAD)
    undo = client.delete(f"/api/tickets/{mine}/blockers/{key}")
    assert undo.status_code == 404 and undo.json() == blocked.json()
    assert [b["key"] for b in client.get(f"/api/tickets/{mine}").json()["ticket"]["blockedBy"]] == [
        key
    ]
    # an unreadable mode and a judge that fails are refused, never let through
    from crewhub_loops.domain import features

    real = features.global_feature_mode
    as_(client, REACH_LEAD)
    monkeypatch.setattr(
        write_boundary, "_mode", lambda state: (_ for _ in ()).throw(RuntimeError("x"))
    )
    down = patch(client, key, priority="low")
    assert down.status_code == 503 and down.json()["error"]["code"] == "unavailable"
    monkeypatch.undo()
    assert features.global_feature_mode is real
    # the legs that pass in `log` pass in `on`: the lead, the operator
    key2 = new_ticket(client, LOOP_LEAD)
    new_ticket(client, OPERATOR)
    as_(client, LOOP_LEAD)
    assert patch(client, key2, title="fine").status_code == 200
    as_(client, PERSON)  # a person is never judged
    assert client.get(f"/api/tickets/{key}").status_code == 200
    again = client.put(
        "/api/features/global/agent_write_boundary",
        json={"value": "log", "revision": on.json()["feature"]["revision"]},
    )
    assert again.status_code == 200
    assert state is not None


def _targets(client: TestClient) -> dict[str, tuple[str, str, dict[str, Any], str]]:
    """Per way a write names its target: the call, and the same call for a thing that is not there."""
    key = new_ticket(client, LOOP_LEAD)
    posted = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "first"})
    comment = posted.json()["comment"]["id"]
    return {
        "ticket": ("PATCH", f"/api/tickets/{key}", {"version": 1, "title": "x"}, "/api/tickets/CL-99999"),
        "comment": ("PATCH", f"/api/comments/{comment}", {"bodyMarkdown": "x"}, "/api/comments/cm_none"),
        "project": ("POST", "/api/projects/crewhub-loops/reports", {"title": "x"}, "/api/projects/none/reports"),
    }  # fmt: skip


def _answer(response: Any) -> tuple[Any, ...]:
    """Everything that tells one answer from another, but what differs for every request."""
    own = {"date", "x-request-id"}
    headers = sorted((k, v) for k, v in response.headers.items() if k not in own)
    return response.status_code, response.content, headers


def test_who_cannot_read_the_target_gets_the_very_answer_of_a_thing_that_is_not_there(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both laid side by side: status, body and headers. The caller is a key whose reading is limited to its
    own projects; such a key is refused every write before this, so the boundary alone is asked here."""
    targets = _targets(client)
    monkeypatch.setattr(write_boundary, "_mode", lambda state: "on")
    limited = agent("reach-lead", reader=True)
    for name, (method, path, body, nowhere) in targets.items():
        as_(client, REACH_LEAD)
        told = client.request(method, path, json=body)
        assert (told.status_code, told.json()) == (404, REASON), name
        as_(client, limited)
        refused, missing = (client.request(method, p, json=body) for p in (path, nowhere))
        assert missing.status_code == 404, name
        assert _answer(refused) == _answer(missing), name
    made, missing = (
        client.post("/api/tickets", json={"project": p, "title": "x"})
        for p in ("crewhub-loops", "none")
    )
    assert missing.status_code == 404 and _answer(made) == _answer(missing)


def test_a_road_that_names_the_project_by_its_id_answers_the_same_way(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lead's road of Intake, whose routes a plugin mounts: the dependency itself is asked."""
    from types import SimpleNamespace

    from starlette.requests import Request

    from crewhub_loops.api.errors import ApiError

    monkeypatch.setattr(write_boundary, "_mode", lambda state: "on")
    assert isinstance(client.app, FastAPI)
    found = client.app.state.chl.db.query_one(
        "SELECT id FROM projects WHERE slug = 'crewhub-loops'"
    )

    def said(who: Principal, project_id: str) -> tuple[Any, ...]:
        scope = {
            "type": "http",
            "method": "POST",
            "path": f"/api/intake/{project_id}/lead/next",
            "headers": [],
            "app": client.app,
            "route": SimpleNamespace(path="/api/intake/{project_id}/lead/next"),
            "path_params": {"project_id": project_id},
        }
        with pytest.raises(ApiError) as refused:
            write_boundary.write_boundary(Request(scope), who)
        e = refused.value
        return e.status, e.code, e.message, e.detail, e.headers

    reason = REASON["error"]
    told = (404, reason["code"], reason["message"], None, None)
    assert said(REACH_LEAD, found["id"]) == told
    limited = agent("reach-lead", reader=True)
    missing = said(limited, "pr_none")
    assert missing == (404, "not_found", "Project not found", None, None)
    assert said(limited, found["id"]) == missing


def test_a_link_from_an_own_ticket_names_the_project_of_the_other_one(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = new_ticket(client, LOOP_LEAD)
    as_(client, REACH_LEAD)
    own = client.post("/api/tickets", json={"project": "acme-reach", "title": "Mine"})
    blockers = f"/api/tickets/{own.json()['ticket']['key']}/blockers"
    monkeypatch.setattr(write_boundary, "_mode", lambda state: "on")
    told = client.post(blockers, json={"by": other})
    assert (told.status_code, told.json()) == (404, REASON)  # its own project is acme-reach
    undo = client.delete(f"{blockers}/{other}")
    assert (undo.status_code, undo.json()) == (404, REASON)
    as_(client, agent("reach-lead", reader=True))  # it cannot read the other ticket
    refused = client.post(blockers, json={"by": other})
    missing = client.post(blockers, json={"by": "CL-99999"})
    assert missing.status_code == 404 and _answer(refused) == _answer(missing)
    assert b"crewhub-loops" not in refused.content
    undo, missing = (client.delete(f"{blockers}/{key}") for key in (other, "CL-99999"))
    assert missing.status_code == 404 and _answer(undo) == _answer(missing)


def test_the_reason_goes_by_the_read_of_that_moment(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the read itself refuses, and any fault in the question, gives the old answer."""
    from crewhub_loops.api import ordinary_read, serializers

    targets = _targets(client)
    monkeypatch.setattr(write_boundary, "_mode", lambda state: "on")
    as_(client, REACH_LEAD)
    method, path, body, nowhere = targets["ticket"]
    missing = _answer(client.request(method, nowhere, json=body))

    def of_outside(*args: Any) -> Any:
        return real(*args).model_copy(update={"from_outside": True})

    real = serializers.ticket_detail
    monkeypatch.setattr(serializers, "ticket_detail", of_outside)  # a text from outside
    assert _answer(client.request(method, path, json=body)) == missing  # an older program
    shows = client.request(method, path, json=body, headers={"Crewhub-Shows-Outside": "1"})
    assert shows.json() == REASON
    monkeypatch.setattr(serializers, "ticket_detail", real)

    monkeypatch.setattr(ordinary_read, "current_principal", lambda request: 1 / 0)
    assert _answer(client.request(method, path, json=body)) == missing
    monkeypatch.undo()
    monkeypatch.setattr(write_boundary, "_mode", lambda state: "on")

    method, path, body, nowhere = targets["comment"]
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.request(method, path, json=body).json() == REASON
    with state.db.write() as conn:
        conn.execute(
            "UPDATE comments SET deleted_at = '2026-10-10T00:00:00Z' WHERE id = ?",
            (path.rsplit("/", 1)[1],),
        )
    missing = _answer(client.request(method, nowhere, json=body))
    assert _answer(client.request(method, path, json=body)) == missing


def test_a_file_from_outside_at_a_comment_gives_no_reason_to_an_older_program(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same as the real read of the comments, which refuses such an answer whole."""
    from crewhub_loops.domain import outside

    method, path, body, nowhere = _targets(client)["comment"]
    comment = path.rsplit("/", 1)[1]
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:
        conn.execute(
            "INSERT INTO attachments (id, ticket_id, comment_id, uploader_id, filename, mime, size,"
            " sha256, storage_key, created_at) SELECT 'at_out', ticket_id, id, author_id, 'w.txt',"
            " 'text/plain', 1, 'x', 'at_out', created_at FROM comments WHERE id = ?",
            (comment,),
        )
        ticket = conn.execute("SELECT ticket_id FROM comments WHERE id = ?", (comment,)).fetchone()
    monkeypatch.setattr(  # only the file is from outside, not the words
        outside, "written", lambda reader, rows: {"at_out"} & {str(r[0]) for r in rows}
    )
    monkeypatch.setattr(write_boundary, "_mode", lambda state: "on")
    as_(client, REACH_LEAD)
    read = f"/api/tickets/{ticket[0]}/comments"
    shows = {"Crewhub-Shows-Outside": "1"}
    assert client.get(read).json()["error"]["code"] == "client_too_old"
    missing = _answer(client.request(method, nowhere, json=body))
    assert _answer(client.request(method, path, json=body)) == missing
    assert client.get(read, headers=shows).status_code == 200
    assert client.request(method, path, json=body, headers=shows).json() == REASON


def test_a_milestone_or_release_that_is_switched_off_gives_no_reason(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.domain import milestones, releases

    monkeypatch.setattr(write_boundary, "_mode", lambda state: "on")
    row = {"id": "x", "project_id": client.app.state.chl.db.query_one(  # type: ignore[attr-defined]
        "SELECT id FROM projects WHERE slug = 'crewhub-loops'")["id"]}  # fmt: skip
    as_(client, REACH_LEAD)
    for module, get, active, method, path, noun in (
        (milestones, "get_milestone", "get_active_milestone", "POST", "/api/milestones/ms_1/attach", "Milestone"),
        (releases, "get_release", "get_active_release", "DELETE", "/api/releases/rel_1", "Release"),
    ):  # fmt: skip
        monkeypatch.setattr(module, get, lambda reader, ref: row)
        monkeypatch.setattr(module, active, lambda reader, ref: row)
        assert client.request(method, path, json={}).json() == REASON

        def off(reader: Any, ref: str) -> Any:
            raise ApiError("feature_off", "off")

        monkeypatch.setattr(module, active, off)
        said = client.request(method, path, json={}).json()["error"]
        assert (said["code"], said["message"]) == ("not_found", f"{noun} not found")


def test_the_question_asks_a_road_that_is_there_for_every_way_to_name_a_target(
    client: TestClient,
) -> None:
    from crewhub_loops.api.ordinary_read import NEVER_SAID, READS
    from crewhub_loops.api.security import iter_api_routes

    assert isinstance(client.app, FastAPI)
    mounted = {r.path for r in iter_api_routes(client.app) if "GET" in (r.methods or set())}
    assert not NEVER_SAID & set(READS)
    asked = set(READS) | NEVER_SAID
    assert asked == {how for _, how in write_boundary.COVERED} == set(write_boundary._MISSING)
    assert set(READS.values()) <= mounted


def test_while_it_is_on_the_owner_sees_what_it_refused_and_only_that(
    own_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = own_client
    roles_off(client.app.state.chl.db)  # type: ignore[attr-defined]

    def shown() -> dict[str, Any]:
        rows(client)  # the worker handled the queue
        as_(client, PERSON)
        got = client.post("/api/write-boundary/before-on")
        assert got.status_code == 200, got.text
        body: dict[str, Any] = got.json()
        return body

    def put(value: str, **more: Any) -> None:
        flag = "/api/features/global/agent_write_boundary"
        revision = client.get(flag).json()["feature"]["revision"]
        saved = client.put(flag, json={"value": value, "revision": revision, **more})
        assert saved.status_code == 200, saved.text

    key = new_ticket(client, LOOP_LEAD)
    as_(client, REACH_LEAD)
    assert patch(client, key, priority="high").status_code == 200  # in `log`: not refused
    before = shown()
    assert before["refused"] is None
    put("on", list={"since": before["since"], "mark": before["mark"]})
    assert shown()["refused"]["rows"] == []
    as_(client, REACH_LEAD)
    assert patch(client, key, priority="low").status_code == 404
    assert client.post(f"/api/tickets/{key}/progress", json={"text": "x"}).status_code == 404
    state = client.app.state.chl  # type: ignore[attr-defined]
    recorder = write_boundary.recorder_of(state)
    assert recorder is not None
    recorder.submit(write_boundary_record.Hit("gone", "nowhere", "POST", "/api/tickets", "x"))
    after = shown()
    got = [
        (r["agentId"], r["projectSlug"], r["refusals"], r["canJoin"])
        for r in after["refused"]["rows"]
    ]
    assert got == [("reach-lead", "crewhub-loops", 2, True), ("gone", "nowhere", 1, False)]
    assert (after["refused"]["complete"], after["refused"]["more"]) == (True, 0)
    assert after["mark"] == before["mark"]  # it is no part of what On is bound to
    other = Principal("boss", "user", "Boss", "session", role="admin")
    for who in (other, OPERATOR, REACH_LEAD):  # who may not see the list sees no refusals
        as_(client, who)
        assert client.post("/api/write-boundary/before-on").status_code == 403
    monkeypatch.setattr(
        write_boundary_record,
        "read_record",
        lambda path, since: {"rows": [], "cappedHits": 0, "readFailed": True},
    )
    unread = shown()  # the list itself still comes, and says that the refusals can be incomplete
    assert unread["rows"] == after["rows"] and unread["refused"]["complete"] is False
    put("log")
    assert shown()["refused"] is None


@pytest.mark.parametrize("mode", ["log", "on"])
def test_an_admin_sees_who_was_refused_in_threads_and_no_word_of_the_thread(
    own_client: TestClient, caplog: pytest.LogCaptureFixture, mode: str
) -> None:
    """CL-969: whoever is refused hears no reason. The record of 30 days, and while it is on the
    owner's list, have the refusal as of every other road."""
    client, here = own_client, "/api/projects/crewhub-loops/threads"
    words = ["A secret name", "A secret word", "Another name", "Another word"]
    as_(client, PERSON)
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_plugins SELECT id, 'threads', 1, 1, 't', ? FROM projects",
            (PERSON.id,),
        )
        conn.execute("DELETE FROM global_features WHERE key = 'agent_write_boundary'")
        conn.execute(
            "INSERT INTO global_features (key, value, updated_at, updated_by)"
            " VALUES ('agent_write_boundary', ?, ?, ?)",
            (f'"{mode}"', now_iso(), PERSON.id),
        )
    first = {"title": words[0], "spoken": words[1], "clientId": "a"}
    made = client.post(here, json=first)
    assert made.status_code == 201, made.text
    at = f"/api/threads/{made.json()['thread']['id']}"
    caplog.set_level("INFO")
    as_(client, REACH_LEAD)
    for road, body in (
        (here, {"title": words[2], "spoken": words[3], "clientId": "b"}),
        (f"{at}/messages", {"spoken": words[3], "clientId": "c"}),
        (f"{at}/read", {"readFrom": 1, "readTo": 1}),
    ):
        assert client.post(road, json=body).json()["error"]["code"] == "not_found"
    assert [(r["actor_id"], r["target_id"], r["road"]) for r in rows(client)] == [
        ("reach-lead", "crewhub-loops", "/api/projects/{slug}/threads"),
        ("reach-lead", "crewhub-loops", "/api/threads/{thread_id}/messages"),
        ("reach-lead", "crewhub-loops", "/api/threads/{thread_id}/read"),
    ]
    as_(client, OPERATOR)
    record = client.get("/api/write-boundary/record?days=30")
    as_(client, PERSON)
    listed = client.post("/api/write-boundary/before-on")
    if mode == "on":
        [row] = listed.json()["refused"]["rows"]
        assert (row["agentId"], row["projectSlug"], row["refusals"]) == (
            "reach-lead",
            "crewhub-loops",
            3,
        )
    assert "reach-lead" in record.text
    for text in (record.text, listed.text, caplog.text, str(rows(client))):
        assert not [word for word in words if word in text]


def test_the_cap_writes_a_marker_then_counts_in_the_period(
    own_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = own_client  # no other test's hit, queued or written, can reach this recorder
    monkeypatch.setattr(write_boundary_record, "CAP_PER_ACTOR_HOUR", 3)
    fixed = now_iso()  # the recorder's clock stands still: six hits never cross an hour boundary
    monkeypatch.setattr("crewhub_loops.timeutil.now_iso", lambda: fixed)
    ghost = agent("ops-lead")  # another non-member with a fresh hour
    key = new_ticket(client, LOOP_LEAD)
    as_(client, ghost)
    for n in range(6):
        patch(client, key, title=f"hit {n}")
    mine = [r for r in rows(client) if r["actor_id"] == "ops-lead"]
    assert [r["leg"] for r in mine] == ["no_standing"] * 3  # then only a count
    as_(client, OPERATOR)
    today = client.get("/api/write-boundary/record?days=1").json()
    assert today["cappedHits"] == 3  # six hits: three rows, three counted
    assert today["recorder"]["state"] == "ok" and today["recorder"]["workerAlive"]


@pytest.mark.usefixtures("without_roles")
def test_the_list_for_the_lead_and_who_may_read_it(client: TestClient) -> None:
    import time

    as_(client, REACH_LEAD)
    assert client.get("/api/write-boundary/record").status_code == 403
    new_ticket(
        client, REACH_LEAD
    )  # this test makes its own hit: it never leans on an earlier test's rows
    as_(client, OPERATOR)
    # CL-389: wait for the END STATE (the row is in the list), not for the queue to look idle: the
    # worker writes in its own thread and `wait_idle` gives up silently after 5 s on a loaded host.
    # The deadline below only keeps a broken worker from hanging the run; it is never what the test waits for.
    deadline = time.monotonic() + 60
    while True:
        listed = client.get("/api/write-boundary/record?days=1")
        assert listed.status_code == 200, listed.text
        data = listed.json()
        if any(r["actor"] == "reach-lead" and r["road"] == "/api/tickets" for r in data["rows"]):
            break
        assert time.monotonic() < deadline, f"the hit never reached the list: {data}"
        time.sleep(0.02)
    assert data["mode"] == "log" and data["capPerActorHour"] == 100


def test_the_list_says_how_far_back_it_really_looks(client: TestClient) -> None:
    from crewhub_loops.timeutil import iso_after

    as_(client, OPERATOR)
    for asked, back in ((90, 30), (30, 30), (7, 7)):
        data = client.get(f"/api/write-boundary/record?days={asked}").json()
        assert data["days"] == back
        assert iso_after(-back * 86400 - 60) < data["since"] <= iso_after(-back * 86400)


@pytest.mark.usefixtures("without_roles")
def test_a_system_write_never_meets_the_predicate(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.domain import comments as comments_service
    from crewhub_loops.domain import watchdog
    from crewhub_loops.domain.tx import write_tx
    from crewhub_loops.timeutil import utcnow

    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("a system write reached the membership predicate")

    monkeypatch.setattr(write_boundary, "judge", boom)
    monkeypatch.setattr(write_boundary.Recorder, "submit", boom)
    key = new_ticket(client, LOOP_LEAD)
    state = client.app.state.chl  # type: ignore[attr-defined]
    ticket = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))
    before = len(rows(client))
    with write_tx(state.db, None) as tx:  # postman's system comment on a delivery outcome
        tx.execute(
            "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, reason, created_at,"
            " updated_at) VALUES ('dl_sys', 1, 'reach-lead', ?, 'new_ticket', '2026-10-10T00:00:00Z',"
            " '2026-10-10T00:00:00Z')",
            (ticket["id"],),
        )
        delivery = tx.query_one("SELECT * FROM deliveries WHERE id = 'dl_sys'")
        assert comments_service.add_system_comment(tx, delivery, "forwarded") is not None
    cfg = watchdog.WatchdogConfig.from_settings(state.settings)
    watchdog.tick(state.db, None, now=utcnow(), cfg=cfg)  # the watchdog's own write path
    assert len(rows(client)) == before


def test_the_record_never_touches_the_main_writer_lock(tmp_path: Path) -> None:
    import sqlite3
    from types import SimpleNamespace

    from starlette.requests import Request

    settings = Settings(
        state_dir=tmp_path,
        db_path=tmp_path / "wb.db",
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost", headers={"origin": settings.public_url}) as c:
        roles_off(app.state.chl.db)
        key = new_ticket(c, LOOP_LEAD)
        state = app.state.chl
        recorder = write_boundary.recorder_of(state)
        assert recorder is not None
        holder = sqlite3.connect(tmp_path / "wb.db", isolation_level=None)
        holder.execute(
            "BEGIN IMMEDIATE"
        )  # another connection holds the MAIN database's writer lock
        scope = {
            "type": "http",
            "method": "PATCH",
            "path": f"/api/tickets/{key}",
            "headers": [],
            "app": app,
            "route": SimpleNamespace(path="/api/tickets/{ref}"),
            "path_params": {"ref": key},
        }
        write_boundary.write_boundary(Request(scope), REACH_LEAD)
        # reads and an enqueue: no wait for any lock (the call returned while the main lock was held by someone else)
        recorder.wait_idle()
        # the record is its own file: it was written while the main lock was held by someone else
        assert recorder.health()["written"] == 1
        holder.execute("ROLLBACK")
        holder.close()
        assert [r["leg"] for r in rows(c)][-1] == "no_standing"


def test_a_record_file_that_cannot_be_opened_drops_counts_and_says_so(tmp_path: Path) -> None:
    broken = tmp_path / "write-boundary.db"
    broken.mkdir()  # a directory where the file should be
    recorder = write_boundary_record.Recorder(broken)
    hit = write_boundary_record.Hit(
        "reach-lead", "crewhub-loops", "PATCH", "/api/tickets/{ref}", "x"
    )
    recorder.submit(hit)  # not started: nothing is written, nothing waits, no thread is made
    assert recorder.health()["state"] == "not started" and recorder._thread is None
    recorder.start()
    recorder.submit(hit)
    recorder.wait_idle()
    health = recorder.health()
    recorder.stop()
    assert health["state"] == "failed" and health["droppedWriteFailed"] == 1


def test_a_bounded_mention_search_is_marked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(write_boundary, "MENTION_COMMENTS_WINDOW", 2)
    key = new_ticket(client, LOOP_LEAD)
    as_(client, LOOP_LEAD)
    for text in ("ping @reach-lead", "one", "two", "three"):
        assert (
            client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": text}).status_code
            == 201
        )
    before = len(rows(client))
    as_(client, REACH_LEAD)
    client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "answer"})
    hit = rows(client)[before:]
    assert [(h["leg"], h["note"]) for h in hit] == [("no_standing", "mention_search_bounded")]


@pytest.mark.usefixtures("without_roles")
def test_the_dependency_is_a_plain_def_and_a_failure_is_logged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import inspect

    from crewhub_loops.api.errors import ApiError

    assert not inspect.iscoroutinefunction(write_boundary.write_boundary)  # the threadpool
    key = new_ticket(client, LOOP_LEAD)

    def fails(*a: Any, **k: Any) -> Any:
        raise ApiError("conflict", "recording broke", status=409)

    monkeypatch.setattr(write_boundary, "_judge_and_submit", fails)
    as_(client, REACH_LEAD)
    with caplog.at_level("WARNING"):
        done = patch(client, key, priority="low")
    assert done.status_code == 200  # `log`: the request is not touched
    assert "could not judge" in caplog.text


def test_a_mention_in_the_ticket_body_is_standing_and_one_in_code_is_not(
    client: TestClient,
) -> None:
    as_(client, PERSON)
    made = client.post(
        "/api/tickets",
        json={
            "project": "crewhub-loops",
            "title": "Mentions",
            "bodyMarkdown": "ask @reach-lead about this, and `@ops-lead` in code",
        },
    )
    assert made.status_code == 201, made.text
    key = made.json()["ticket"]["key"]
    before = len(rows(client))
    as_(client, REACH_LEAD)
    assert (
        client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "ok"}).status_code == 201
    )
    as_(client, agent("ops-lead"))
    client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "me too"})
    new = rows(client)[before:]
    assert [(r["actor_id"], r["leg"]) for r in new] == [("ops-lead", "no_standing")]


def test_every_write_road_is_classified_and_no_exemption_is_stale(client: TestClient) -> None:
    problems, stale = write_boundary.route_problems(client.app)  # type: ignore[arg-type]
    assert problems == [] and stale == []


def test_a_lifespan_leaves_the_process_with_the_descriptors_it_had(tmp_path: Path) -> None:
    import os

    settings = Settings(
        state_dir=tmp_path,
        db_path=tmp_path / "fd.db",
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    before = len(os.listdir("/dev/fd"))
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost", headers={"origin": settings.public_url}) as c:
        key = new_ticket(c, LOOP_LEAD)
        as_(c, REACH_LEAD)
        patch(c, key, title="a hit, so the record file is in use")
        write_boundary.recorder_of(app.state.chl).wait_idle()
        during = len(os.listdir("/dev/fd"))
        assert (tmp_path / "write-boundary.db").is_file() and during > before
    for _ in range(20):  # a worker that lets go on its own is given a moment, never a long one
        if len(os.listdir("/dev/fd")) <= before:
            break
        import time

        time.sleep(0.05)
    assert len(os.listdir("/dev/fd")) <= before


def test_the_worker_opens_nothing_by_itself(tmp_path: Path) -> None:
    import os

    recorder = write_boundary_record.Recorder(tmp_path / "write-boundary.db")
    before = len(os.listdir("/dev/fd"))
    recorder.start()  # the file is opened HERE, before the worker thread runs
    opened = len(os.listdir("/dev/fd"))
    recorder.submit(
        write_boundary_record.Hit("reach-lead", "p", "PATCH", "/api/tickets/{ref}", "x")
    )
    recorder.wait_idle()
    assert len(os.listdir("/dev/fd")) == opened > before  # a hit opens no new descriptor
    recorder.stop()
    assert len(os.listdir("/dev/fd")) == before


def test_the_record_file_and_its_side_files_are_0600_and_a_wider_one_is_narrowed(
    tmp_path: Path,
) -> None:
    import os
    import stat

    path = tmp_path / "write-boundary.db"
    path.write_bytes(b"")  # an existing file with a wider mode
    path.chmod(0o644)
    recorder = write_boundary_record.Recorder(path)
    recorder.start()
    recorder.submit(
        write_boundary_record.Hit("reach-lead", "p", "PATCH", "/api/tickets/{ref}", "x")
    )
    recorder.wait_idle()
    modes = {
        name: stat.S_IMODE(os.stat(tmp_path / name).st_mode)
        for name in ("write-boundary.db", "write-boundary.db-wal", "write-boundary.db-shm")
    }
    recorder.stop()
    assert modes == {
        "write-boundary.db": 0o600,
        "write-boundary.db-wal": 0o600,
        "write-boundary.db-shm": 0o600,
    }


# -- an agent cannot give ITSELF standing on a ticket it has nothing to do with ---------------------


def comment(client: TestClient, who: Principal, key: str, text: str = "hello") -> int:
    as_(client, who)
    return client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": text}).status_code


def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(write_boundary, "_mode", lambda _state: "on")


@pytest.mark.usefixtures("without_roles")
def test_an_agents_own_mention_in_a_comment_gives_it_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = new_ticket(client, LOOP_LEAD)
    assert comment(client, REACH_LEAD, key, "I am @reach-lead") == 201  # `log`: it goes through
    before = len(rows(client))
    assert comment(client, REACH_LEAD, key) == 201
    assert [r["leg"] for r in rows(client)[before:]] == ["no_standing"]  # and it is on the list
    on(monkeypatch)
    assert comment(client, REACH_LEAD, key) == 404
    assert comment(client, LOOP_LEAD, key, "what do you say, @reach-lead?") == 201
    assert comment(client, REACH_LEAD, key) == 201  # somebody else asked it


def test_an_agents_own_comments_do_not_push_out_the_mention_by_somebody_else(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(write_boundary, "MENTION_COMMENTS_MAX", 2)
    key = new_ticket(client, LOOP_LEAD)
    assert comment(client, LOOP_LEAD, key, "please look, @reach-lead") == 201
    for _ in range(4):
        assert comment(client, REACH_LEAD, key, "from @reach-lead") == 201
    on(monkeypatch)
    assert comment(client, REACH_LEAD, key) == 201


def test_a_name_with_a_hyphen_or_code_behind_it_is_no_longer_name(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    on(monkeypatch)
    monkeypatch.setattr(write_boundary, "MENTION_COMMENTS_MAX", 1)
    # in plain text the second one is a longer name too: it is still read
    for real, longer in (("@reach-lead- please", 1), ("@reach-lead`x`", 0)):
        key = new_ticket(client, LOOP_LEAD)
        for text in (real, *["for @reach-lead-two"] * longer):
            assert comment(client, LOOP_LEAD, key, text) == 201
        assert comment(client, REACH_LEAD, key) == 201, real
    only = new_ticket(client, LOOP_LEAD)
    assert comment(client, LOOP_LEAD, only, "for @reach-lead-two") == 201
    assert comment(client, REACH_LEAD, only) == 404  # a longer name still lets nobody in


def test_twenty_comments_with_a_longer_name_leave_the_mention_before_them(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = new_ticket(client, LOOP_LEAD)
    assert comment(client, LOOP_LEAD, key, "please look, @reach-lead") == 201
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    row = db.query_one("SELECT * FROM comments ORDER BY created_at DESC LIMIT 1")
    names = list(row.keys())
    with db.write() as conn:
        for n in range(20):
            made = dict(row) | {
                "id": f"cm_longer{n}",
                "body_text": "for @reach-lead-two",
                "body_json": row["body_json"].replace("@reach-lead", "@reach-lead-two"),
                "created_at": f"2099-01-01T00:00:{n:02}.000Z",
            }
            conn.execute(
                f"INSERT INTO comments ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                [made[c] for c in names],
            )
    on(monkeypatch)
    assert comment(client, REACH_LEAD, key) == 201


@pytest.mark.usefixtures("without_roles")
def test_an_agents_own_mention_in_the_description_gives_it_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def described(key: str, who: Principal, text: str) -> None:
        as_(client, who)
        assert patch(client, key, bodyMarkdown=text).status_code == 200

    def lent(key: str) -> None:
        """The agent had the ticket, changed the description, and the lead took the ticket back."""
        as_(client, LOOP_LEAD)
        assert patch(client, key, assigneeId="reach-lead").status_code == 200
        described(key, REACH_LEAD, "Look, @reach-lead: with one more line")
        as_(client, LOOP_LEAD)
        assert patch(client, key, assigneeId="loop-lead").status_code == 200

    own, asked = new_ticket(client, LOOP_LEAD), new_ticket(client, LOOP_LEAD)
    described(own, LOOP_LEAD, "Nobody is named here")
    lent(own)
    described(own, LOOP_LEAD, "Look, @reach-lead: with one more line, and a typo less")
    described(asked, LOOP_LEAD, "Look, @reach-lead")
    lent(asked)
    mine = new_ticket(client, REACH_LEAD, bodyMarkdown="From @reach-lead")
    on(monkeypatch)
    assert comment(client, REACH_LEAD, own) == 404  # a later edit by the lead does not launder it
    assert comment(client, REACH_LEAD, asked) == 201  # the lead had named it before its own edit
    assert comment(client, REACH_LEAD, mine) == 404


@pytest.mark.usefixtures("without_roles")
@pytest.mark.parametrize("field", ["assigneeId", "waitingOnId"])
def test_an_agent_cannot_assign_a_ticket_to_itself_or_put_the_wait_on_itself(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    stranger, before_on, given = (new_ticket(client, LOOP_LEAD) for _ in range(3))
    as_(client, REACH_LEAD)
    assert patch(client, before_on, **{field: "reach-lead"}).status_code == 200  # `log`
    made = new_ticket(client, REACH_LEAD, **{field: "reach-lead"})
    as_(client, LOOP_LEAD)
    assert patch(client, given, **{field: "reach-lead"}).status_code == 200
    on(monkeypatch)
    as_(client, REACH_LEAD)
    assert patch(client, stranger, **{field: "reach-lead"}).status_code == 404
    assert client.get(f"/api/tickets/{stranger}").json()["ticket"]["version"] == 1
    assert comment(client, REACH_LEAD, stranger) == 404
    assert comment(client, REACH_LEAD, before_on) == 404  # what it took before the switch
    assert comment(client, REACH_LEAD, made) == 404  # and what it made for itself
    assert comment(client, REACH_LEAD, given) == 201  # the lead gave it


def test_an_automation_that_names_an_agent_gives_it_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from crewhub_loops.domain import automation_run
    from crewhub_loops.domain.tx import write_tx

    key = new_ticket(client, LOOP_LEAD)
    state = client.app.state.chl  # type: ignore[attr-defined]
    ticket = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    rule: Any = SimpleNamespace(id="au_1", name="a rule", project_id=None)
    with write_tx(state.db, None) as tx:
        automation_run._comment(tx, rule, ticket, "Look at this, @reach-lead")
    on(monkeypatch)
    assert comment(client, REACH_LEAD, key) == 404
    assert rows(client)[-1]["note"] == "only_automation"


def test_a_title_copied_into_a_release_ticket_names_nobody(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The description of a release ticket lists titles, under the name of who makes the release."""
    key = new_ticket(client, LOOP_LEAD, bodyMarkdown="- CL-1 Repair this, @reach-lead")
    state = client.app.state.chl  # type: ignore[attr-defined]
    on(monkeypatch)
    assert comment(client, REACH_LEAD, key) == 201
    with state.db.write() as conn:
        conn.execute(
            "INSERT INTO releases (id, project_id, number, title, state, ticket_id,"
            " requested_lead_id, created_by, created_at, updated_at) SELECT 'rl_boundary',"
            " project_id, 9001, 'v9', 'draft', id, 'loop-lead', ?, 't', 't' FROM tickets"
            " WHERE key = ?",
            (OWNER_ID, key),
        )
    assert comment(client, REACH_LEAD, key) == 404


def test_a_description_that_others_changed_often_still_names_the_agent(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = new_ticket(client, LOOP_LEAD, bodyMarkdown="Look, @reach-lead")
    for n in range(12):
        as_(client, LOOP_LEAD)
        assert patch(client, key, bodyMarkdown=f"Look, @reach-lead: {n}").status_code == 200
    on(monkeypatch)
    assert comment(client, REACH_LEAD, key) == 201


def test_a_quote_in_the_description_names_nobody(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent's own words, quoted by somebody else, would let it in."""
    quoted = new_ticket(client, LOOP_LEAD, bodyMarkdown="It said:\n\n> I am @reach-lead")
    long = new_ticket(client, LOOP_LEAD, bodyMarkdown="> I am @reach-lead\n\n" + "- x\n" * 1500)
    both = new_ticket(client, LOOP_LEAD, bodyMarkdown="> I am @reach-lead\n\n@reach-lead, look")
    monkeypatch.setattr(write_boundary, "MENTION_JSON_MAX", 60)
    on(monkeypatch)
    assert comment(client, REACH_LEAD, quoted) == 404
    assert rows(client)[-1]["note"] == "only_quote"  # counted apart: refused for that alone
    assert comment(client, REACH_LEAD, long) == 404  # a long text is read as well as a short one
    assert comment(client, REACH_LEAD, both) == 201


@pytest.mark.parametrize("field", ["assignee_id", "waiting_on_id"])
def test_what_an_automation_gave_an_agent_lets_it_in_nowhere(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    """The agent may have asked for that automation, or have set it off."""
    key = new_ticket(client, LOOP_LEAD)
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:
        conn.execute(f"UPDATE tickets SET {field} = 'reach-lead' WHERE key = ?", (key,))  # noqa: S608
        conn.execute(
            "INSERT INTO ticket_history (ticket_id, actor_id, field, old, new, ts)"
            " SELECT id, 'system', ?, NULL, '\"reach-lead\"', 't' FROM tickets WHERE key = ?",
            (field.removesuffix("_id"), key),
        )
    on(monkeypatch)
    assert comment(client, REACH_LEAD, key) == 404
    assert rows(client)[-1]["note"] == "only_automation"


@pytest.mark.parametrize("where", ["comment", "description", "changed description"])
def test_a_new_agent_does_not_inherit_the_mentions_of_an_earlier_one_with_its_name(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    text = "Look, @reach-lead"
    key = new_ticket(client, LOOP_LEAD, bodyMarkdown=text if where == "description" else "x")
    if where == "comment":
        assert comment(client, LOOP_LEAD, key, text) == 201
    if where == "changed description":
        assert patch(client, key, bodyMarkdown=text).status_code == 200
    on(monkeypatch)
    assert comment(client, REACH_LEAD, key) == 201
    state = client.app.state.chl  # type: ignore[attr-defined]
    later = "2999-01-01T00:00:00.000Z"  # as after a removal and a new agent with the same name
    with state.db.write() as conn:
        conn.execute("UPDATE principals SET created_at = ? WHERE id = 'reach-lead'", (later,))
    got = [comment(client, REACH_LEAD, key)]
    as_(client, LOOP_LEAD)
    assert patch(client, key, title="A typo less").status_code == 200
    got.append(comment(client, REACH_LEAD, key))
    with state.db.write() as conn:  # the world of the other tests
        conn.execute("UPDATE principals SET created_at = '2026' WHERE id = 'reach-lead'")
    assert got == [404, 404]
