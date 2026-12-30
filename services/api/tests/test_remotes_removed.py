"""CL-737: remote work sessions (CL-459) are removed from the product. What is STORED stays, with no migration: the table
`remote_sessions`, the column `host_reports.ssh_aliases`, and the two rows `remote.add` and `remote.remove` of `owner_request_operations`
(`RETIRED_OPERATIONS`; a later clean-up removes them). Proven here, in memory, on the real app and the real engines:
  1. the five routes are gone: no mounted route, no line of docs/route-access.txt, and each answers exactly as an unknown route does;
  2. a request for a retired operation is refused exactly as an unknown operation is, and a stored one takes no place in the quota;
  3. a stored OPEN request of a retired operation (made by hand: production holds none) is never listed, read, approved, declined or
     carried out, no road but the expiry changes ANY column of its row, and the expiry still ends it;
  4. the start check of CL-691 ignores ONLY the retired names of the table;
  5. a stored waiting delegation of a retired action (`RETIRED_ACTIONS`) is never shown to the owner, confirmed, declined or used, and
     no line about it reaches the lead; a bound delegation's facts never change (projects.archive, which keeps them)."""

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, get_args

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.api.security import iter_api_routes
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.service import SESSION_COOKIE
from crewhub_loops.contracts.owner_requests import RETIRED_OPERATIONS, Operation
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations
from crewhub_loops.domain import owner_requests as engine
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from full_schema import full_schema  # noqa: F401  (a fixture)
from test_cli_logins import OWNER, RAW, REPO_CONFIG, make_login, project_and_new_lead
from world_db import migrated, on_conn

pytestmark = pytest.mark.usefixtures("full_schema")

ROUTE_ACCESS = Path(__file__).resolve().parents[3] / "docs" / "route-access.txt"
GONE = (
    ("GET", "/api/remotes"),
    ("GET", "/api/remotes/choices"),
    ("POST", "/api/remotes"),
    ("DELETE", "/api/remotes/windows"),
    ("GET", "/api/owner-requests/context/remotes"),
)
UNKNOWN = {  # a route that never existed, of the same shape, for each method
    "GET": "/api/no-such-thing",
    "POST": "/api/no-such-thing",
    "DELETE": "/api/no-such-thing/windows",
}
OWNER_P = Principal(id=OWNER, kind="user", display_name="n", via="session", role="admin")


def _settings(folder: Path) -> Settings:
    return Settings(
        state_dir=folder, db_path=Path(":memory:"), uploads_dir=folder / "uploads",
        config_dir=REPO_CONFIG, watchdog_mode="off",
    )  # fmt: skip


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    return create_app(_settings(tmp_path))


@pytest.fixture(scope="module")
def door(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[FastAPI, TestClient, TestClient, str]]:
    """ONE app for the route walk of this file (its build is the slow part, not the walk): the owner's browser and a terminal login."""
    with record_in_memory_for_module_app():  # CL-683: no write-boundary record on disk
        built = create_app(_settings(tmp_path_factory.mktemp("door")))
        with TestClient(
            built, base_url="http://localhost"
        ):  # the app's start runs (the routes are mounted)
            _, token, _ = make_login(built.state.chl.db)
            owner = TestClient(built, base_url="http://localhost", cookies={SESSION_COOKIE: RAW})
            login = TestClient(built, base_url="http://localhost")
            login.headers["authorization"] = f"Bearer {token}"
            yield built, owner, login, built.state.chl.settings.allowed_origins[0]


def _answer(client: TestClient, method: str, path: str, origin: str) -> tuple[int, object]:
    got = client.request(method, path, headers={"origin": origin})
    return got.status_code, got.json()


def test_no_mounted_route_and_no_line_of_the_access_file_is_a_remote_one(
    door: tuple[FastAPI, TestClient, TestClient, str],
) -> None:
    mounted = {route.path for route in iter_api_routes(door[0])}
    assert not {p for p in mounted if p.startswith("/api/remotes")}
    assert "/api/owner-requests/context/remotes" not in mounted
    assert "remotes" not in ROUTE_ACCESS.read_text(), "the access file names none of them"


def test_each_gone_route_answers_as_an_unknown_route_does(
    door: tuple[FastAPI, TestClient, TestClient, str],
) -> None:
    _, owner, login, origin = door
    for who, paths in (
        (owner, GONE),
        (login, GONE[-1:]),
    ):  # the owner; the terminal login's own route
        for method, path in paths:
            unknown = (
                "/api/owner-requests/context/no-such-thing"
                if "owner-requests" in path
                else UNKNOWN[method]
            )
            assert _answer(who, method, path, origin) == _answer(who, method, unknown, origin), (
                method,
                path,
            )


def test_a_retired_operation_is_refused_as_an_unknown_one(app: FastAPI) -> None:
    with TestClient(app, base_url="http://localhost") as http:
        db = app.state.chl.db
        _, token, who = make_login(db)
        header = {"authorization": f"Bearer {token}"}

        def asked(operation: str) -> tuple[int, str]:
            got = http.post(
                "/api/owner-requests",
                json={"operation": operation, "payload": {"session": "windows"}},
                headers=header,
            )
            return got.status_code, got.json()["error"]["code"]

        unknown = asked("nope.nothing")
        assert unknown[0] == 400
        for operation in RETIRED_OPERATIONS:
            assert asked(operation) == unknown, operation
            with pytest.raises(ApiError) as refused:  # the engine itself, past the contract
                engine.submit(db, None, who, operation, {"session": "windows"}, OWNER)
            assert refused.value.code == "operation_unsupported"
        assert db.query_one("SELECT count(*) AS n FROM owner_requests")["n"] == 0


def _stored(db: Database, login_id: str, operation: str, state: str, target: str) -> str:
    """A request row made by hand, as an older version would have left it."""
    rid = new_id(PREFIXES["owner_request"])
    session_id = db.query_one("SELECT session_id FROM cli_logins WHERE id = ?", (login_id,))[
        "session_id"
    ]
    with db.write() as conn:
        conn.execute(
            "INSERT INTO owner_requests (id, login_id, user_id, session_id, operation, target, payload, expect, card,"
            " payload_hash, state, created_at, expires_at, approved_at)"
            " VALUES (?, ?, ?, ?, ?, ?, '{}', '{}', '{\"title\": \"x\"}', ?, ?, ?, ?, ?)",
            (rid, login_id, OWNER, session_id, operation, target, "0" * 64, state, now_iso(),
             to_iso(utcnow() + timedelta(minutes=5)), now_iso() if state == "approved" else None),
        )  # fmt: skip
    return rid


def test_a_stored_retired_request_takes_no_place_in_the_quota(app: FastAPI) -> None:
    """Review round 1 (P2): retired rows of the login, pending and approved, fill every limit; a valid request is still made, and the
    live rows still count (one more over the login's limit is refused)."""
    with TestClient(app, base_url="http://localhost"):
        db = app.state.chl.db
        login_id, _, who = make_login(db)
        for n in range(engine.MAX_PENDING_ALL):
            _stored(
                db,
                login_id,
                RETIRED_OPERATIONS[n % 2],
                ("pending", "approved")[n % 2],
                f"windows{n}",
            )
        for n in range(engine.MAX_PENDING_PER_LOGIN - 1):
            _stored(db, login_id, "lane.set", "pending", f"lead{n}")
        slug, revision, _, new_lead = project_and_new_lead(db)
        made = engine.submit(
            db,
            None,
            who,
            "project.lead",
            {"slug": slug, "revision": revision, "leadId": new_lead},
            OWNER,
        )
        assert made["state"] == "pending"
        with pytest.raises(
            ApiError
        ) as full:  # ten live ones now: the login's limit holds for live requests
            engine.submit(
                db,
                None,
                who,
                "project.lead",
                {"slug": slug, "revision": revision, "leadId": new_lead},
                OWNER,
            )
        assert full.value.code == "too_many_requests"


def test_a_stored_open_request_of_a_retired_operation_is_never_listed_approved_or_carried_out(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production holds none (the deploy lead's counts, 15/11); the rows are made by hand here: a pending `remote.add` and an approved
    `remote.remove`. Every refused call leaves the WHOLE row as it was (review round 1: the attempt counter included)."""
    with TestClient(app, base_url="http://localhost") as http:
        db = app.state.chl.db
        login_id, token, who = make_login(db)
        pending_id = _stored(db, login_id, "remote.add", "pending", "windows")
        approved_id = _stored(db, login_id, "remote.remove", "approved", "windows")
        terminal = {"authorization": f"Bearer {token}"}
        browser = TestClient(app, base_url="http://localhost", cookies={SESSION_COOKIE: RAW})
        origin = {"origin": app.state.chl.settings.public_url}

        def rows() -> list[tuple[Any, ...]]:
            return [tuple(r) for r in db.query("SELECT * FROM owner_requests ORDER BY id")]

        before = rows()
        assert {r[0]: r for r in before}[pending_id] != {r[0]: r for r in before}[approved_id]

        # the owner's list: not there, and the list still answers
        assert engine.pending_for_owner(db, OWNER) == []
        listed = browser.get("/api/owner-requests/pending")
        assert listed.status_code == 200 and listed.json()["requests"] == []
        assert rows() == before

        # the terminal's read, once (`poll_gate`: one read of a login every few seconds)
        got = http.get(f"/api/owner-requests/{pending_id}", headers=terminal)
        assert got.status_code == 404
        assert rows() == before

        for rid in (pending_id, approved_id):
            for approve in (
                True,
                False,
            ):  # never approved, nor declined: from the engine and from the owner's browser
                with pytest.raises(ApiError) as refused:
                    engine.decide(db, None, OWNER_P, rid, approve=approve, owner_user_id=OWNER)
                assert (refused.value.code, refused.value.status) == ("request_ended", 409)
                clicked = browser.post(
                    f"/api/owner-requests/{rid}/{'approve' if approve else 'decline'}",
                    headers=origin,
                )
                assert (
                    clicked.status_code == 409
                    and clicked.json()["error"]["code"] == "request_ended"
                )
                assert rows() == before
            for _ in range(
                engine.MAX_EXECUTE_ATTEMPTS + 2
            ):  # never carried out, and never charged: no 429 after many tries
                with pytest.raises(ApiError) as refused:
                    engine.execute(db, None, who, rid, OWNER)
                assert (refused.value.code, refused.value.status) == ("request_ended", 409)
            ran = http.post(f"/api/owner-requests/{rid}/execute", headers=terminal)
            assert ran.status_code == 409 and ran.json()["error"]["code"] == "request_ended"
            with pytest.raises(ApiError) as refused:  # never read
                engine.read_for_login(db, who, rid)
            assert refused.value.code == "not_found"
            assert rows() == before, "no column of the row changed"
        assert db.query_one("SELECT count(*) AS n FROM remote_sessions")["n"] == 0

        # the expiry still ends both, and the list still answers after it
        monkeypatch.setattr(engine, "now_iso", lambda: to_iso(utcnow() + timedelta(minutes=10)))
        with write_tx(db, None) as tx:  # ten minutes on: both have lapsed
            engine._sweep(tx)
        states = {
            str(r["id"]): str(r["state"]) for r in db.query("SELECT id, state FROM owner_requests")
        }
        assert states == {pending_id: "expired", approved_id: "expired"}
        assert engine.pending_for_owner(db, OWNER) == []


@pytest.fixture
def db() -> Database:
    database = Database(":memory:")
    migrated(database)
    return database


def test_the_start_check_ignores_only_the_retired_names(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = {str(r[0]) for r in db.query("SELECT id FROM owner_request_operations")}
    assert set(RETIRED_OPERATIONS) <= table, "the two rows stay (no migration)"
    on_conn(db, engine.check_operations)  # the table holds them, the code does not: the API starts

    with db.write() as w:
        w.execute("INSERT INTO owner_request_operations (id) VALUES ('other.op')")
    with pytest.raises(engine.OperationsDiffer) as refused:  # a THIRD unknown name still stops it
        on_conn(db, engine.check_operations)
    assert str(refused.value) == (
        "the owner-request operations differ: the table owner_request_operations has too many: other.op"
    )
    with db.write() as w:
        w.execute("DELETE FROM owner_request_operations WHERE id = 'other.op'")

    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute("PRAGMA foreign_keys = OFF")  # the test removes a row the table's FK would keep
    with db.write() as w:
        w.execute("DELETE FROM owner_request_operations WHERE id = 'lane.set'")
    with pytest.raises(engine.OperationsDiffer) as refused:  # a missing name still stops it
        on_conn(db, engine.check_operations)
    assert str(refused.value) == (
        "the owner-request operations differ: the table owner_request_operations lacks lane.set"
    )
    with db.write() as w:
        w.execute("INSERT INTO owner_request_operations (id) VALUES ('lane.set')")

    for name in RETIRED_OPERATIONS:  # after the later clean-up: the table without them starts too
        with db.write() as w:
            w.execute("DELETE FROM owner_request_operations WHERE id = ?", (name,))
    on_conn(db, engine.check_operations)

    # both code lists offer a retired name again, while the table still holds its row: refused, and the sentence names the code
    for name in RETIRED_OPERATIONS:
        with db.write() as w:
            w.execute("INSERT INTO owner_request_operations (id) VALUES (?)", (name,))
    wider = Literal[(*get_args(Operation), "remote.add")]  # type: ignore[valid-type]
    monkeypatch.setattr(engine, "Operation", wider)
    monkeypatch.setitem(engine.ADAPTERS, "remote.add", engine.ADAPTERS["lane.set"])
    with pytest.raises(engine.OperationsDiffer) as refused:
        on_conn(db, engine.check_operations)
    assert str(refused.value) == (
        "the owner-request operations differ:"
        " the Operation list (contracts/owner_requests.py) has too many: remote.add;"
        " ADAPTERS (domain/owner_requests.py) has too many: remote.add;"
        " the table owner_request_operations lacks remote.add"
    )


# -- delegations (review round 1, P3) --------------------------------------------------------------------------------------------------

LEAD = Principal(
    id="ops-lead",
    kind="agent",
    display_name="ops-lead",
    via="key",
    agent_role="lead",
    key_scope="admin",
)
FACTS = '[{"name": "lead", "value": "ops-lead"}]'


def _delegation_world(db: Database) -> dict[str, str]:
    """The owner, the crewhub lead and its chat thread; one waiting delegation of each retired action and one of `projects.archive`
    (with the card's facts), made by hand on three of the owner's messages."""
    now, later = now_iso(), to_iso(utcnow() + timedelta(hours=1))
    ids = {"remotes.add": "dg_add", "remotes.remove": "dg_remove", "projects.archive": "dg_archive"}
    with db.write() as conn:
        for pid, kind in ((OWNER, "user"), ("ops-lead", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', ?)",
            (OWNER, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES ('ops-lead', 's', 'lead', 1)"
        )
        conn.execute(
            "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES ('th1', 'ops-lead', ?, ?)",
            (now, now),
        )
        for n, (action, ident) in enumerate(ids.items()):
            conn.execute(
                "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at)"
                " VALUES (?, 'th1', ?, '{}', 'a line of the owner', ?, ?)",
                (f"dm_{n}", OWNER, f"c{n}", now),
            )
            conn.execute(
                "INSERT INTO delegations (id, message_id, user_id, action, target_id, payload_hash, expires_at, facts)"
                " VALUES (?, ?, ?, ?, 'windows', ?, ?, ?)",
                (ident, f"dm_{n}", OWNER, action, "0" * 64, later, FACTS),
            )
    return ids


def test_a_stored_delegation_of_a_retired_action_is_never_shown_confirmed_declined_or_used(
    db: Database,
) -> None:
    ids = _delegation_world(db)

    def every() -> list[list[tuple[Any, ...]]]:
        return [
            [tuple(r) for r in db.query(f"SELECT * FROM {t} ORDER BY rowid")]
            for t in ("delegations", "dm_messages", "events")
        ]  # noqa: S608 - fixed names

    before = every()
    assert [card["id"] for card in delegations.pending_for_owner(db, OWNER)] == [
        ids["projects.archive"]
    ], "only the live action reaches the owner's card"
    for action in sorted(delegations.RETIRED_ACTIONS):
        for decline in (False, True):  # neither confirmed nor declined
            with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:
                delegations.confirm(tx, ids[action], OWNER_P, OWNER, decline=decline)
            assert (refused.value.code, refused.value.status) == ("delegation_expired", 403)
        with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:  # and nothing can use it
            row = tx.query_one("SELECT * FROM delegations WHERE id = ?", (ids[action],))
            delegations.verify(tx, LEAD, OWNER, row, require_confirmation=False)
        assert refused.value.code == "delegation_expired"
    assert every() == before, "no row changed, no line reached the lead, no event"


def test_a_bound_delegations_facts_never_change(db: Database) -> None:
    """The rule of migration 086 (what the owner saw stays), on what stays: a `projects.archive` request with its card's facts."""
    ident = _delegation_world(db)["projects.archive"]
    for facts in ("[]", None):
        with pytest.raises(sqlite3.IntegrityError, match="delegation_bound"), db.write() as conn:
            conn.execute("UPDATE delegations SET facts = ? WHERE id = ?", (facts, ident))
    assert db.query_one("SELECT facts FROM delegations WHERE id = ?", (ident,))["facts"] == FACTS
