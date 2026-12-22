"""CL-865: the roles shadow. In memory, no file, no process, no waiting."""

import asyncio
import json
import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.permission_observer_mw import PermissionObserver
from crewhub_loops.auth import permission_observer as po
from crewhub_loops.auth.permission_observer import (
    QUEUE_MAX,
    UNKNOWN,
    Counts,
    Event,
    Judged,
    Observer,
    Standing,
    Who,
    aggregate,
    collision,
    judge,
    write_row,
)

AGENT = Who("ag_1", "agent", None, "lead", "agent", False, False, False, False)
OPERATOR = Who("ag_2", "agent", None, "lead", "agent", True, False, False, False)
MEMBER_STANDING = Standing("p", True, False, False)
OUTSIDE = Standing("p", False, False, False)


NOON = int(datetime(2026, 12, 18, 12, tzinfo=UTC).timestamp() * 1e9)


def event(method: str, template: str, status: int, who: Who = AGENT) -> Event:
    return Event(NOON, method, template, status, who, None, None)


def test_only_the_catalogued_hello_write_resolves_the_plugin_ticket_project() -> None:
    observer = Observer(path=Path(":memory:"))  # no worker or file
    reader = sqlite3.connect(":memory:")
    observer._reader = reader
    try:
        reader.executescript(
            """
            CREATE TABLE projects (id, slug, lead_id);
            CREATE TABLE tickets (key, project_id);
            CREATE TABLE agents (principal_id, is_crewhub_lead);
            CREATE TABLE agent_projects (agent_id, project_id);
            CREATE TABLE agent_rights (agent_id, right, revoked_at, project_id);
            INSERT INTO projects VALUES (1, 'sample', NULL);
            INSERT INTO tickets VALUES ('APP-17', 1);
            INSERT INTO agent_projects VALUES ('ag_1', 1);
            """
        )
        template = "/api/plugins/hello/tickets/{ref}/say-hello"
        request = replace(event("POST", template, 403), ref="app-17")
        standing = observer._standing(request)
        assert standing == Standing("sample", True, False, False)
        result = judge(request, standing)
        assert result is not None and result.action == "plugin.hello.say_hello"
        assert result.project == "sample" and result.catalogue == result.proposed == "deny"
        assert result.delta == "none" and result.finding == ""
        for other in (
            replace(request, method="PATCH"),
            replace(request, template=template.replace("/hello/", "/other/")),
        ):
            assert observer._standing(other) == UNKNOWN
            assert judge(other, UNKNOWN) is None
        assert observer._standing(replace(request, ref="invalid")) == UNKNOWN
    finally:
        reader.close()


def test_one_request_is_one_judgement_and_the_counts_say_what_the_judgement_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    comment = "/api/tickets/{ref}/comments"
    judged = [
        judge(event("POST", comment, 403), OUTSIDE),  # an outsider refused: a finding, no loss
        judge(event("POST", comment, 201), MEMBER_STANDING),
        judge(event("PATCH", "/api/tickets/{ref}", 200), MEMBER_STANDING),  # several actions
        judge(event("POST", "/api/tickets", 201), UNKNOWN),  # the project is in the body
        judge(event("POST", "/api/releases/{release_id}/app-note", 201, OPERATOR), UNKNOWN),
        # conditional: since CL-853 S1 a `C` needs a role holding the action, and Contributor
        # (a member agent's role) holds ticket.progress; without it the answer would be a deny
        judge(event("POST", "/api/tickets/{ref}/progress", 201), MEMBER_STANDING),
    ]
    assert all(row is not None for row in judged)
    report = judge(event("POST", "/api/projects/{slug}/reports", 403), OUTSIDE)
    assert report is not None and report.finding == ""  # a run's output: the lead rule's own 403
    outsider, member, patch, create, operator, progress = judged
    assert (outsider.guard, outsider.catalogue, outsider.proposed, outsider.finding) == (  # type: ignore[union-attr]
        "refused",
        "allow",
        "deny",
        "refused (a 403, any reason) within the catalogue ceiling",
    )
    assert (member.guard, member.proposed, member.delta) == ("allowed", "allow", "none")  # type: ignore[union-attr]
    assert (patch.catalogue, patch.proposed, patch.delta) == ("unknown", "unknown", "undetermined")  # type: ignore[union-attr]
    assert patch.action == "PATCH /api/tickets/{ref}"  # type: ignore[union-attr]
    assert create.kind.endswith("?") and create.delta == "undetermined"  # type: ignore[union-attr]
    assert operator.kind == "operator?" and operator.finding == ""  # type: ignore[union-attr]
    assert progress.proposed == "conditional"  # type: ignore[union-attr]  # Contributor holds it
    # the stored rows and the route's sums: one request counted once, no re-derived rule
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(po._SCHEMA)
    counts = Counts(0, 0)
    for row in judged:
        write_row(conn, row, counts)  # type: ignore[arg-type]
    total = aggregate(conn, "2026-12-18")
    by_project = {r["project"]: r for r in total["perProject"]}
    assert sum(r["writes"] for r in total["perProject"]) == len(judged)
    assert by_project["p"]["writes"] == 4 and by_project["-"]["writes"] == 2
    assert by_project["p"]["mismatches"] == 1 and by_project["-"]["mismatches"] == 0
    assert all(r["wouldLose"] == 0 for r in total["perProject"])
    assert [f["kind"] for f in total["findings"]] == ["agent"]
    assert not conn.in_transaction  # the report's snapshot is closed again
    assert event("POST", "/api/tickets", 201).day == "2026-12-18"  # the date comes from the stamp
    # at the cap the oldest day goes with its findings, in one transaction; sizes follow the commit
    monkeypatch.setattr(po, "KEY_CAP", 1)
    seed = Judged("2026-12-01", "p", "a", "agent", "x", "allowed", "deny", "deny", "none", "bad")
    conn.executescript("DELETE FROM counts; DELETE FROM findings;")
    counts = Counts(0, 0)
    conn.execute("BEGIN")
    write_row(conn, seed, counts)
    write_row(conn, Judged(**{**seed.__dict__, "day": "2026-12-02", "finding": ""}), counts)
    conn.execute("COMMIT")
    assert (counts.keys, counts.findings, counts.capped) == (1, 0, 1)
    assert conn.execute("SELECT count(*) FROM findings").fetchone()[0] == 0
    # every key from today: the new key is refused (not `written`), its finding is still kept
    today = Judged(**{**seed.__dict__, "day": "2026-12-02", "action": "y"})
    assert write_row(conn, today, counts) is False and counts.findings == 1
    conn.close()


def test_a_full_queue_drops_and_a_failing_observer_never_touches_the_request() -> None:
    observer = Observer(path=None)  # type: ignore[arg-type]  # never started: no file is opened
    for _ in range(QUEUE_MAX + 1):
        observer.submit(event("POST", "/api/tickets", 201))
    assert observer.health()["droppedQueueFull"] == 1 and observer.health()["queued"] == QUEUE_MAX

    calls: list[Event] = []

    def broken(item: Event) -> None:
        calls.append(item)
        raise RuntimeError("the sink fails")

    class Route:
        path = "/api/tickets"

    sent: list[dict[str, Any]] = []
    start = {"type": "http.response.start", "status": 201, "headers": [(b"x-a", b"1")]}
    body = {"type": "http.response.body", "body": b"ok", "more_body": False}

    async def app(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
        scope["route"] = Route()
        scope["state"] = {"principal": AGENT}
        await send(dict(start))
        await send(dict(body))

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def receive() -> dict[str, Any]:
        return {"type": "http.request"}

    scope = {"type": "http", "method": "POST"}
    asyncio.run(PermissionObserver(app, sink=broken)(scope, receive, send))  # type: ignore[arg-type]
    assert sent == [start, body]  # the very messages, headers and body included
    assert len(calls) == 1 and calls[0].status == 201 and calls[0].template == "/api/tickets"
    # the observer's file may not be, or sit on a side file of, the main database or the boundary file
    mine = Path("/s/permission-observer.db")
    assert collision(mine, Path("/s/permission-observer.db-shm"), None)
    assert collision(mine, None, Path("/s/permission-observer.db"))
    assert not collision(mine, Path("/s/crewhub.db"), Path("/s/write-boundary.db"))


def test_one_event_is_followed_from_the_request_to_the_stored_row() -> None:
    """CL-923: every step of this road swallows its own failure, so an observer that loses each
    event looks healthy without this. A hand-made request: no app is started."""
    observer = Observer(path=Path(":memory:"))
    conn = observer._conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(po._SCHEMA)
    stored: list[tuple[Any, ...]] = []

    class StopWhenEmpty(threading.Event):
        """The worker waits only when its queue is empty: read what it stored, then let it end."""

        def wait(self, timeout: float | None = None) -> bool:
            stored.extend(conn.execute("SELECT actor, action, guard, n FROM counts"))
            self.set()
            return True

    observer._stop = StopWhenEmpty()
    services = {"permission_observer": observer}
    scope = {
        "type": "http",
        "method": "POST",
        "app": SimpleNamespace(state=SimpleNamespace(chl=SimpleNamespace(services=services))),
        "route": SimpleNamespace(path="/api/tickets"),
        "state": {"principal": AGENT},
    }

    async def app(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
        await send({"type": "http.response.start", "status": 201, "headers": []})

    async def nothing(message: Any = None) -> Any:
        return None

    asyncio.run(PermissionObserver(app)(scope, nothing, nothing))
    observer._run()  # the worker's own loop, in this thread: no thread is started
    assert stored == [("ag_1", "POST /api/tickets", "allowed", 1)]  # several actions: the road
    assert observer.health()["written"] == 1 and observer.health()["droppedFailed"] == 0


def test_the_stored_counts_become_an_answer_the_route_can_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-923: `read_observed` past `is_file`: no app of a test has the file on disk any more, so
    `test_every_get_route.py` gets the empty answer."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(po._SCHEMA)
    row = Judged("2026-12-18", "p", "a", "agent", "x", "allowed", "deny", "deny", "none", "bad")
    write_row(conn, row, Counts(0, 0))
    monkeypatch.setattr(po.sqlite3, "connect", lambda *a, **k: conn)
    body = po.read_observed(Path(__file__), "2026-12-18", None)  # any file that exists
    assert "readFailed" not in body
    sent = json.loads(json.dumps(body))
    assert [r["writes"] for r in sent["perProject"]] == [1] and len(sent["findings"]) == 1


@pytest.mark.parametrize("project", [1, None])
def test_installation_lead_needs_delegation_even_with_a_saved_admin_right(
    project: int | None,
) -> None:
    observer = Observer(path=Path(":memory:"))
    reader = sqlite3.connect(":memory:")
    observer._reader = reader
    try:
        reader.executescript(
            """
            CREATE TABLE projects (id, slug, lead_id);
            CREATE TABLE agents (principal_id, is_crewhub_lead);
            CREATE TABLE agent_projects (agent_id, project_id);
            CREATE TABLE agent_rights (agent_id, right, revoked_at, project_id);
            INSERT INTO projects VALUES (1, 'sample', NULL);
            INSERT INTO agents VALUES ('ag_1', 1);
            INSERT INTO agent_projects VALUES ('ag_1', 1);
            """
        )
        reader.execute(
            "INSERT INTO agent_rights VALUES ('ag_1', 'project_admin', NULL, ?)", (project,)
        )
        request = replace(event("POST", "/api/projects/{slug}/labels", 403), slug="sample")

        def proposed() -> str:
            result = judge(request, observer._standing(request))
            assert result is not None and result.action == "project.labels"
            return result.proposed

        assert proposed() == "deny"
        reader.execute("UPDATE agents SET is_crewhub_lead = 0")
        assert proposed() == "conditional"
        reader.execute("UPDATE agent_rights SET project_id = 2")
        assert proposed() == "deny"
        reader.execute("UPDATE agent_rights SET project_id = 1, revoked_at = 'earlier'")
        assert proposed() == "deny"
        reader.close()
        assert proposed() == "unknown"
    finally:
        reader.close()
