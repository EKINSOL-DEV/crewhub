"""CL-303: a FRESH database started without CHL_LEAD_NAME waits for the owner to name its lead; the web names it once (no key, no scope). In memory: the deferred seed, the rows that appear, the
once rule, the names refused, and a seed with names set = today's rows; then the route's rules (owner session only, an Origin, an agent key and a terminal login refused)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain.setup_lead import choose_lead, lead_pending
from crewhub_loops.seed.config_loader import seed_all
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
AGENT = Principal(id="builder", kind="agent", display_name="builder", via="key", agent_role="probe")
LOGIN = Principal(id="chp-1", kind="pairing", display_name="login", via="key", bound_user=OWNER_ID)


def owner(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
            (now_iso(),),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now_iso(),),
        )


def fresh(**names: str) -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    return db


@pytest.fixture
def waiting() -> Database:
    db = fresh()
    seed_all(db, GENERIC)  # no CHL_LEAD_NAME in this process: nobody named the lead
    owner(db)  # the owner's account comes after the seed, as in a first run
    return db


@pytest.fixture
def named() -> Database:
    db = fresh()
    seed_all(
        db, GENERIC, lead_name="boing", lead_session="main"
    )  # names set, as every Linux, prod or Mac-with-names install
    return db


@pytest.fixture
def session_only() -> Database:
    db = fresh()
    seed_all(
        db, GENERIC, lead_session="main"
    )  # a session but no name (an existing Linux install that sets only CHL_LEAD_SESSION)
    return db


@pytest.fixture
def with_host() -> Database:
    db = fresh()
    with (
        db.write() as conn
    ):  # any installation data at all, here a host, but no user, agent, project, ticket or message
        conn.execute(
            "INSERT INTO hosts (id, label, created_at) VALUES ('hs_000000000001', 'this-mac', ?)",
            (now_iso(),),
        )
    seed_all(db, GENERIC)
    return db


def choose(db: Database, lead: str = "boing", session: str = "main") -> dict[str, object]:
    return choose_lead(
        db,
        None,
        actor_id=OWNER_ID,
        owner_user_id=OWNER_ID,
        name=lead,
        session=session,
        config_dir=GENERIC,
    )


def test_a_fresh_database_without_a_name_holds_no_lead_rows_and_a_named_one_is_as_today(
    waiting: Database, named: Database
) -> None:
    assert (
        lead_pending(waiting)
        and waiting.query_one("SELECT 1 FROM agents WHERE is_crewhub_lead = 1") is None
    )
    assert waiting.query_one("SELECT 1 FROM projects") is None  # the Inbox follows its lead
    assert {r["principal_id"] for r in waiting.query("SELECT principal_id FROM agents")} == {
        "postman",
        "team-probe",
        "builder",
    }
    assert (
        not lead_pending(named)
        and named.query_one(
            "SELECT 1 FROM agents WHERE principal_id = 'boing' AND is_crewhub_lead = 1"
        )
        is not None
    )


def test_the_owner_names_the_lead_once_and_no_key_is_made(waiting: Database) -> None:
    for bad in ("postman", OWNER_ID, "X!", "a"):  # the system's names, the owner's id, a bad shape
        with pytest.raises(ApiError):
            choose(waiting, bad)
    with pytest.raises(ApiError):
        choose(waiting, session="no good")
    assert lead_pending(waiting)  # a refusal writes nothing
    assert choose(waiting)["agentsMoved"] == 3
    row = waiting.query_one(
        "SELECT herdr_session, is_crewhub_lead, is_coordinator FROM agents WHERE principal_id = 'boing'"
    )
    assert row is not None and (
        row["herdr_session"],
        row["is_crewhub_lead"],
        row["is_coordinator"],
    ) == ("main", 1, 1)
    assert {r["herdr_session"] for r in waiting.query("SELECT herdr_session FROM agents")} == {
        "main"
    }  # the others follow the lead
    inbox = waiting.query_one("SELECT lead_id FROM projects WHERE slug = 'inbox'")
    assert inbox is not None and inbox["lead_id"] == "boing" and not lead_pending(waiting)
    assert waiting.query_one("SELECT 1 FROM agent_keys") is None  # no key, no scope
    assert (
        waiting.query_one(
            "SELECT outcome FROM audit_entries WHERE action = 'lead.choose' AND target_id = 'boing'"
        )
        is not None
    )
    with pytest.raises(ApiError) as again:
        choose(waiting, "other")
    assert again.value.status == 409  # once


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    tmp = tmp_path
    monkeypatch.setenv(
        "CHL_AGENT_HOME", str(tmp)
    )  # a GENERIC install must say where agents work (CL-280)
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "uploads",
        config_dir=GENERIC,
        watchdog_mode="off",
    )
    with TestClient(create_app(settings), base_url="http://localhost") as c:
        owner(c.app.state.chl.db)  # type: ignore[attr-defined]
        yield c


def test_the_route_is_the_owner_session_with_an_origin_only(client: TestClient) -> None:
    assert isinstance(client.app, FastAPI)
    origin = {"origin": client.app.state.chl.settings.public_url}  # type: ignore[attr-defined]
    body = {"name": "boing", "session": "main"}
    status = client.get("/api/setup/status").json()
    assert status["leadChosen"] is False  # a bool and the one thing it says
    for who in (AGENT, LOGIN):
        client.app.dependency_overrides[current_principal] = lambda who=who: who
        assert client.post("/api/setup/lead", json=body, headers=origin).status_code == 403
    client.app.dependency_overrides[current_principal] = lambda: OWNER
    assert client.post("/api/setup/lead", json=body).status_code == 403  # no Origin
    done = client.post("/api/setup/lead", json=body, headers=origin)
    assert done.status_code == 201, done.text
    assert client.get("/api/setup/status").json()["leadChosen"] is True
    assert client.post("/api/setup/lead", json=body, headers=origin).status_code == 409
