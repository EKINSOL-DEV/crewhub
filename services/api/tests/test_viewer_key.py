"""L1 (CrewHub World): a VIEWER agent for a page that only looks, through the real app in memory. An external agent the owner made `viewer` has a
key that opens an exact table of reads of the whole installation (the projects, a project, its board, the team, the agents, tickets and what hangs
under them, its own principal, the events and their stream) and nothing else: every write, the attachment bytes, direct messages, people, an
agent's keys and the public health are 403. It is paced per key (429) and logged per call like the reader, sees the stream as a plain lead agent
minus the lane watch, never a person's grill answers, and the flag needs `external`, excludes `reader`, sits on no role and never changes.
The chat (round 12): it reads what the owner sees in the dock (every thread, every message, the owner's unread count, the `dm.*` events) and never
speaks (no send, reply, mark-read or pinned heads)."""

import secrets
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api import stream as stream_module
from crewhub_loops.api.cursor import context as cursor_context
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.stream import EventFilter
from crewhub_loops.auth.agents import key_digest
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import agent_admin, reader_log
from crewhub_loops.domain.tickets import plain_doc
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from shared_app import served, shared_app

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
LEAD = Principal(
    id="loop-lead", kind="agent", display_name="loop-lead", via="key", agent_role="lead"
)


class World:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.app = client.app
        assert isinstance(self.app, FastAPI)
        self.db = self.app.state.chl.db  # type: ignore[attr-defined]
        self.key = "chl_" + secrets.token_urlsafe(32)  # made here: no real secret in a test

    def viewer(self) -> dict[str, str]:
        return {"authorization": f"Bearer {self.key}"}

    def as_owner(self) -> None:
        self.app.dependency_overrides[current_principal] = lambda: OWNER

    def as_key(self) -> None:
        self.app.dependency_overrides.clear()


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """One app for the module (tests/shared_app.py): before every test its database is put back."""
    yield from shared_app(real_door, monkeypatch)


@pytest.fixture
def world(app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp_path))
    limits = app.state.chl.settings  # a test may lower a limit: put back below
    reader = limits.reader_requests_per_min
    viewer = limits.viewer_requests_per_min
    with served(app) as client:
        w = World(client)
        agent_admin.create_agent(
            w.db,
            None,
            actor_id=OWNER_ID,
            owner_user_id=OWNER_ID,
            authorization=OWNER,
            name="world",
            display_name="CrewHub World",
            herdr_session="",
            external=True,
            viewer=True,
        )
        w.app.state.chl.services["auth"].keys.register_digest(
            "world", key_digest(w.key), human_session=True, made_by=OWNER_ID
        )  # type: ignore[attr-defined]
        w.as_owner()
        w.ticket = client.post(
            "/api/tickets", json={"project": "crewhub-loops", "title": "Seen", "kind": "task"}
        ).json()["ticket"]["key"]
        client.post(
            f"/api/tickets/{w.ticket}/comments",
            json={"bodyMarkdown": "Answers to the questions: 1. secret-yes"},
        )
        client.post(f"/api/tickets/{w.ticket}/comments", json={"bodyMarkdown": "A plain comment."})
        w.as_key()
        yield w
    limits.reader_requests_per_min = reader
    limits.viewer_requests_per_min = viewer


def test_the_key_reads_the_whole_installation_and_never_writes(world: World) -> None:
    c, h, t = world.client, world.viewer(), world.ticket
    before = world.db.query_one("SELECT count(*) AS n FROM events")["n"]
    audits = world.db.query_one("SELECT count(*) AS n FROM audit_entries")["n"]
    for path in (
        "/api/auth/me",
        "/api/projects",
        "/api/projects/crewhub-loops",
        "/api/board/crewhub-loops",
        "/api/team",
        "/api/agents",
        "/api/tickets?project=crewhub-loops",
        f"/api/tickets/lookup?keys={t}",
        f"/api/tickets/{t}",
        f"/api/tickets/{t}/comments",
        f"/api/tickets/{t}/history",
        f"/api/tickets/{t}/progress",
        f"/api/tickets/{t}/body-revisions",
        "/api/events?after=0",
    ):
        assert c.get(path, headers=h).status_code == 200, path
    assert c.get("/api/auth/me", headers=h).json()["principal"]["id"] == "world"
    agents = c.get("/api/agents", headers=h).json()
    me = [a for a in agents["agents"] if a["id"] == "world"][0]
    assert me["viewer"] and me["external"] and not me["reader"]
    assert "keys" not in me or not me["keys"]  # a key is an admin's to see, never a viewer's
    comments = c.get(f"/api/tickets/{t}/comments", headers=h).text
    assert (
        "A plain comment." in comments and "secret-yes" not in comments
    )  # never a person's answers
    for method, path in (
        ("POST", "/api/tickets"),
        ("PATCH", f"/api/tickets/{t}"),
        ("POST", f"/api/tickets/{t}/comments"),
        ("POST", f"/api/tickets/{t}/move"),
        ("POST", f"/api/tickets/{t}/progress"),
        ("PUT", "/api/team/snapshot"),
        ("POST", "/api/deliveries/dl_000000000000/seen"),
        ("POST", "/api/dm/messages/dm_000000000000/reply"),
        ("GET", f"/api/tickets/{t}/grill"),
        ("GET", "/api/attachments/at_000000000000/raw"),
        ("POST", "/api/dm/threads/loop-lead/messages"),
        ("PUT", "/api/dm/threads/loop-lead/read"),
        ("GET", "/api/me/bubbles"),
        ("GET", "/api/agents/world/keys"),
        ("GET", "/api/agents/world/reads"),
        ("GET", "/api/agents/me/queue"),
        ("GET", "/api/users"),
        ("GET", "/api/deliveries"),
        ("GET", "/api/health"),
    ):
        answer = c.request(method, path, headers=h, json={} if method != "GET" else None)
        assert answer.status_code == 403, (method, path, answer.text)
    assert world.db.query_one("SELECT count(*) AS n FROM events")["n"] == before
    assert world.db.query_one("SELECT count(*) AS n FROM audit_entries")["n"] == audits


def _finish_stream_when_idle(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let every stored event reach the real filter and stream before the clock expires."""
    now = 0.0
    timing = stream_module.Timing(clock=lambda: now)

    async def expire(since: int, timeout: float) -> int:
        nonlocal now
        assert now == 0.0 and timeout > 0
        now = timing.max_age
        return since

    monkeypatch.setattr(stream_module, "TIMING", timing)
    monkeypatch.setattr(world.app.state.chl.bus, "wait_change", expire)


def _name_a_person_in_a_changed_answer(world: World) -> None:
    c, t = world.client, world.ticket
    world.app.dependency_overrides[current_principal] = lambda: LEAD
    asked = c.post(f"/api/tickets/{t}/grill", json={"questions": ["Who goes?", "When?"]})
    assert asked.status_code == 201, asked.text
    world.as_owner()
    for text in ("Nobody", "@member-a goes"):
        saved = c.post(f"/api/tickets/{t}/grill/1/answer", json={"text": text})
        assert saved.status_code == 200, saved.text
    row = world.db.query_one("SELECT payload FROM events WHERE type = 'comment.updated'")
    assert "member-a" in row["payload"]  # the server keeps it for the person's own notice
    feed = c.get("/api/activity").text
    assert "comment.updated" in feed and "newMentions" not in feed
    world.as_key()


def test_the_stream_is_a_plain_leads_view_minus_the_lane_watch(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nor does it tell who a changed answer names: the key may not read the answer."""
    c, h = world.client, world.viewer()
    _name_a_person_in_a_changed_answer(world)
    with world.db.write() as conn:
        for kind, payload in (
            ("lane-watch.updated", '{"host": "mac", "changed": ["x"]}'),
            ("agent.created", '{"agentId": "world"}'),
            ("team.updated", "{}"),
        ):
            conn.execute(
                f"INSERT INTO events (ts, type, actor_id, payload) VALUES (?, ?, '{OWNER_ID}', ?)",
                (now_iso(), kind, payload),
            )
    replay = c.get("/api/events?after=0", headers=h)
    seen = [e["type"] for e in replay.json()["events"]]
    assert "ticket.created" in seen and "team.updated" in seen
    assert "lane-watch.updated" not in seen and "agent.created" not in seen
    world.app.dependency_overrides[current_principal] = lambda: (
        LEAD
    )  # a working lead sees the watch
    assert "lane-watch.updated" in [
        e["type"] for e in c.get("/api/events?after=0").json()["events"]
    ]
    world.as_key()
    _finish_stream_when_idle(world, monkeypatch)
    live = c.get("/api/events/stream?after=0", headers=h).text
    for sent in (replay.text, live):
        assert "comment.updated" in sent and "newMentions" not in sent and "member-a" not in sent
    lines = live.splitlines()
    assert lines and "lane-watch.updated" not in str(lines)
    assert [ln for ln in lines if '"type":"team.updated"' in ln]


# The list CrewHub World's host reads, copied from the crewhub2 repository:
# `apps/host/src/allowList.ts`, `LOOPS_READS` (and the query each read sends, `snapshot.ts`).
# A line here that stops answering 200 means the world's snapshot would break on a viewer key.
HOST_READS: tuple[tuple[str, int], ...] = (
    (
        "/api/health",
        403,
    ),  # public; a viewer key is refused there like a reader (the host tolerates it)
    ("/api/auth/me", 200),
    ("/api/events?types=attachment.added&limit=1", 200),
    ("/api/events?after=0", 200),
    ("/api/projects?includeArchived=true", 200),  # a viewer lists the archived ones too
    ("/api/events?ticket={ref}&limit=1", 200),  # the quiet stretches: one small read per ticket
    ("/api/projects", 200),
    ("/api/projects/crewhub-loops", 200),
    ("/api/projects/crewhub-loops/features", 200),
    ("/api/projects/crewhub-loops/milestones?limit=50", 200),
    ("/api/projects/crewhub-loops/releases?limit=50", 200),
    ("/api/board/crewhub-loops", 200),
    ("/api/tickets/{ref}", 200),
    ("/api/tickets/{ref}/comments?limit=50", 200),
    ("/api/tickets/{ref}/progress?limit=50", 200),
    ("/api/principals", 200),
    ("/api/agents", 200),
    ("/api/team", 200),
    ("/api/watchdog", 200),
)


def test_every_read_of_the_worlds_host_answers_as_the_host_expects(world: World) -> None:
    c, h = world.client, world.viewer()
    world.as_owner()  # the milestones and releases routes need their feature on
    features = "/api/projects/crewhub-loops/features"
    for key in ("milestones", "releases"):
        revision = next(
            f["revision"] for f in c.get(features).json()["features"] if f["key"] == key
        )
        put = c.put(features, json={"key": key, "value": True, "revision": revision})
        assert put.status_code == 200, put.text
    world.as_key()
    for path, expected in HOST_READS:
        answer = c.get(path.replace("{ref}", world.ticket), headers=h)
        assert answer.status_code == expected, (path, answer.text)
    people = c.get("/api/principals", headers=h).json()["principals"]
    # ids, kinds and display names only: the three words every event and ticket already carries
    assert people and set().union(*(p.keys() for p in people)) == {"id", "kind", "displayName"}


def test_a_valid_key_is_paced_per_minute_and_logged_for_the_owner(world: World) -> None:
    world.app.state.chl.settings.viewer_requests_per_min = 2  # type: ignore[attr-defined]
    world.app.state.chl.settings.reader_requests_per_min = 1  # type: ignore[attr-defined]  # not the viewer's
    c, h = world.client, world.viewer()
    assert c.get("/api/auth/me", headers=h).status_code == 200
    assert c.get("/api/users", headers=h).status_code == 403  # a refused request counts too
    limited = c.get("/api/auth/me", headers=h)
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1
    world.as_owner()
    assert (
        c.get("/api/agents/world/reads").json()["reads"] == []
    )  # counted in memory, not yet written
    reader_log.flush(world.db, force=True)  # the minute's flush
    reads = c.get("/api/agents/world/reads").json()["reads"]
    assert [(r["method"], r["route"], r["status"], r["hits"]) for r in reads] == [
        ("GET", "/api/users", 403, 1),
        ("GET", "/api/auth/me", 200, 1),
    ]  # past the pace: no row


def test_the_flag_needs_an_external_agent_excludes_reader_and_never_changes(world: World) -> None:
    for kwargs in (
        {"herdr_session": "s", "viewer": True},
        {"herdr_session": "", "external": True, "viewer": True, "reader": True},
    ):
        with pytest.raises(ApiError):
            agent_admin.create_agent(
                world.db,
                None,
                actor_id=OWNER_ID,
                owner_user_id=OWNER_ID,
                authorization=OWNER,
                name="plain",
                display_name="Plain",
                **kwargs,  # type: ignore[arg-type]
            )
    for sql in (
        "UPDATE agents SET viewer = 0 WHERE principal_id = 'world'",
        "UPDATE agents SET is_operator = 1 WHERE principal_id = 'world'",
        "INSERT INTO agents (principal_id, role, herdr_session, external, reader, viewer)"
        f" VALUES ('{OWNER_ID}', 'lead', 'external:none', 1, 1, 1)",
    ):
        with pytest.raises(sqlite3.IntegrityError), world.db.write() as conn:
            conn.execute(sql)
    with world.db.write() as conn:
        conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'world'")
    assert world.client.get("/api/auth/me", headers=world.viewer()).status_code == 403


def test_a_viewer_get_schedules_no_link_refresh(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class Spy:
        def refresh_stale_in_background(self, ticket_id: str) -> None:
            calls.append(ticket_id)

    monkeypatch.setattr("crewhub_loops.api.routers.tickets.get_service", lambda state: Spy())
    world.client.get(f"/api/tickets/{world.ticket}", headers=world.viewer())
    assert calls == []


def test_the_key_reads_the_owners_chat_and_never_speaks(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L1 (chat, F1): the viewer reads only the chat where the person who made its key takes part
    (their messages and the agent's answers to them) with that person's unread count, and the
    `dm.*` events of those messages on the list and the stream; a second admin's messages in the
    same thread, and the agent's answers to them, are not found; a key with no maker or whose
    maker is disabled reads no chat; the chat's delivery stays the agent's; it never sends,
    replies, marks read or pins; a plain lead agent that is not the thread's agent sees none."""
    c, h = world.client, world.viewer()
    world.as_owner()
    feature = c.get("/api/features/global/bubbles").json()["feature"]
    if feature["value"] is not True:
        c.put("/api/features/global/bubbles", json={"value": True, "revision": feature["revision"]})
    sent = c.post(
        "/api/dm/threads/loop-lead/messages",
        json={"body": plain_doc("Hello lead"), "clientId": "c1"},
    )
    assert sent.status_code == 200, sent.text
    parent = sent.json()["message"]["id"]
    world.app.dependency_overrides[current_principal] = lambda: LEAD  # the agent answers
    answer = c.post(
        f"/api/dm/messages/{parent}/reply",
        json={"body": plain_doc("Hello Owner"), "clientId": "c2"},
    )
    assert answer.status_code == 200, answer.text
    with world.db.write() as conn:  # a second admin talks to the same lead, in the same thread
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " VALUES ('colleague', 'user', 'Colleague', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('colleague', 'admin', ?)",
            (now_iso(),),
        )
    world.app.dependency_overrides[current_principal] = lambda: Principal(
        id="colleague", kind="user", display_name="Colleague", via="session", role="admin"
    )
    private = c.post(
        "/api/dm/threads/loop-lead/messages", json={"body": plain_doc("Private"), "clientId": "c3"}
    ).json()["message"]["id"]
    world.app.dependency_overrides[current_principal] = lambda: LEAD
    c.post(
        f"/api/dm/messages/{private}/reply", json={"body": plain_doc("Secret"), "clientId": "c4"}
    )
    world.as_key()
    assert c.get(f"/api/dm/messages/{private}", headers=h).status_code == 404
    threads = c.get("/api/dm/threads", headers=h).json()["threads"]
    assert [(t["agentId"], t["unreadCount"]) for t in threads] == [("loop-lead", 1)]  # the owner's
    page = c.get("/api/dm/threads/loop-lead/messages", headers=h).json()["messages"]
    assert [m["bodyText"] for m in page] == ["Hello lead", "Hello Owner"]
    one = c.get(f"/api/dm/messages/{parent}", headers=h).json()["message"]
    assert one["bodyText"] == "Hello lead" and one["author"]["id"] == OWNER_ID
    seen = c.get("/api/events?after=0", headers=h).json()["events"]
    assert [e["type"] for e in seen if e["type"].startswith("dm.")] == [
        "dm.created",
        "dm.created",
        "dm.answered",
    ]
    delivery = world.db.query_one("SELECT id FROM deliveries WHERE dm_message_id = ?", (parent,))
    assert delivery is not None
    assert not [e for e in seen if e["payload"].get("deliveryId") == delivery["id"]]  # the agent's
    _finish_stream_when_idle(world, monkeypatch)
    lines = c.get(
        "/api/events/stream?types=dm.created,dm.answered&after=0", headers=h
    ).text.splitlines()
    assert len([ln for ln in lines if '"type":"dm.' in ln]) == 3
    for method, path in (
        ("POST", "/api/dm/threads/loop-lead/messages"),
        ("POST", f"/api/dm/messages/{parent}/reply"),
        ("PUT", "/api/dm/threads/loop-lead/read"),
        ("GET", "/api/me/bubbles"),
        ("PUT", "/api/me/bubbles"),
        ("GET", "/api/agents/loop-lead/summary"),
    ):
        refused = c.request(method, path, headers=h, json={} if method != "GET" else None)
        assert refused.status_code == 403, (method, path, refused.text)
    assert len(c.get("/api/dm/threads/loop-lead/messages", headers=h).json()["messages"]) == 2
    for gone in (private, "dm_000000000000"):  # hidden or missing: one answer
        refused = c.get(f"/api/dm/threads/loop-lead/messages?before={gone}", headers=h)
        assert (refused.status_code, refused.json()["error"]["message"]) == (
            404,
            "Message not found",
        )
    nothing = c.get("/api/dm/threads/press-lead/messages?before=dm_000000000000", headers=h)
    assert nothing.status_code == 404  # an agent with no thread at all: the same answer
    with world.db.write() as conn:
        conn.execute("UPDATE agent_keys SET made_by = 'colleague'")
    for sql in (  # no maker, or a maker who is no longer an enabled admin: no chat at all
        "UPDATE users SET disabled = 1 WHERE principal_id = 'colleague'",
        "UPDATE agent_keys SET made_by = NULL",
    ):
        with world.db.write() as conn:
            conn.execute(sql)
        assert c.get("/api/dm/threads", headers=h).json()["threads"] == []
        assert c.get("/api/dm/threads/loop-lead/messages", headers=h).json()["messages"] == []
        assert c.get(f"/api/dm/messages/{parent}", headers=h).status_code == 404
    world.app.dependency_overrides[current_principal] = lambda: Principal(
        id="press-lead", kind="agent", display_name="press-lead", via="key", agent_role="lead"
    )  # a plain lead that is not the thread's agent: no chat, as before
    assert c.get("/api/dm/threads/loop-lead/messages").status_code == 403
    assert not [e for e in c.get("/api/events?after=0").json()["events"] if e["type"][:3] == "dm."]


def test_a_ticket_filter_and_the_archived_list_for_the_viewer(world: World) -> None:
    c, h = world.client, world.viewer()
    world.as_owner()
    other = c.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "Other", "kind": "task"}
    ).json()["ticket"]
    revision = c.get("/api/projects/acme-ops").json()["project"]["revision"]
    assert c.post("/api/projects/acme-ops/archive", json={"revision": revision}).status_code == 200
    world.as_key()
    mine = c.get(f"/api/events?ticket={world.ticket.lower()}&after=0", headers=h).json()
    keys = {e["ticket"]["key"] for e in mine["events"] if e["ticket"]}
    assert keys == {world.ticket} and mine["events"]  # one ticket's events, the key in any case
    by_id = c.get(f"/api/tickets/{world.ticket}", headers=h).json()["ticket"]["id"]
    same = c.get(f"/api/events?ticket={by_id}&after=0", headers=h).json()
    assert [e["seq"] for e in same["events"]] == [e["seq"] for e in mine["events"]]
    assert c.get("/api/events?ticket=CL-9999", headers=h).status_code == 404
    token = mine["cursor"]  # a cursor made with `ticket=` opens on that ticket only
    assert c.get(f"/api/events?ticket={world.ticket}&cursor={token}", headers=h).status_code == 200
    assert c.get(f"/api/events?ticket={other['key']}&cursor={token}", headers=h).status_code == 410
    assert c.get(f"/api/events?cursor={token}", headers=h).status_code == 410
    # the live build's cursor shape (maker slot null for a non-viewer) must keep opening: no 410
    assert cursor_context(EventFilter(viewer_id="x")) == b'["x",null,null,[],null,null,false]'
    plain = c.get("/api/projects", headers=h).json()["projects"]
    listed = c.get("/api/projects?includeArchived=true", headers=h).json()["projects"]
    assert "acme-ops" not in [p["slug"] for p in plain]
    assert [p["archivedAt"] is not None for p in listed if p["slug"] == "acme-ops"] == [True]
    world.app.dependency_overrides[current_principal] = lambda: LEAD  # a plain lead: as before
    assert c.get("/api/projects?includeArchived=true").status_code == 403
