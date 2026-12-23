"""CL-313: a READ-ONLY agent for a bot, through the real app in memory. An external agent the owner made `reader` has a key that opens an exact table of reads (member
projects only; the attachment bytes, writes, DMs, people, agents and the public health are 403), is paced per key (429), is logged per call without any query text, and is
refused at once when the owner disables the agent or revokes the key. The flag needs `external`, sits on no role, and never changes."""

import secrets
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.agents import key_digest
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import agent_admin
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from shared_app import served, shared_app

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


class World:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.app = client.app
        assert isinstance(self.app, FastAPI)
        self.db = self.app.state.chl.db  # type: ignore[attr-defined]
        self.key = "chl_" + secrets.token_urlsafe(32)  # made here: no real secret in a test

    def reader(self) -> dict[str, str]:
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
    with served(app) as client:
        w = World(client)
        assert w.db.query_one(
            f"SELECT 1 FROM users WHERE principal_id = '{OWNER_ID}' AND role = 'admin'"
        )  # the owner, from the seed
        agent_admin.create_agent(
            w.db,
            None,
            actor_id=OWNER_ID,
            owner_user_id=OWNER_ID,
            authorization=OWNER,
            name="grok",
            display_name="Grok",
            herdr_session="",
            external=True,
            reader=True,
        )
        w.app.state.chl.services["auth"].keys.register_digest(
            "grok", key_digest(w.key), human_session=True
        )  # type: ignore[attr-defined]
        member = w.db.query_one("SELECT id FROM projects WHERE slug = 'crewhub-loops'")
        assert member is not None
        with w.db.write() as conn:
            conn.execute(
                f"INSERT INTO agent_projects (agent_id, project_id, added_by, added_at) VALUES ('grok', ?, '{OWNER_ID}', ?)",
                (member["id"], now_iso()),
            )
        w.as_owner()
        w.inside = client.post(
            "/api/tickets", json={"project": "crewhub-loops", "title": "Inside", "kind": "task"}
        ).json()["ticket"]["key"]
        other = w.db.query_one(
            "SELECT slug FROM projects WHERE slug != 'crewhub-loops' AND archived_at IS NULL LIMIT 1"
        )
        assert other is not None
        w.outside = client.post(
            "/api/tickets", json={"project": other["slug"], "title": "Outside", "kind": "task"}
        ).json()["ticket"]["key"]
        client.post(
            f"/api/tickets/{w.inside}/comments",
            json={"bodyMarkdown": "Answers to the questions: 1. yes"},
        )
        client.post(
            f"/api/tickets/{w.inside}/comments", json={"bodyMarkdown": "An ordinary comment."}
        )
        w.as_key()
        yield w
    limits.reader_requests_per_min = reader


def test_the_key_reads_an_exact_table_of_member_projects_and_is_paced(world: World) -> None:
    c, h = world.client, world.reader()
    assert c.get(f"/api/tickets/{world.inside}", headers=h).status_code == 200
    assert c.get("/api/auth/me", headers=h).json()["principal"]["id"] == "grok"
    comments = str(c.get(f"/api/tickets/{world.inside}/comments", headers=h).json())
    assert (
        "An ordinary comment." in comments and "Answers to the questions" not in comments
    )  # a person's answers are not read by a bot
    missing = c.get("/api/tickets/CL-99999", headers=h)
    assert (
        c.get(f"/api/tickets/{world.outside}", headers=h).json() == missing.json()
        and missing.status_code == 404
    )  # outside = missing
    for method, path in (
        ("POST", f"/api/tickets/{world.inside}/comments"),
        ("PATCH", f"/api/tickets/{world.inside}"),
        ("GET", "/api/attachments/at_000000000000/raw"),
        ("GET", "/api/dm/threads/grok/messages"),
        ("GET", "/api/agents"),
        ("GET", "/api/users"),
        ("GET", "/api/events/stream"),
        ("GET", "/api/health"),
    ):
        assert (
            c.request(method, path, headers=h, json={} if method != "GET" else None).status_code
            == 403
        ), (method, path)


def test_a_valid_key_is_paced_per_minute_and_a_refused_request_counts(world: World) -> None:
    world.app.state.chl.settings.reader_requests_per_min = 2  # type: ignore[attr-defined]
    c, h = world.client, world.reader()
    assert c.get("/api/auth/me", headers=h).status_code == 200
    assert c.get("/api/agents", headers=h).status_code == 403  # a refused request counts too
    limited = c.get("/api/auth/me", headers=h)
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1


def test_every_call_is_logged_without_its_query_and_the_owner_switches_it_off(world: World) -> None:
    c, h = world.client, world.reader()
    assert (
        c.get("/api/tickets?project=crewhub-loops&q=hunter2-secretword", headers=h).status_code
        == 200
    )
    assert c.get("/api/tickets?project=acme-press", headers=h).status_code == 404
    assert (
        c.post(
            f"/api/tickets/{world.inside}/comments", headers=h, json={"bodyMarkdown": "x"}
        ).status_code
        == 403
    )
    world.as_owner()
    reads = c.get("/api/agents/grok/reads").json()["reads"]
    world.as_key()
    assert [(r["method"], r["route"], r["project"], r["status"]) for r in reads[:3]] == [
        ("POST", "/api/tickets/{ref}/comments", None, 403),
        ("GET", "/api/tickets", None, 404),
        ("GET", "/api/tickets", "crewhub-loops", 200),
    ]
    stored = str([tuple(r) for r in world.db.query("SELECT * FROM reader_reads")])
    assert "hunter2" not in str(reads) and "hunter2" not in stored  # never the query text
    with world.db.write() as conn:
        conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'grok'")
    assert (
        c.get("/api/auth/me", headers=h).status_code == 403
    )  # switched off: the next request is refused
    with world.db.write() as conn:
        conn.execute("UPDATE agents SET disabled = 0 WHERE principal_id = 'grok'")
        conn.execute("UPDATE agent_keys SET revoked_at = ? WHERE agent_id = 'grok'", (now_iso(),))
    assert c.get("/api/auth/me", headers=h).status_code == 401


def test_the_flag_needs_an_external_agent_holds_no_role_and_never_changes(world: World) -> None:
    with pytest.raises(ApiError):
        agent_admin.create_agent(
            world.db,
            None,
            actor_id=OWNER_ID,
            owner_user_id=OWNER_ID,
            authorization=OWNER,
            name="plain",
            display_name="Plain",
            herdr_session="s",
            reader=True,
        )
    for sql in (
        "UPDATE agents SET reader = 0 WHERE principal_id = 'grok'",
        "UPDATE agents SET is_operator = 1 WHERE principal_id = 'grok'",
    ):
        with pytest.raises(sqlite3.IntegrityError), world.db.write() as conn:
            conn.execute(sql)


LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)


def test_a_ticket_linked_outside_the_members_is_its_key_only_in_show_and_list(world: World) -> None:
    c, h = world.client, world.reader()
    world.as_owner()
    assert (
        c.post(f"/api/tickets/{world.inside}/blockers", json={"by": world.outside}).status_code
        == 201
    )
    linked = c.post(
        f"/api/tickets/{world.inside}/links", json={"type": "ticket", "ref": world.outside}
    )
    assert linked.status_code == 201, linked.text
    world.as_key()
    shown = c.get(f"/api/tickets/{world.inside}", headers=h).json()["ticket"]
    listed = [
        t
        for t in c.get("/api/tickets?project=crewhub-loops", headers=h).json()["tickets"]
        if t["key"] == world.inside
    ][0]
    assert shown["blockedBy"] == [
        {"key": world.outside}
    ]  # no title, no status of a project it is not in
    for item in (shown, listed):
        link = [ln for ln in item["links"] if ln["type"] == "ticket"][0]
        assert link["ref"] == world.outside and link["title"] is None and link["status"] is None


def test_history_and_comments_leave_out_a_persons_answers_by_one_rule(world: World) -> None:
    c, h = world.client, world.reader()
    world.as_owner()
    mine = c.post(
        f"/api/tickets/{world.inside}/comments",
        json={"bodyMarkdown": "Answers to the grill: 1 of 1 answered. secret-yes"},
    ).json()["comment"]["id"]
    c.patch(
        f"/api/comments/{mine}",
        json={"bodyMarkdown": "Answers to the grill: 1 of 1 answered. secret-changed"},
    )
    plain = c.post(
        f"/api/tickets/{world.inside}/comments",
        json={"bodyMarkdown": "A comment anybody may read."},
    ).json()["comment"]["id"]
    c.patch(f"/api/comments/{plain}", json={"bodyMarkdown": "A comment anybody may read, edited."})
    c.delete(f"/api/comments/{mine}")
    world.app.dependency_overrides[current_principal] = lambda: (
        LEAD
    )  # a grill: an agent asks, the person answers and changes the answer
    assert (
        c.post(
            f"/api/tickets/{world.inside}/grill", json={"questions": ["Ship it?", "And then?"]}
        ).status_code
        == 201
    )
    world.as_owner()
    assert (
        c.post(
            f"/api/tickets/{world.inside}/grill/1/answer", json={"text": "secret-first"}
        ).status_code
        == 200
    )
    assert (
        c.post(
            f"/api/tickets/{world.inside}/grill/1/answer", json={"text": "secret-second"}
        ).status_code
        == 200
    )
    rich = {
        "v": 1,
        "profile": "ticket",
        "doc": {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [
                        {"type": "text", "text": "secret-third", "marks": [{"type": "bold"}]}
                    ],
                }
            ],
        },
    }
    assert (
        c.post(f"/api/tickets/{world.inside}/grill/2/answer", json={"body": rich}).status_code
        == 200
    )  # CL-253: the rich path is hidden like the plain one
    summary = world.db.query_one(
        "SELECT comment_id FROM grill_summaries WHERE comment_id != ?", (mine,)
    )["comment_id"]  # the server's own (CL-411: a person's look-alike is listed by its write, too)
    for n, text in enumerate(("secret-third Ship it? plain now", "secret-third edited twice")):
        edited = c.patch(f"/api/comments/{summary}", json={"bodyMarkdown": text})
        # the outside review: the heading is edited away
        assert edited.status_code == 200, (n, edited.text)
    as_owner = str(c.get(f"/api/tickets/{world.inside}/history").json())
    assert (
        "secret-changed" in as_owner and "secret-second" in as_owner or "secret-first" in as_owner
    )  # the owner sees them
    # Outside review r3/r4: the heading was removed BEFORE the migration; its backfill (the statement of 074, run
    # again on an empty table) finds the summary in the edits' history; then it is edited and deleted
    migration = Path(__file__).parents[1] / "src/crewhub_loops/db/migrations/074_agent_reader.sql"
    backfill = migration.read_text().split("-- BACKFILL")[1]
    backfill = backfill[backfill.index("INSERT") :]
    world.as_owner()
    for step in ("deleted", "edited"):
        with world.db.write() as conn:
            conn.execute("DELETE FROM grill_summaries")
            conn.execute(backfill)
        found = {r["comment_id"] for r in world.db.query("SELECT * FROM grill_summaries")}
        assert summary in found and mine in found  # a person's look-alike errs on hiding
        if step == "deleted":
            c.delete(f"/api/comments/{summary}")  # after the backfill: its delete is hidden too
        else:
            world.as_key()
            h2 = str(c.get(f"/api/tickets/{world.inside}/history", headers=h).json()) + str(
                c.get(f"/api/tickets/{world.inside}/comments", headers=h).json()
            )
            assert "secret-" not in h2
    # CL-411: the filter asks `grill_summaries` and nothing else: no query of the history or of the comments
    # per request, and a look-alike a person writes AFTER the backfill (then edits away) is listed by the write
    # CL-411 (outside review r1): a writer that never calls a Python helper (a raw INSERT, the way the old importer wrote)
    # is covered by the database: a summary imported AFTER the migrations is listed by the trigger and a reader never sees it
    with world.db.write() as conn:
        conn.execute(
            "INSERT INTO comments (id, ticket_id, parent_id, root_id, author_id, kind, body_json, body_text, created_at)"
            f" VALUES ('cm_IMPORTED', ?, NULL, 'cm_IMPORTED', '{OWNER_ID}', 'normal', '{{}}', 'Answers to the questions: imported-secret', ?)",
            (
                world.db.query_one("SELECT id FROM tickets WHERE key = ?", (world.inside,))["id"],
                "2026-10-15T00:00:00Z",
            ),
        )
    assert (
        world.db.query_one("SELECT 1 FROM grill_summaries WHERE comment_id = 'cm_IMPORTED'")
        is not None
    )
    with (
        world.db.write() as conn
    ):  # an UPDATE to a heading is listed too, and an edit away keeps the row
        conn.execute("UPDATE comments SET body_text = 'plain now' WHERE id = 'cm_IMPORTED'")
    assert (
        world.db.query_one("SELECT 1 FROM grill_summaries WHERE comment_id = 'cm_IMPORTED'")
        is not None
    )
    # ONE source of the headings: the trigger's literals are the Python tuple, and the server's own titles start with them
    from crewhub_loops.domain import comments as comments_service
    from crewhub_loops.domain import grill

    sql = (
        Path(__file__).parents[1] / "src/crewhub_loops/db/migrations/076_grill_summaries_again.sql"
    ).read_text()
    trigger = sql[sql.index("CREATE TRIGGER trg_comments_summary_ins") :]
    assert all(f"= '{prefix}'" in trigger for prefix in comments_service.ANSWERS_SUMMARY_PREFIXES)
    assert all(
        f"substr(NEW.body_text, 1, {len(prefix)})" in trigger
        for prefix in comments_service.ANSWERS_SUMMARY_PREFIXES
    )
    assert all(
        title.startswith(comments_service.ANSWERS_SUMMARY_PREFIXES)
        for title in grill.SUMMARY_TITLES
    )
    world.as_owner()
    late = c.post(
        f"/api/tickets/{world.inside}/comments",
        json={"bodyMarkdown": "Answers to the questions: late-secret"},
    ).json()["comment"]["id"]
    c.patch(f"/api/comments/{late}", json={"bodyMarkdown": "late-secret, heading removed"})
    sql: list[str] = []
    with world.db.exclusive("test: trace every statement of one call") as raw:
        raw.set_trace_callback(sql.append)
    from crewhub_loops.domain import comments as comments_service

    inside_id = world.db.query_one("SELECT id FROM tickets WHERE key = ?", (world.inside,))["id"]
    hidden = comments_service.reader_hidden_ids(world.db, inside_id)
    with world.db.exclusive("test: stop the trace") as raw:
        raw.set_trace_callback(None)
    assert late in hidden and summary in hidden and mine in hidden
    assert not any("ticket_history" in q or "substr(" in q for q in sql), (
        sql
    )  # no scan of the history or of the texts
    assert any("grill_summaries" in q for q in sql)  # the table is what is asked
    world.as_key()
    seen = str(c.get(f"/api/tickets/{world.inside}/history", headers=h).json()) + str(
        c.get(f"/api/tickets/{world.inside}/comments", headers=h).json()
    )
    assert (
        "secret-" not in seen
        and "Answers to the" not in seen
        and "late-secret" not in seen
        and "imported-secret" not in seen
    )
    assert "anybody may read, edited" in seen  # an ordinary comment's edit stays


def test_a_reader_get_schedules_no_link_refresh(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class Spy:
        def refresh_stale_in_background(self, ticket_id: str) -> None:
            calls.append(ticket_id)

    monkeypatch.setattr("crewhub_loops.api.routers.tickets.get_service", lambda state: Spy())
    world.client.get(f"/api/tickets/{world.inside}", headers=world.reader())
    assert calls == []  # the builder's early return: no fetch out, no write
    world.as_owner()
    world.client.get(f"/api/tickets/{world.inside}")
    assert len(calls) == 1


def test_a_public_route_with_the_key_is_paced_and_logged_and_a_flood_writes_no_row(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.app.state.chl.settings.reader_requests_per_min = 2  # type: ignore[attr-defined]
    c, h = world.client, world.reader()
    answers = [c.get("/api/health", headers=h).status_code for _ in range(6)]
    assert answers == [403, 403, 429, 429, 429, 429]
    assert (
        world.db.query_one("SELECT count(*) AS n FROM reader_reads")["n"] == 2
    )  # past the pace no row: the log cannot grow by a flood
    assert (
        len([r for r in caplog.records if "reader pace" in r.getMessage()]) == 1
    )  # and one line says so, not one per refusal


def test_the_log_is_kept_30_days_for_every_reader_and_the_pacer_forgets_idle_keys(
    world: World,
) -> None:
    from crewhub_loops.auth.agents import READER_WINDOW_S, ReaderPacer
    from crewhub_loops.domain import reader_log

    with (
        world.db.write() as conn
    ):  # an agent whose keys are gone: its old rows still expire, whoever asks
        conn.execute(
            "INSERT INTO reader_reads (ts, agent_id, fingerprint, method, route, status) VALUES ('2020-01-01T00:00:00.000Z', 'grok', 'aaaaaaaaaaaa', 'GET', '/x', 200)"
        )
    assert reader_log.prune(world.db) == 1
    with world.db.write() as conn:  # and with the watchdog off: the first row of an hour prunes too
        conn.execute(
            "INSERT INTO reader_reads (ts, agent_id, fingerprint, method, route, status) VALUES ('2020-01-01T00:00:00.000Z', 'grok', 'aaaaaaaaaaaa', 'GET', '/x', 200)"
        )
    reader_log._pruned_at = -1e9
    reader_log.record(
        world.db,
        agent_id="grok",
        fingerprint="b" * 12,
        method="GET",
        route="/y",
        project=None,
        status=200,
    )
    reader_log.flush(world.db)
    assert world.db.query_one("SELECT count(*) AS n FROM reader_reads WHERE ts < '2021'")["n"] == 0
    clock = [0.0]
    pacer = ReaderPacer(lambda: clock[0])
    assert pacer.take("old-key", 5) is None
    clock[0] += READER_WINDOW_S + 1
    assert pacer.take("new-key", 5) is None
    assert list(pacer._seen) == ["new-key"]  # a rotated key leaves nothing behind


def test_grill_and_comments_have_one_read_rule_for_a_non_member_agent_and_a_reader_key(
    world: World,
) -> None:
    """CL-253 (outside review r1 P1): `answerBody` on the grill route adds nothing the comments route does not already say. An ordinary agent key that is not a member of the project reads the rich answer through
    BOTH routes (neither is membership-gated for it: the same rule, no new one); a reader key (the external bot) is refused the grill route and never sees an answer in the comments, and a ticket outside
    its projects is missing for it."""
    c, h = world.client, world.reader()
    rich = {
        "v": 1,
        "profile": "ticket",
        "doc": {
            "type": "doc",
            "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": "confidential-link"}]}
            ],
        },
    }
    world.as_owner()
    for key in (world.inside, world.outside):
        world.app.dependency_overrides[current_principal] = lambda: LEAD
        assert c.post(f"/api/tickets/{key}/grill", json={"questions": ["Q?"]}).status_code == 201
        world.as_owner()
        assert c.post(f"/api/tickets/{key}/grill/1/answer", json={"body": rich}).status_code == 200
    stranger = Principal(
        id="reach-lead", kind="agent", display_name="reach-lead", via="key", agent_role="lead"
    )
    world.app.dependency_overrides[current_principal] = lambda: (
        stranger
    )  # an agent of another project, not a reader
    for key in (world.inside, world.outside):
        grill = c.get(f"/api/tickets/{key}/grill")
        comments = c.get(f"/api/tickets/{key}/comments")
        assert (grill.status_code, comments.status_code) == (200, 200)
        assert (
            "confidential-link" in grill.text and "confidential-link" in comments.text
        )  # the SAME exposure on both routes
    world.as_key()  # the reader key: the exact route table and the member projects
    assert c.get(f"/api/tickets/{world.inside}/grill", headers=h).status_code == 403
    assert c.get(f"/api/tickets/{world.outside}/grill", headers=h).status_code == 403
    inside = c.get(f"/api/tickets/{world.inside}/comments", headers=h)
    assert inside.status_code == 200 and "confidential-link" not in inside.text
    assert (
        c.get(f"/api/tickets/{world.outside}/comments", headers=h).status_code == 404
    )  # outside = missing
