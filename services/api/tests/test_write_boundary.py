"""CL-315: the membership rule, in memory through the real app and routers.

A hit outside both legs of the rule (member or project lead; the operator flag; the assignee on its ticket; a
mention or a wait on the ticket for a comment) is a record row, and in `log` (the default) the request goes on; in `on`
it is refused with the 404 of a missing target. One test per road family; the cap; the modes; a system write never meets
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


def test_the_mode_off_records_nothing_and_on_refuses_with_the_404_of_a_missing_target(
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
    on = client.put(
        "/api/features/global/agent_write_boundary",
        json={"value": "on", "revision": off.json()["feature"]["revision"]},
    )
    assert on.status_code == 200, on.text  # the owner may set it (CL-315 slice 2)
    # `on`: a non-member is refused with the SAME 404 a missing target gets, and the refusal is recorded
    as_(client, REACH_LEAD)
    version = client.get(f"/api/tickets/{key}").json()["ticket"]["version"]
    gone = client.patch("/api/tickets/CL-99999", json={"version": 1, "title": "x"})
    refused = client.patch(f"/api/tickets/{key}", json={"version": version, "title": "refused"})
    assert (refused.status_code, refused.json()) == (gone.status_code, gone.json())
    assert refused.status_code == 404 and refused.json()["error"]["message"] == "Ticket not found"
    missing = client.post("/api/tickets", json={"project": "no-such-project", "title": "t"})
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "refused"})
    assert (made.status_code, made.json()) == (missing.status_code, missing.json())
    comment = client.post(f"/api/tickets/{key}/comments", json={"body": "hello"})
    assert comment.status_code == 404 and comment.json() == gone.json()
    assert (
        client.get(f"/api/tickets/{key}").json()["ticket"]["title"] == "Boundary"
    )  # nothing written
    assert rows(client)[-1]["leg"] == "no_standing" and len(rows(client)) == before + 3
    # before validation and rights: an empty patch and a release delete answer the same 404 for a refused and for a missing target
    empty = client.patch(f"/api/tickets/{key}", json={})
    gone_empty = client.patch("/api/tickets/CL-99999", json={})
    assert (empty.status_code, empty.json()) == (gone_empty.status_code, gone_empty.json())
    assert empty.status_code == 404
    rel = client.delete("/api/releases/rel_missing")
    assert rel.status_code == 404 and rel.json()["error"]["message"] == "Release not found"
    # a SECOND ticket named by a body or a path is judged too: reach-lead leads acme-reach and blocks crewhub-loops' ticket from its own
    own = client.post("/api/tickets", json={"project": "acme-reach", "title": "Mine"})
    assert own.status_code == 201, own.text
    mine = own.json()["ticket"]["key"]
    blocked = client.post(f"/api/tickets/{mine}/blockers", json={"by": key})
    missing_by = client.post(f"/api/tickets/{mine}/blockers", json={"by": "CL-99999"})
    assert blocked.status_code == 404 and blocked.json() == missing_by.json()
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
    monkeypatch.setattr(write_boundary, "MENTION_BODY_REVISIONS", 2)
    key = new_ticket(client, LOOP_LEAD, bodyMarkdown="Look, @reach-lead")
    for n in range(4):
        as_(client, LOOP_LEAD)
        assert patch(client, key, bodyMarkdown=f"Look, @reach-lead: {n}").status_code == 200
    on(monkeypatch)
    assert comment(client, REACH_LEAD, key) == 201
