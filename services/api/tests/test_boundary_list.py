"""CL-315: the list of agents that the owner sees before the write boundary goes to `on`, and that
`on` is bound to it. In memory, through the real routes."""

import ast
import hashlib
import re
import sqlite3
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import crewhub_loops
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, install_error_handlers
from crewhub_loops.api.routers import inventory, write_boundary
from crewhub_loops.api.security import HostOriginGuard
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import boundary_list, features, project_access
from crewhub_loops.domain.tickets import create_ticket_in_tx
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import iso_after, parse_iso

OWNER = Principal("ada", "user", "Ada", "session", role="admin")
FLAG = "/api/features/global/agent_write_boundary"
LIST = "/api/write-boundary/before-on"
ORIGIN = {"Origin": "http://testserver"}
SRC = Path(crewhub_loops.__file__).parent


def _client(db: Database, who: Principal = OWNER) -> TestClient:
    app = FastAPI()
    app.state.chl = AppState(Settings.model_construct(owner_user_id="ada"), db, Bus())
    app.include_router(write_boundary.router)
    app.include_router(inventory.router)
    app.dependency_overrides[current_principal] = lambda: who
    install_error_handlers(app)
    guarded = HostOriginGuard(app, hosts=["testserver"], origins=[ORIGIN["Origin"]])
    return TestClient(guarded, headers=ORIGIN)


def _agent(conn: sqlite3.Connection, name: str, **more: int) -> None:
    conn.execute("INSERT INTO principals VALUES (?,'agent',?,'t')", (name, f"Agent {name}"))
    conn.execute(
        "INSERT INTO agents (principal_id,herdr_session,role,disabled,is_operator)"
        " VALUES (?,?,'lead',?,?)",
        (name, name, more.get("disabled", 0), more.get("operator", 0)),
    )


def _project(conn: sqlite3.Connection, n: int, lead: str = "leader") -> str:
    conn.execute(
        "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
        " VALUES (?,?,?,?,?,'t','t')",
        (f"p{n}", f"proj-{n}", f"P{n}", f"Project {n}", lead),
    )
    return f"p{n}"


def _ticket(conn: sqlite3.Connection, by: str, project: str, days_ago: float = 1) -> str:
    n = int(conn.execute("SELECT count(*) FROM tickets").fetchone()[0]) + 1
    at = iso_after(-days_ago * 86400)
    conn.execute(
        "INSERT INTO tickets (id,key,project_id,number,title,body_json,body_text,kind,status,"
        "priority,position,created_by,created_at,updated_at,status_changed_at)"
        " VALUES (?,?,?,?,'t','{}','','task','backlog','normal',?,?,?,?,?)",
        (f"t{n}", f"X-{n}", project, n, n, by, at, at, at),
    )
    return f"t{n}"


def _comment(
    conn: sqlite3.Connection, by: str, ticket: str, days_ago: float = 1, deleted: str | None = None
) -> None:
    n = int(conn.execute("SELECT count(*) FROM comments").fetchone()[0]) + 1
    conn.execute(
        "INSERT INTO comments (id,ticket_id,root_id,author_id,kind,body_json,body_text,created_at,"
        "deleted_at) VALUES (?,?,?,?,'normal','{}','x',?,?)",
        (f"c{n}", ticket, f"c{n}", by, iso_after(-days_ago * 86400), deleted),
    )


def _event(conn: sqlite3.Connection, by: str, project: str, kind: str, payload: str = "{}") -> None:
    conn.execute(
        "INSERT INTO events (ts,type,project_id,actor_id,payload) VALUES (?,?,?,?,?)",
        (iso_after(-86400), kind, project, by, payload),
    )


@pytest.fixture
def world(project_db: Database) -> Database:
    """`helper` commented twice in `p1`, where it is no member. `leader` leads both projects."""
    with project_db.write() as conn:
        _agent(conn, "helper")
        _agent(conn, "other")
        ticket = _ticket(conn, "leader", _project(conn, 1))
        _project(conn, 2)
        _comment(conn, "helper", ticket)
        _comment(conn, "helper", ticket)
    return project_db


def _list(client: TestClient) -> dict[str, Any]:
    got = client.post(LIST)
    assert got.status_code == 200, got.text
    body: dict[str, Any] = got.json()
    return body


def _set(client: TestClient, value: str, **more: Any) -> tuple[int, str | None]:
    revision = client.get(FLAG).json()["feature"]["revision"]
    got = client.put(FLAG, json={"value": value, "revision": revision, **more})
    body = got.json()
    if got.status_code == 200:
        assert body["feature"]["value"] == value
        return 200, None
    detail = body["error"].get("detail") or {}
    assert not re.search("helper|other|proj|Project", got.text)  # never a name in a refusal
    assert (client.get(FLAG).json()["feature"]["revision"]) == revision
    return got.status_code, detail.get("reason") or body["error"]["code"]


def _seen(body: dict[str, Any]) -> dict[str, Any]:
    return {"list": {"since": body["since"], "mark": body["mark"]}}


# The count of 23/12: 282 pairs of an agent and a project where it is no member, 270 that did
# nothing, and 12 pairs (4 agents, 7 projects) with 30 comments and 11 new tickets.
# (agent, project, comments, tickets)
PAIRS = (
    (0, 0, 5, 1), (0, 1, 1, 2), (0, 2, 3, 0), (0, 3, 2, 1), (1, 0, 4, 1), (1, 4, 0, 1),
    (1, 5, 6, 0), (2, 1, 1, 1), (2, 6, 2, 2), (3, 2, 1, 0), (3, 5, 3, 1), (3, 6, 2, 1),
)  # fmt: skip


def seed_shape(conn: sqlite3.Connection) -> None:
    """20 agents and 15 projects; 18 of the 300 pairs are a membership. `leader` leads all."""
    agents = [f"a{n}" for n in range(20)]
    for name in agents:
        _agent(conn, name)
    projects = [_project(conn, n) for n in range(15)]
    homes = [_ticket(conn, "leader", p) for p in projects]
    for n in range(18):
        pair = (agents[n + 2], projects[n % 8 + 7])
        conn.execute(
            "INSERT INTO agent_projects VALUES (?,?,'ada',?)", (*pair, iso_after(-90 * 86400))
        )
        _comment(conn, pair[0], homes[n % 8 + 7])  # a member that works: not on the list
    for a, p, comments, tickets in PAIRS:
        for n in range(comments):
            _comment(conn, agents[a], homes[p], 59.9 if n == 0 else 3)
        for _ in range(tickets):
            _ticket(conn, agents[a], projects[p])
    _comment(conn, "a9", homes[0], 60.1)  # just before the 60 days
    conn.execute("INSERT OR IGNORE INTO principals VALUES ('system','system','System','t')")
    _comment(conn, "system", homes[0])


def test_the_list_has_the_same_agents_and_numbers_as_the_count(project_db: Database) -> None:
    assert (len(PAIRS), len({p[0] for p in PAIRS}), len({p[1] for p in PAIRS})) == (12, 4, 7)
    assert (sum(p[2] for p in PAIRS), sum(p[3] for p in PAIRS)) == (30, 11)
    with project_db.write() as conn:
        seed_shape(conn)
    body = _list(_client(project_db))
    got = {(r["agentId"], r["projectSlug"], r["comments"], r["tickets"]) for r in body["rows"]}
    assert got == {(f"a{a}", f"proj-{p}", c, t) for a, p, c, t in PAIRS}
    assert len(body["rows"]) == 12 and body["apart"] == [] and body["days"] == 60
    assert all(r["otherChanges"] == 0 for r in body["rows"])


def test_on_wants_the_combinations_that_were_shown_and_no_more(world: Database) -> None:
    client = _client(world)
    shown = _list(client)
    assert [(r["agentId"], r["comments"]) for r in shown["rows"]] == [("helper", 2)]
    assert _set(client, "on") == (409, "list_needed")
    old = {"list": {"since": iso_after(-62 * 86400), "mark": shown["mark"]}}
    assert _set(client, "on", **old) == (409, "list_needed")
    with world.write() as conn:
        _comment(conn, "helper", "t1")  # one more on a line that is there: no other list
        _event(conn, "helper", "p1", "ticket.moved")
    assert _list(client)["rows"][0]["otherChanges"] == 1
    assert _set(client, "on", **_seen(shown)) == (200, None)
    assert _set(client, "log") == (200, None)
    with world.write() as conn:
        _ticket(conn, "other", "p1")
    assert _set(client, "on", **_seen(shown)) == (409, "list_changed")


def test_the_day_counts_only_in_the_words_of_the_server(world: Database) -> None:
    """The mark of an empty list with the right moment in another notation: `since` is compared as
    text, so that counted nothing and `on` went through."""
    client = _client(world)
    since = _list(client)["since"]
    at, empty = parse_iso(since), hashlib.sha256(b"[]").hexdigest()
    others = {
        at.astimezone(timezone(timedelta(hours=2))).isoformat(),  # another time zone
        at.astimezone(timezone(timedelta(hours=-5))).isoformat(),
        since.replace("Z", "+00:00"),
        since.replace("T", " "),
        since.replace("T", "t"),
        since.replace("Z", "z"),
        since[:-1],  # no zone at all
        since[:-5] + "Z",  # without milliseconds
        since[:-1] + "000Z",
        at.strftime("%Y%m%dT%H%M%S+0000"),
        at.strftime("%G-W%V-%uT%H:%M:%SZ"),
        f" {since}",
        f"{since} ",
        f"{since}\n",
        "9999-12-31T23:59:59-14:00",
    }
    assert since not in others and len(others) == 15
    for other in others:
        with pytest.raises(ApiError, match="Look at the list"):
            boundary_list.before_on(world, boundary_list.Shown(other, empty))
    road = [at.strftime("%Y%m%dT%H%M%S+0000"), since.replace("T", " "), since[:-5] + "Z"]
    for other in road:
        assert _set(client, "on", list={"since": other, "mark": empty}) == (409, "list_needed")
    assert _set(client, "on", list={"since": since, "mark": empty}) == (409, "list_changed")


def test_the_count_reads_beside_an_open_write(world: Database, tmp_path: Path) -> None:
    """On a file the count has a connection of its own: a write that is open does not stop it, and
    what is not written yet is not in it."""
    path = tmp_path / "x.db"
    with world.write() as conn:
        path.write_bytes(conn.serialize())
    db = Database(path)
    try:
        with db.write() as conn:
            _comment(conn, "helper", "t1")
            assert boundary_list.read(db).body()["rows"][0]["comments"] == 2
        assert boundary_list.read(db).body()["rows"][0]["comments"] == 3
    finally:
        db.close()


@pytest.mark.parametrize("meanwhile", ["ticket", "membership", "lead"])
def test_what_changes_between_the_count_and_the_write_is_seen(
    world: Database, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    client = _client(world)
    with world.write() as conn:
        conn.execute("INSERT INTO agent_projects VALUES ('other','p2','ada','t')")
        _ticket(conn, "other", "p2")
        _ticket(conn, "leader", "p2")
        _project(conn, 3)
    shown = _list(client)
    count = boundary_list.read

    def then(*args: Any) -> boundary_list.Counted:
        counted = count(*args)
        if meanwhile == "ticket":
            with write_tx(world, None) as tx:  # a real write, with the event that it leaves
                create_ticket_in_tx(tx, actor_id="other", project="proj-3", title="x")
            return counted
        with world.write() as conn:
            if meanwhile == "membership":
                conn.execute("DELETE FROM agent_projects WHERE agent_id='other'")
            else:
                conn.execute("UPDATE projects SET lead_id='helper' WHERE id='p2'")
        return counted

    monkeypatch.setattr(boundary_list, "read", then)
    assert _set(client, "on", **_seen(shown)) == (409, "list_changed")


@pytest.mark.parametrize("value", ["off", "log"])
@pytest.mark.parametrize("bad", [None, "x", 3, [], {}, {"since": 1}, {"since": "x", "mark": "y"}])
def test_turning_off_never_waits_for_a_list(
    world: Database, monkeypatch: pytest.MonkeyPatch, value: str, bad: Any
) -> None:
    client = _client(world)
    assert _set(client, "on", **_seen(_list(client))) == (200, None)

    def broken(*_: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(boundary_list, "_count", broken)
    assert _set(client, value, list=bad) == (200, None)
    assert _set(client, "on", list=bad) == (409, "list_needed")


def test_on_is_refused_when_the_list_cannot_be_read(
    world: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(world)
    shown = _list(client)

    def broken(*_: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as m:
        m.setattr(boundary_list, "_count", broken)
        assert _set(client, "on", **_seen(shown)) == (409, "list_unreadable")
        assert client.post(LIST).json()["error"]["message"].startswith("The list of agents cannot")
    count = boundary_list.read

    def then(*args: Any) -> boundary_list.Counted:
        counted = count(*args)
        monkeypatch.setattr(boundary_list._Now, "read", broken)  # and inside the write
        return counted

    monkeypatch.setattr(boundary_list, "read", then)
    assert _set(client, "on", **_seen(shown)) == (409, "list_unreadable")


@pytest.mark.parametrize(
    "who",
    [
        Principal("boss", "user", "", "session", role="admin"),
        Principal("ada", "user", "", "key", role="admin"),
        Principal("helper", "agent", "", "key", agent_role="lead", operator=True),
    ],
)
def test_the_list_and_on_are_only_for_the_owners_own_session(
    world: Database, who: Principal
) -> None:
    shown = _list(_client(world))
    client = _client(world, who)
    refused = client.post(LIST)
    assert refused.status_code == 403 and "helper" not in refused.text
    assert _set(client, "on", **_seen(shown))[0] == 403
    assert _client(world).post(LIST, headers={"Origin": "http://elsewhere"}).status_code == 403


def test_who_cannot_write_now_stands_apart_and_a_former_lead_is_named(world: Database) -> None:
    client = _client(world)
    first = _list(client)
    assert client.get(FLAG).json()["feature"]["value"] == "log"  # reading changed nothing
    with world.write() as conn:
        _agent(conn, "robot", operator=1)
        _ticket(conn, "robot", "p1")  # the rule lets an operator through everywhere
        _agent(conn, "asleep", disabled=1)
        _ticket(conn, "asleep", "p1")
        conn.execute("INSERT INTO principals VALUES ('gone','agent','Gone','t')")
        _ticket(conn, "gone", "p1")
        _ticket(conn, "other", "p2")
        conn.execute("UPDATE projects SET archived_at='t' WHERE id='p2'")
    body = _list(client)
    assert [r["agentId"] for r in body["rows"]] == ["helper"] and body["mark"] == first["mark"]
    assert {(r["agentId"], r["why"]) for r in body["apart"]} == {
        ("asleep", "agent_off"), ("gone", "agent_removed"), ("other", "project_archived"),
    }  # fmt: skip
    assert body["rows"][0]["asLead"] == 0
    with world.write() as conn:  # helper led the project until today
        payload = '{"old": {"leadId": "helper"}, "new": {"leadId": "leader"}}'
        conn.execute(
            "INSERT INTO events (ts,type,project_id,actor_id,payload)"
            " VALUES (?,'project.updated','p1','ada',?)",
            (iso_after(-3600), payload),
        )
        _comment(conn, "helper", "t1", 0.01)
    line = _list(client)["rows"][0]
    assert (line["comments"], line["asLead"]) == (3, 2)
    with world.write() as conn:
        conn.execute("INSERT INTO agent_projects VALUES ('helper','p1','ada','t')")
    assert _list(client)["rows"] == []


def _keys_written(source: str) -> list[str]:
    """The key of every write in `global_features` in this module, as the text has it. A name counts
    as what its function puts in it, when that happens once and it is no argument."""
    found = []
    for f in ast.walk(ast.parse(source)):
        if not isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        put: dict[str, list[str]] = {
            a.arg: ["an argument"] for a in [*f.args.posonlyargs, *f.args.args, *f.args.kwonlyargs]
        }
        for node in ast.walk(f):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                put.setdefault(node.id, []).append("something else")
        for node in ast.walk(f):
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                if len(put[node.targets[0].id]) == 1:
                    put[node.targets[0].id] = [ast.unparse(node.value)]
        for node in ast.walk(f):
            if isinstance(node, ast.Call) and any(
                isinstance(a, ast.Constant) and a.value == "global_features" for a in node.args
            ):
                keys = [a for a in node.args if isinstance(a, ast.Dict)]
                text = ast.unparse(keys[0].values[0]) if len(keys) == 1 else "no key to read"
                found.append(put[text][0] if len(put.get(text, [])) == 1 else text)
    return found


def test_the_switch_of_the_roles_can_only_write_its_own_setting() -> None:
    source = (SRC / "domain" / "roles_switch.py").read_text()
    keys = _keys_written(source)
    assert keys and set(keys) == {"project_access.ENFORCED_KEY"}
    assert source.count('"global_features"') == len(keys)  # each one was looked at
    assert project_access.ENFORCED_KEY != features.AGENT_WRITE_BOUNDARY
    for other in (
        source.replace("key = project_access.ENFORCED_KEY", "key = features.AGENT_WRITE_BOUNDARY"),
        source.replace('{"key": key}', '{"key": "agent_write_boundary"}'),
        source.replace("key = project_access.ENFORCED_KEY", "key = given()", 1),
        source.replace(
            "key = project_access.ENFORCED_KEY", "key = project_access.ENFORCED_KEY; key = given()"
        ),
    ):
        assert other != source and set(_keys_written(other)) != {"project_access.ENFORCED_KEY"}


def test_only_one_road_sets_the_write_boundary() -> None:
    """Every place that writes a setting of the installation. A new one must ask for the list too."""
    callers, stores, sql = set(), set(), set()
    for path in [*SRC.rglob("*.py"), *SRC.rglob("*.sql")]:
        text = path.read_text()
        if "global_feature" not in text:
            continue
        name = path.relative_to(SRC).as_posix()
        changes = (
            r"(INSERT( OR \w+)? INTO|UPDATE( OR \w+)?|DELETE FROM|REPLACE INTO)\s+global_features"
        )
        if re.search(changes, text):
            sql.add(name)
            assert "agent_write_boundary" not in text, name
        if path.suffix != ".py" or not re.search(
            r"set_global_feature|[\"']global_features[\"']", text
        ):
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Attribute | ast.Name):
                word = node.attr if isinstance(node, ast.Attribute) else node.id
                if word == "set_global_feature":
                    callers.add(name)
            if isinstance(node, ast.Call) and any(
                isinstance(a, ast.Constant) and a.value == "global_features" for a in node.args
            ):
                stores.add(name)
    assert callers == {"api/routers/inventory.py"}
    # `roles_switch` writes its own setting and never this one: the test below proves it. The first
    # start of an empty database writes that same one: `test_roles_first_start` proves it
    assert stores == {
        "domain/features.py",
        "domain/project_access_seed.py",
        "domain/roles_switch.py",
        "domain/settings_store.py",
    }
    assert sql == {
        "db/migrations/024_agents_schema.sql",
        "db/migrations/059_bubbles_on_for_a_new_install.sql",
        "db/migrations/083_lane_wakes_on_for_a_new_install.sql",
    }
    clients = SRC.parents[3] / "clients"
    assert not [
        p.name
        for p in clients.glob("*.py")
        if re.search(r"\"PUT\"[^\n]*features/global", p.read_text())
    ]


# Every road that the boundary judges (docs/route-access.txt) and one event that it leaves, seen
# while the tests ran the real roads (23/12); or, by name, why the list does not count it.
_LEAD = "it asks for the lead or a member whatever the mode is, so On takes it from nobody"
_PERSON = "only a person may do it"
_THREADS = "whatever the mode is, only who is of the project finds a thread"  # its door test
_REPORT, _RELEASE = "/api/projects/{slug}/reports", "/api/releases/{release_id}"
_LINKS = "/api/projects/{slug}/links"
ROADS = {
    "POST /api/tickets": "ticket.created",
    "PATCH /api/tickets/{ref}": "ticket.updated",
    "POST /api/tickets/{ref}/move": "ticket.moved",
    "POST /api/tickets/{ref}/archive": "ticket.archived",
    "POST /api/tickets/{ref}/unarchive": "ticket.unarchived",
    "POST /api/tickets/{ref}/withdraw": "ticket.updated",
    "POST /api/tickets/{ref}/ready-for-deploy": "ticket.updated",
    "PUT /api/tickets/{ref}/park": "ticket.updated",
    "DELETE /api/tickets/{ref}/park": "ticket.updated",
    "POST /api/tickets/{ref}/blockers": "ticket.updated",
    "DELETE /api/tickets/{ref}/blockers/{other}": "ticket.updated",
    "PUT /api/tickets/{ref}/checklists/{checklist_id}/items/{item_id}": "ticket.updated",
    "POST /api/tickets/{ref}/links": "link.added",
    "DELETE /api/tickets/{ref}/links/{link_id}": "link.removed",
    "POST /api/tickets/{ref}/progress": "ticket.progress",
    "POST /api/tickets/{ref}/comments": "comment.created",
    "PATCH /api/comments/{comment_id}": "comment.updated",
    "DELETE /api/comments/{comment_id}": "comment.deleted",
    "POST /api/tickets/{ref}/grill": "comment.created",
    "POST /api/tickets/{ref}/grill/send": "comment.created",
    "POST /api/tickets/{ref}/grill/{position}/answer": "ticket.updated",
    "POST /api/tickets/{ref}/grill/rounds/{round_no}/withdraw": "ticket.updated",
    "POST /api/tickets/{ref}/grill/{position}/erase": _PERSON,
    "PUT /api/tickets/{ref}/rules": _PERSON,
    "POST /api/tickets/{ref}/read": _PERSON,
    "POST /api/milestones/{ref}/attach": "milestone.tickets_attached",
    "POST /api/milestones/{ref}/detach": "milestone.tickets_detached",
    "POST /api/milestones/{ref}/tickets/new": "ticket.created",
    f"PATCH {_RELEASE}": "release.updated",
    f"DELETE {_RELEASE}": "release.deleted",
    f"POST {_RELEASE}/publish": "release.published",
    f"POST {_RELEASE}/publish-request": "release.updated",
    f"DELETE {_RELEASE}/publish-request": "release.updated",
    f"POST {_RELEASE}/tag": "release.updated",
    f"POST {_RELEASE}/app-note": "release.updated",
    f"POST {_RELEASE}/report": _PERSON,
    f"POST {_REPORT}": "report.created",
    f"POST {_REPORT}/archive": "report.archived",
    f"POST {_REPORT}/archive/{{batch}}/undo": "report.restored",
    f"PATCH {_REPORT}/{{number}}": "report.updated",
    f"DELETE {_REPORT}/{{number}}": "report.deleted",
    f"POST {_REPORT}/{{number}}/archive": "report.archived",
    f"POST {_REPORT}/{{number}}/restore": "report.restored",
    f"POST {_REPORT}/{{number}}/comments": "report.commented",
    f"PATCH {_REPORT}/{{number}}/comments/{{comment_id}}": "report.comment_updated",
    f"DELETE {_REPORT}/{{number}}/comments/{{comment_id}}": "report.comment_deleted",
    f"POST {_REPORT}/{{number}}/comments/{{comment_id}}/erase": _PERSON,
    f"POST {_REPORT}/export": _LEAD,
    f"POST {_LINKS}": _LEAD,
    f"PATCH {_LINKS}/{{link_id}}": _LEAD,
    f"DELETE {_LINKS}/{{link_id}}": _LEAD,
    "POST /api/projects/{slug}/threads": _THREADS,
    "POST /api/threads/{thread_id}/messages": _THREADS,
    "POST /api/threads/{thread_id}/read": _THREADS,
    "POST /api/threads/{thread_id}/close": _THREADS,
    "POST /api/threads/{thread_id}/reopen": _THREADS,
    "POST /api/projects/{slug}/automations/proposals": _LEAD,
    "POST /api/projects/{slug}/scheduled-tasks/proposals": _LEAD,
    "POST /api/intake/{project_id}/lead/next": _LEAD,
    "POST /api/intake/{project_id}/lead/runs/{run_id}": _LEAD,
}


def test_every_road_of_the_boundary_is_counted_or_says_why_not() -> None:
    """A new road turns this red: name the event it leaves (and count it), or why it is not on the
    list. The file is made from the app's own routes and check.sh holds it to them."""
    text = (SRC.parents[3] / "docs" / "route-access.txt").read_text()
    judged = {
        f"{method} {path}"
        for method, path, what, how, *_ in (
            line.split("\t") for line in text.splitlines() if line.count("\t") >= 3
        )
        if what == "write-boundary" and how.startswith("covered:")
    }
    assert judged == set(ROADS)
    counted = {"ticket.created", "comment.created", *boundary_list.OTHER_CHANGES}
    named = {what for what in ROADS.values() if " " not in what}
    assert named <= counted
    # Left behind only beside one of those, or by a road outside the boundary (an attachment).
    assert counted - named == {"attachment.added", "link.updated"}


def test_every_counted_kind_of_change_is_a_real_event() -> None:
    from crewhub_loops.contracts.events import EVENT_TYPES

    assert set(boundary_list.OTHER_CHANGES) <= set(EVENT_TYPES)
