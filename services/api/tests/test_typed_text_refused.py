"""CL-624 step 3: a TYPED comment, ticket body or title that the one rule refuses is answered 422 `text_key_like`, with the KIND and the
PLACE, never the value. The check is the `check_typed` callback a typed route hands to the ONE domain function that owns the write's
transaction, run LAST in that transaction's body (`judged_last`): every answer of today comes first, and a refusal rolls the whole
transaction back. An automatic writer never passes it. In memory, the real app; every key-shaped value is invented and spelled in pieces
(no key-shaped text in this file)."""

import ast
import json
import logging
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api import refusals
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import automation_run, consistency, typed_text
from crewhub_loops.domain.agent_validation import text_key_like
from crewhub_loops.domain.features import MILESTONES
from crewhub_loops.richtext.sanitize import sanitize_doc
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from project_place import member
from test_consistency import NOW, seeded, switch_comments, ticket
from test_copied_text_redact import BASE62, JWT, OWN, SHA40

CONFIG = Path(__file__).resolve().parents[3] / "config"
SRC = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
STRANGER = Principal(
    id="stranger", kind="user", display_name="Stranger", via="session", role="member"
)  # #1637: a principal that does NOT exist in this test's world (not in the tests' seed)
LEAD = Principal(
    id="loop-lead", kind="agent", display_name="loop-lead", via="key", agent_role="lead"
)
OTHER = Principal(
    id="letters-lead", kind="agent", display_name="letters-lead", via="key", agent_role="lead"
)
VENDOR = "xo" + "xb-1234567"  # invented: a vendor shape
KINDS = {"own_key": OWN[0], "vendor_key": VENDOR, "sign_in_token": JWT, "secret_run": BASE62}


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("typed")
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with (
        record_in_memory_for_module_app(),
        TestClient(app, base_url="http://localhost", headers={"origin": settings.public_url}) as c,
    ):
        assert not list(tmp.rglob("write-boundary.db*"))
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def state(client: TestClient) -> Any:
    return client.app.state.chl  # type: ignore[attr-defined]


def refused(response: Any, field: str, kind: str, part: str = "text") -> None:
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "text_key_like"
    assert error["detail"] == {"field": field, "part": part, "kind": kind}


def windows(value: str, size: int = 6) -> list[str]:
    return [value[i : i + size] for i in range(len(value) - size + 1)]


def new_ticket(client: TestClient, title: str = "A plain ticket", **extra: Any) -> dict[str, Any]:
    as_(client, OWNER)
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": title, **extra})
    assert made.status_code == 201, made.text
    return made.json()["ticket"]


def upload(client: TestClient, name: str) -> str:
    as_(client, OWNER)
    done = client.post("/api/attachments", files={"file": (name, b"plain words", "text/plain")})
    assert done.status_code == 201, done.text
    return str(done.json()["attachment"]["id"])


@pytest.fixture(scope="module")
def world(client: TestClient) -> dict[str, Any]:
    """One ticket (the lead's), a comment of the owner, a grill round, a milestone."""
    t = new_ticket(client, assigneeId="loop-lead")
    mine = client.post(f"/api/tickets/{t['key']}/comments", json={"bodyMarkdown": "mine"}).json()[
        "comment"
    ]
    db = state(client).db
    with db.write() as conn:  # the milestones feature, switched on as its owner would
        project = conn.execute("SELECT id FROM projects WHERE slug = 'crewhub-loops'").fetchone()[0]
        conn.execute(
            f"INSERT OR REPLACE INTO project_features (project_id, key, value, revision, updated_at, updated_by) VALUES (?, ?, 'true', 1, ?, '{OWNER_ID}')",
            (project, MILESTONES, now_iso()),
        )
    milestone = client.post("/api/projects/crewhub-loops/milestones", json={"title": "M1"})
    assert milestone.status_code == 201, milestone.text
    as_(client, LEAD)
    asked = client.post(
        f"/api/tickets/{t['key']}/grill", json={"questions": ["Which one?", "And this?"]}
    )
    assert asked.status_code == 201, asked.text
    as_(client, OWNER)
    return {"ticket": t, "comment": mine, "milestone": milestone.json()["milestone"]["id"]}


def snapshot(client: TestClient) -> dict[str, list[tuple[Any, ...]]]:
    """EVERY table's rows (the counters, the bindings and the revisions are rows too), and SQLite's own `sqlite_sequence` (the counter of
    the events, the one table the name filter used to leave out)."""
    db = state(client).db
    names = [
        r["name"]
        for r in db.query(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND (name NOT LIKE 'sqlite_%' OR name = 'sqlite_sequence')"
        )
    ]
    assert "sqlite_sequence" in names  # the counter is part of what is compared
    return {n: sorted(map(tuple, db.query(f'SELECT * FROM "{n}"')), key=repr) for n in names}  # noqa: S608 - names from sqlite_master


# The typed roads: (who, method, path, json, field, kind) built from the world. Each carries a key-shaped text; the ticket-creation and
# comment rows also bind an upload and (creation) a link, so a rollback has bindings and links to undo.
ROADS: dict[str, Callable[[TestClient, dict[str, Any]], tuple[Principal, str, str, dict[str, Any], str, str]]] = {
    "comment": lambda c, w: (
        OWNER, "POST", f"/api/tickets/{w['ticket']['key']}/comments",
        {"bodyMarkdown": f"see {VENDOR}", "attachmentIds": [upload(c, "notes.txt")]}, "comment", "vendor_key",
    ),
    "comment_edit": lambda c, w: (OWNER, "PATCH", f"/api/comments/{w['comment']['id']}", {"bodyMarkdown": f"now {OWN[1]}"}, "comment", "own_key"),
    "ticket_create": lambda c, w: (
        OWNER, "POST", "/api/tickets",
        {"project": "crewhub-loops", "title": "ok", "bodyMarkdown": f"see {JWT}", "attachmentIds": [upload(c, "plan.txt")],
         "links": [{"text": "https://example.com/a"}]},
        "description", "sign_in_token",
    ),
    "ticket_edit": lambda c, w: (
        OWNER, "PATCH", f"/api/tickets/{w['ticket']['key']}",
        {"version": c.get(f"/api/tickets/{w['ticket']['key']}").json()["ticket"]["version"], "title": f"x {BASE62}"}, "title", "secret_run",
    ),
    "quick_ask": lambda c, w: (OWNER, "POST", "/api/quick-ask", {"target": "crewhub-loops", "text": f"is {VENDOR} ok?"}, "question", "vendor_key"),
    "held_ticket": lambda c, w: (OWNER, "POST", f"/api/milestones/{w['milestone']}/tickets/new", {"title": f"Use {OWN[2]}"}, "title", "own_key"),
    "grill_question": lambda c, w: (
        LEAD, "POST", f"/api/tickets/{w['ticket']['key']}/grill", {"questions": [{"question": "Which?", "options": ["a", JWT]}]},
        "question", "sign_in_token",
    ),
    "grill_answer": lambda c, w: (OWNER, "POST", f"/api/tickets/{w['ticket']['key']}/grill/2/answer", {"text": f"this {BASE62}"}, "answer", "secret_run"),
}  # fmt: skip


@pytest.mark.parametrize("road", list(ROADS))
def test_each_typed_road_refuses_every_table_no_counter_nothing_seen_or_told(
    client: TestClient, world: dict[str, Any], road: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    who, method, path, body, field, kind = ROADS[road](client, world)
    ran: list[object] = []

    def fake_run(tx: object) -> None:
        ran.append(tx)

    monkeypatch.setattr(automation_run, "run", fake_run)
    bus = state(client).bus
    before, told = snapshot(client), bus._version
    as_(client, who)
    refused(client.request(method, path, json=body), field, kind)
    as_(client, OWNER)
    assert (
        snapshot(client) == before
    )  # every row of every table: tickets, comments, history, events, deliveries, bindings, counters
    assert bus._version == told and ran == []  # the bus and the automations saw nothing


def test_the_comment_road_names_each_of_the_four_kinds_and_a_link(
    client: TestClient, world: dict[str, Any]
) -> None:
    key = world["ticket"]["key"]
    for kind, value in KINDS.items():
        refused(
            client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": f"see {value} here"}),
            "comment",
            kind,
        )
    link = client.post(
        f"/api/tickets/{key}/comments",
        json={"bodyMarkdown": f"[the doc](https://h.example.com/?t={BASE62})"},
    )
    refused(link, "comment", "secret_run", "link")


def test_everyday_ids_pass_through_a_real_road(client: TestClient, world: dict[str, Any]) -> None:
    key = world["ticket"]["key"]
    for text in (
        f"commit {SHA40}",
        "id 123e4567-e89b-12d3-a456-426614174000",
        "file state-20261112-073823-pre-e38bfe28.json",
        "/home/user/Work/project.worktrees/dev-5/services/api/src/module.py",
        f"https://docs.example.com/document/d/{BASE62}/edit",  # the rule change: a long id in a link's path
    ):
        assert (
            client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": text}).status_code
            == 201
        ), text


def test_every_answer_of_today_comes_first(client: TestClient, world: dict[str, Any]) -> None:
    """The check is the LAST thing of the transaction: 400/403/404/409 of today win, with a key-shaped text in the request."""
    t = new_ticket(client, assigneeId="loop-lead")
    key = t["key"]
    mine = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "mine"}).json()[
        "comment"
    ]
    rows: list[tuple[int, Any]] = [
        (404, client.post("/api/tickets/XX-999/comments", json={"bodyMarkdown": VENDOR})),
        (
            400,
            client.post(
                f"/api/tickets/{key}/comments",
                json={"bodyMarkdown": VENDOR, "attachmentIds": ["at_ABCDEFGHJKMN"]},
            ),
        ),
        (
            409,
            client.patch(
                f"/api/tickets/{key}", json={"version": t["version"] - 1, "title": VENDOR}
            ),
        ),  # a stale version
        (
            404,
            client.post(
                "/api/tickets",
                json={"project": "crewhub-loops", "title": VENDOR, "run": "sr_ABCDEF"},
            ),
        ),  # no such run
    ]
    parent = new_ticket(client)
    db = state(client).db
    project_id = db.query_one("SELECT id FROM projects WHERE slug = 'crewhub-loops'")["id"]  # type: ignore[index]
    with (
        db.write() as conn
    ):  # one task of the lead that may make a report only, and three runs of it
        conn.execute(
            "INSERT INTO scheduled_tasks (id, project_id, name, state, agent, instruction, schedule_json, may_produce_json,"
            " created_by, created_at, updated_by, updated_at) VALUES ('st_typed', ?, 'typed', 'on', 'loop-lead', 'x', '{}', '[\"report\"]',"
            f" '{OWNER_ID}', ?, '{OWNER_ID}', ?)",
            (project_id, now_iso(), now_iso()),
        )
        for run_id, run_state in (("sr_TYPEDRUN", "running"), ("sr_TYPEDOVER", "done")):
            conn.execute(
                "INSERT INTO scheduled_task_runs (id, task_id, project_id, due_at, state) VALUES (?, 'st_typed', ?, ?, ?)",
                (run_id, project_id, run_id, run_state),
            )
    with (
        db.write() as conn
    ):  # the parent's lifetime subtask numbers are used up (the last one is closed)
        p = conn.execute(
            "SELECT id, project_id, number FROM tickets WHERE key = ?", (parent["key"],)
        ).fetchone()
        conn.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by, created_at, updated_at, status_changed_at,"
            f" parent_id, sub_number) VALUES ('tk_sub999', ?, ?, ?, 's', 'task', 'done', '{OWNER_ID}', ?, ?, ?, ?, 999)",
            (
                f"{parent['key']}.999",
                p[1],
                -(p[2] * 1000 + 999),
                now_iso(),
                now_iso(),
                now_iso(),
                p[0],
            ),
        )
    rows.append(
        (
            409,
            client.post(
                "/api/tickets",
                json={"project": "crewhub-loops", "parent": parent["key"], "title": VENDOR},
            ),
        )
    )
    as_(
        client, LEAD
    )  # the run's own agent: a run that exists but may not make tickets, and one that is over
    new = {"project": "crewhub-loops", "title": VENDOR}
    rows += [
        (
            403,
            client.post("/api/tickets", json={**new, "run": "sr_TYPEDRUN"}),
        ),  # the task lists a report only
        (
            409,
            client.post("/api/tickets", json={**new, "run": "sr_TYPEDOVER"}),
        ),  # the run is not running
    ]
    as_(client, OWNER)
    rows += [
        (
            400,
            client.post("/api/tickets", json={**new, "labels": ["lb_nothere"]}),
        ),  # a label that does not exist
        (
            400,
            client.post("/api/tickets", json={**new, "ruleOverrides": {"no_such_rule": True}}),
        ),  # an unknown rule
    ]
    as_(client, OWNER)
    member(
        client, OTHER.id
    )  # its roles allow each of these: the refusals are about the thing itself
    as_(client, OTHER)
    rows += [
        (
            403,
            client.patch(f"/api/comments/{mine['id']}", json={"bodyMarkdown": VENDOR}),
        ),  # not the author
        (
            403,
            client.patch(f"/api/tickets/{key}", json={"version": t["version"], "title": VENDOR}),
        ),  # may not edit text
        (
            403,
            client.post(f"/api/tickets/{key}/grill", json={"questions": [VENDOR]}),
        ),  # may not ask
    ]
    as_(client, LEAD)
    assert (
        client.post(f"/api/tickets/{key}/grill", json={"questions": ["Which?", "And?"]}).status_code
        == 201
    )
    rows.append(
        (403, client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": VENDOR}))
    )  # only a person answers
    as_(client, OWNER)
    assert (
        client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": "mine, held"}).status_code
        == 200
    )
    as_(client, STRANGER)
    stranger = client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": VENDOR})
    rows.append((403, stranger))  # another person's unsent answer
    assert (
        stranger.json()["error"]["message"] == "Only a person answers a grill"
    )  # #1637: refused as a principal that does not exist, not by the author check
    as_(client, OWNER)
    with db.write() as conn:  # a running identity migration freezes the owner
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('identity_freeze', ?, ?)",
            (json.dumps({"ids": [OWNER_ID]}), now_iso()),
        )
    rows.append((409, client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": VENDOR})))
    with db.write() as conn:
        conn.execute("DELETE FROM meta WHERE key = 'identity_freeze'")
    assert [(want, r.status_code) for want, r in rows] == [(want, want) for want, _ in rows], [
        r.text for _, r in rows
    ]
    assert not any(r.json()["error"]["code"] == "text_key_like" for _, r in rows)


def test_an_old_row_holding_such_a_text_stays_editable_and_movable(client: TestClient) -> None:
    t = new_ticket(client)
    db = state(client).db
    with db.write() as conn:  # a row stored before the rule (written straight, as an old row is)
        conn.execute(
            "UPDATE tickets SET body_text = ?, body_json = NULL WHERE key = ?",
            (f"old {VENDOR}", t["key"]),
        )
    key = t["key"]
    edited = client.patch(
        f"/api/tickets/{key}", json={"version": t["version"], "title": "A new title"}
    )
    assert edited.status_code == 200, edited.text  # only what is SENT is judged
    moved = client.post(
        f"/api/tickets/{key}/move",
        json={"version": edited.json()["ticket"]["version"], "status": "planned", "afterId": None},
    )
    assert moved.status_code == 200, moved.text
    assigned = client.patch(
        f"/api/tickets/{key}",
        json={"version": moved.json()["ticket"]["version"], "assigneeId": "loop-lead"},
    )
    assert assigned.status_code == 200, assigned.text


def test_a_single_choice_button_sends_a_copied_label(client: TestClient) -> None:
    """Outside review r1 P2-5: an old question with a key-shaped STORED option can be answered by that option; other key-shaped words cannot."""
    key = new_ticket(client, assigneeId="loop-lead")["key"]
    as_(client, LEAD)
    assert (
        client.post(
            f"/api/tickets/{key}/grill",
            json={"questions": [{"question": "Which?", "options": ["a", "b"]}]},
        ).status_code
        == 201
    )
    db = state(client).db
    with db.write() as conn:  # an option stored before the rule
        conn.execute(
            "UPDATE ticket_grill SET options = ? WHERE ticket_id = (SELECT id FROM tickets WHERE key = ?)",
            (json.dumps(["a", VENDOR]), key),
        )
    as_(client, OWNER)
    refused(
        client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": f"my own {OWN[0]}"}),
        "answer",
        "own_key",
    )
    assert (
        client.post(f"/api/tickets/{key}/grill/1/answer", json={"text": VENDOR}).status_code == 200
    )


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            {"bodyMarkdown": VENDOR}, id="rich-answer-equal-to-own-label-is-judged-by-design"
        ),
        pytest.param({"text": OWN[2]}, id="label-of-another-question-is-judged"),
    ],
)
def test_a_copied_label_is_exempt_only_as_the_plain_text_of_its_own_question(
    client: TestClient, body: dict[str, str]
) -> None:
    """The exemption is for the plain `text` a single-choice button sends. A RICH answer (its whole body_text is judged as the net, which the exemption never covers) and
    the label of ANOTHER question are typed words: refused, though each equals a stored label."""
    key = new_ticket(client, assigneeId="loop-lead")["key"]
    as_(client, LEAD)
    asked = client.post(
        f"/api/tickets/{key}/grill",
        json={
            "questions": [
                {"question": "One?", "options": ["a", "b"]},
                {"question": "Two?", "options": ["c", "d"]},
            ]
        },
    )
    assert asked.status_code == 201, asked.text
    with (
        state(client).db.write() as conn
    ):  # options stored before the rule: question 1 holds the vendor shape, question 2 an own key
        for position, options in ((1, ["a", VENDOR]), (2, ["c", OWN[2]])):
            conn.execute(
                "UPDATE ticket_grill SET options = ? WHERE position = ? AND ticket_id = (SELECT id FROM tickets WHERE key = ?)",
                (json.dumps(options), position, key),
            )
    as_(client, OWNER)
    answered = client.post(f"/api/tickets/{key}/grill/1/answer", json=body)
    refused(answered, "answer", "vendor_key" if "bodyMarkdown" in body else "own_key")


def test_the_refusal_leaves_no_piece_of_the_value_anywhere_and_is_logged(
    client: TestClient,
    world: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = world["ticket"]["key"]
    # the earlier refusals of this module used up the second's lines of the refusal log
    monkeypatch.setattr(refusals, "LINES_PER_SECOND", 10_000)
    with caplog.at_level(logging.DEBUG):
        response = client.post(
            f"/api/tickets/{key}/comments", json={"bodyMarkdown": f"see {BASE62}"}
        )
    refused(response, "comment", "secret_run")
    events = " ".join(
        str(r["payload"]) for r in state(client).db.query("SELECT payload FROM events")
    )
    for window in windows(BASE62):
        assert window not in response.text and window not in caplog.text and window not in events, (
            window
        )
    lines = [r.getMessage() for r in caplog.records if r.name == "crewhub_loops.api.refused"]
    assert any(
        "POST /api/tickets/{ref}/comments" in line and "422" in line and "text_key_like" in line
        for line in lines
    ), lines


def test_one_place_names_its_first_kind_over_all_pieces_and_the_net_comes_last(
    client: TestClient, world: dict[str, Any]
) -> None:
    for pieces in (
        (BASE62, VENDOR),
        (VENDOR, BASE62),
    ):  # outside review r1 P3-6: the order of the pieces does not matter
        with pytest.raises(typed_text.TypedTextRefusedError) as raised:
            typed_text.check_typed(typed_text.plain("question", *pieces))(())
        assert raised.value.detail == {"field": "question", "part": "text", "kind": "vendor_key"}
    doc = {  # outside review r1 P2-4: through the REAL sanitiser: its body_text holds the alt, and the net must not name it as text
        "type": "doc",
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "a picture"}]},
            {
                "type": "image",
                "attrs": {"src": "/api/attachments/at_ABCDEFGHJKMN/raw", "alt": f"shot {VENDOR}"},
            },
        ],
    }
    clean = sanitize_doc(doc)
    with pytest.raises(typed_text.TypedTextRefusedError) as raised:
        typed_text.check_typed(typed_text.rich("comment", clean.doc, clean.body_text))(())
    assert raised.value.detail == {"field": "comment", "part": "image_text", "kind": "vendor_key"}
    named = upload(client, f"{OWN[0]}.txt")  # an attached file's name, through the real road
    file_doc = {
        "type": "doc",
        "content": [{"type": "fileAttachment", "attrs": {"attachmentId": named}}],
    }
    sent = client.post(
        f"/api/tickets/{world['ticket']['key']}/comments",
        json={"body": {"v": 1, "profile": "ticket", "doc": file_doc}},
    )
    refused(sent, "comment", "own_key", "file_name")


def test_the_hourly_check_still_writes_a_comment_that_names_an_agent_with_a_vendor_shaped_name() -> (
    None
):
    """The reason the check is not in the shared write functions: an agent's name may have a vendor shape."""
    db = seeded()
    name = "s" + "k-abcdefghijklmnopqrstuv"  # a valid principal id, and a vendor shape for the rule
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, '2026-01-01T00:00:00Z')",
            (name, name),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, disabled) VALUES (?, 'acme', 'lead', 1)",
            (name,),
        )
    consistency.run_if_due(db, None, NOW, owner_user_id=OWNER_ID)  # the first run only stores
    switch_comments(db, "on")
    ticket(db, 9, "in_progress", name)  # a ticket held by the switched-off agent
    consistency.run_if_due(db, None, NOW + timedelta(hours=2), owner_user_id=OWNER_ID)
    written = db.query_one("SELECT body_text FROM comments WHERE ticket_id = 't9'")
    assert written is not None and name in str(written["body_text"])
    assert text_key_like(
        str(written["body_text"])
    )  # the typed rule WOULD refuse it: it is never asked here


# The guard (threat model: an honest mistake, a new typed route that forgets the check, not hostile code). The invariant: the functions
# that OWN a write transaction and take `check_typed` are exactly the seven named; every typed route passes it to one of them; no inner
# `_in_tx` function and no automatic writer has or passes it; the refusal is raised only by the callback.
OWNERS = {
    ("domain/comments.py", "create_comment"),
    ("domain/comments.py", "update_comment"),
    ("domain/tickets.py", "create_ticket"),
    ("domain/tickets.py", "update_ticket"),
    ("domain/grill.py", "post_questions"),
    ("domain/grill.py", "answer"),
    ("domain/milestone_members.py", "create_held_ticket"),
}
TYPED_ROUTES = {
    ("api/routers/comments.py", "create_comment"),
    ("api/routers/comments.py", "patch_comment"),
    ("api/routers/tickets.py", "create_ticket"),
    ("api/routers/tickets.py", "patch_ticket"),
    ("api/routers/quick_ask.py", "quick_ask"),
    ("api/routers/milestone_members.py", "create_held_ticket"),
    ("api/routers/grill.py", "post_grill"),
    ("api/routers/grill.py", "answer_grill"),
}
AUTOMATIC = (
    "domain/consistency.py", "domain/automation_quiet.py", "domain/automation_run.py", "domain/releases.py", "domain/release_actions.py",
    "domain/tutorial.py", "plugins/context.py", "domain/deliveries.py", "seed/features.py",
)  # fmt: skip
WRITES = {
    "create_comment",
    "update_comment",
    "create_ticket",
    "update_ticket",
    "create_held_ticket",
    "post_questions",
    "answer",
}
SERVICES = {"comment_service", "ticket_service", "members", "grill_service"}


def _functions(text: str) -> Iterator[tuple[ast.FunctionDef, list[ast.Call]]]:
    """Each function of a file with the calls in its OWN body (nested functions are yielded on their own): one pass over the tree."""

    def visit(
        node: ast.AST, calls: list[ast.Call]
    ) -> Iterator[tuple[ast.FunctionDef, list[ast.Call]]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef):
                own: list[ast.Call] = []
                yield from visit(child, own)
                yield child, own
            else:
                if isinstance(child, ast.Call):
                    calls.append(child)
                yield from visit(child, calls)

    yield from visit(ast.parse(text), [])


def test_the_guard() -> None:
    """The files it scans: EVERY file under `api/routers/` and `domain/` (not only the ones named above), so a NEW router or domain file that calls a
    write function, or takes `check_typed`, is found and fails until it is added to the sets. To stay fast, the TEXT of each file is read first and
    only a file that holds a name that can matter is parsed: the PRE-FILTER IS BY NAME (a plain substring test). A router matters when its text
    holds `check_typed`, `create_ticket` or a name of `SERVICES` (the only calls the loop judges); a domain file only when it holds `check_typed` (a write there is judged by the
    callback alone). Not found: a write reached through another name than `WRITES`/`SERVICES` (a new service object, a renamed function), and
    a file outside those two folders."""
    taking: set[tuple[str, str]] = set()
    passing: set[tuple[str, str]] = set()
    inner_taking: list[str] = []
    texts = {p: p.read_text() for p in SRC.rglob("*.py")}  # every file of the source, read once
    names = (
        "check_typed",
        "create_ticket",
        *SERVICES,
    )  # the names the loop below acts on: a call on a service object, or `create_ticket`
    for rel in sorted(
        str(p.relative_to(SRC))
        for folder in ("api/routers", "domain")
        for p in (SRC / folder).rglob("*.py")
        if any(n in texts[p] for n in (names if folder == "api/routers" else names[:1]))
    ):  # every file of the two folders is read as text, only the ones with a name that can matter are parsed
        for fn, calls in _functions(texts[SRC / rel]):
            if any(a.arg == "check_typed" for a in fn.args.kwonlyargs):
                taking.add((rel, fn.name))
                if fn.name.endswith("_in_tx"):
                    inner_taking.append(fn.name)
            for call in calls:
                if any(k.arg == "check_typed" for k in call.keywords):
                    passing.add((rel, fn.name))
                func = call.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                on_service = (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id in SERVICES
                )
                if (
                    rel.startswith("api/routers/")
                    and name in WRITES
                    and (on_service or name == "create_ticket")
                ):
                    assert (rel, fn.name) in TYPED_ROUTES, (
                        f"{rel}:{fn.name} writes a comment or a ticket: add it to TYPED_ROUTES"
                    )
    assert taking == OWNERS, taking ^ OWNERS
    assert inner_taking == []  # the shared inner `_in_tx` functions do not take it
    assert passing == TYPED_ROUTES, (
        passing ^ TYPED_ROUTES
    )  # the owners call `judged_last`, never hand it on
    for rel in AUTOMATIC:  # a text search is enough: these files must not name the callback at all
        text = texts[SRC / rel]
        assert "check_typed" not in text and "judged_last" not in text, rel
    raisers = [p for p, text in texts.items() if "TypedTextRefusedError(" in text]
    assert raisers == [SRC / "domain" / "typed_text.py"]
