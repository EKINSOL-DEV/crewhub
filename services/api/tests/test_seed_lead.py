"""CL-268 part 2, piece 1: a database seeded FRESH from the generic config names its one lead after CHL_LEAD_NAME, puts it in CHL_LEAD_SESSION and flags it as the crewhub
lead; a database that exists keeps what it has; the first account must have the owner id (checked after the setup token)."""

from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.agents import AgentKeyError, AgentKeys
from crewhub_loops.auth.setup import SetupService
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.seed.config_loader import ConfigError, seed_all
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
DIGEST = "a" * 64


def fresh() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    return db


def lead_rows(db: Database) -> list[tuple[str, str, int]]:
    rows = db.query(
        "SELECT principal_id, herdr_session, is_crewhub_lead FROM agents WHERE role = 'lead'"
    )
    return [(r["principal_id"], r["herdr_session"], r["is_crewhub_lead"]) for r in rows]


def test_a_fresh_generic_database_takes_the_chosen_lead(monkeypatch: pytest.MonkeyPatch) -> None:
    db = fresh()
    seed_all(db, GENERIC, lead_name="atlas", lead_session="main")
    assert lead_rows(db) == [("atlas", "main", 1)]  # one row, the chosen name and session, flagged
    sessions = {
        r["principal_id"]: r["herdr_session"]
        for r in db.query("SELECT principal_id, herdr_session FROM agents")
    }
    assert sessions == {
        "atlas": "main",
        "postman": "main",
        "team-probe": "main",
        "builder": "main",
    }  # the lead and what the config seeds beside it sit in the one session
    assert (
        db.query_one("SELECT lead_id FROM projects WHERE slug = 'inbox'")["lead_id"] == "atlas"
    )  # the Inbox follows
    assert (
        db.query_one("SELECT 1 FROM principals WHERE id = 'crewhub-lead'") is None
    )  # no second row, no dead seed row
    coordinator = db.query_one(
        "SELECT is_coordinator, is_operator FROM agents WHERE principal_id = 'atlas'"
    )
    assert (coordinator["is_coordinator"], coordinator["is_operator"]) == (
        1,
        1,
    )  # what the generic config hangs on the lead goes with it
    seed_all(
        db, GENERIC, lead_name="other", lead_session="elsewhere"
    )  # a restart with another env: the database decides
    assert lead_rows(db) == [("atlas", "main", 1)]

    plain = fresh()  # without the env nobody named the lead (CL-303): it waits for the owner to name it in the web
    seed_all(plain, GENERIC)
    assert lead_rows(plain) == []

    # the admin key of the flagged lead: refused while no human admin exists, accepted once the owner is an enabled admin
    monkeypatch.setenv("CHL_OWNER_USER_ID", "admin")
    keys = AgentKeys(db)
    with pytest.raises(AgentKeyError, match="enabled human admin owner"):
        keys.register_digest("atlas", DIGEST, scope="admin")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('admin', 'user', 'Admin', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('admin', 'admin', ?)",
            (now_iso(),),
        )
    assert keys.register_digest("atlas", DIGEST, scope="admin")


def test_an_existing_database_and_a_reserved_name_are_not_touched() -> None:
    old = fresh()  # an installation made before: it holds an agent and has no marker
    with old.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('boing', 'agent', 'boing', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 'persoonlijk', 'lead')"
        )
    seed_all(old, GENERIC, lead_name="atlas", lead_session="main")
    assert lead_rows(old) == [("boing", "persoonlijk", 0)]  # nothing renamed, nothing flagged
    assert (
        old.query_one("SELECT 1 FROM agents WHERE principal_id = 'postman'") is None
    )  # no seeded agent moved or added
    assert old.query_one("SELECT 1 FROM principals WHERE id = 'atlas'") is None

    empty = fresh()
    for name in ("postman", "g-man", "builder", "system"):
        with pytest.raises(ConfigError, match="CHL_LEAD_NAME"):
            seed_all(empty, GENERIC, lead_name=name)
    assert empty.query_one("SELECT 1 FROM agents") is None  # refused before anything was seeded
    assert empty.query_one("SELECT 1 FROM meta WHERE key = 'seed_adopted_at'") is None
    with pytest.raises(ConfigError, match="CHL_LEAD_NAME"):
        seed_all(empty, GENERIC, lead_name=Settings().owner_user_id)  # the owner's own id
    with pytest.raises(ValueError):
        Settings(lead_name="Not A Name")


def test_the_first_account_must_have_the_owner_id_after_the_token() -> None:
    service = SetupService.__new__(SetupService)
    service.owner_user_id = "admin"
    service.needs_setup = lambda: True  # type: ignore[method-assign]
    admitted: list[str] = []
    service._admit = lambda token: admitted.append(token) or "digest"  # type: ignore[method-assign,func-returns-value]
    with pytest.raises(ApiError, match="'admin'.*CHL_OWNER_USER_ID"):
        service.create_admin(
            "code", "someone", "Someone", "a long enough password", user_agent=None
        )
    assert admitted == ["code"]  # the token was asked first
    admitted.clear()

    def bad_token(token: str) -> str:
        raise ApiError("setup_token_invalid", "no")

    service._admit = bad_token  # type: ignore[method-assign]
    with pytest.raises(ApiError) as unauthenticated:
        service.create_admin(
            "wrong", "someone", "Someone", "a long enough password", user_agent=None
        )
    assert "admin" not in str(
        unauthenticated.value
    )  # a caller without the setup code learns no owner id
    service._admit = lambda token: "digest"  # type: ignore[method-assign]
    with pytest.raises(
        AttributeError
    ):  # the owner id passes the check and goes on to the password (no AuthService in this stub)
        service.create_admin("code", "admin", "Admin", "a long enough password", user_agent=None)


def config_with(
    tmp_path: Path, *, agent: str | None = None, user: str | None = None, session: str = "default"
) -> Path:
    """A copy of the generic config with one more agent and/or one user (the users file included)."""
    for name in ("agents.yaml", "projects.yaml", "users.yaml"):
        (tmp_path / name).write_text((GENERIC / name).read_text())
    if agent:
        with (tmp_path / "agents.yaml").open("a") as handle:
            handle.write(f"  - {{ name: {agent}, session: {session}, role: lead }}\n")
    if user:
        (tmp_path / "users.yaml").write_text(
            f"users:\n  - {{ id: {user}, displayName: Helper, role: admin }}\n"
        )
    return tmp_path


def test_the_chosen_name_must_be_new_in_the_config_it_lands_in(tmp_path: Path) -> None:
    """CL-268 round 1: another AGENT of the config (silently merged before), a user of the users file; nothing is written; a name that is new still seeds."""
    for case, kwargs in (("agent", {"agent": "helper"}), ("user", {"user": "helper"})):
        db = fresh()
        with pytest.raises(ConfigError, match=f"CHL_LEAD_NAME 'helper' is already the .* {case}"):
            seed_all(
                db,
                config_with(tmp_path, **kwargs),
                lead_name="helper",
            )
        assert db.query_one("SELECT 1 FROM agents") is None  # nothing written
        assert db.query_one("SELECT 1 FROM meta WHERE key = 'seed_adopted_at'") is None
    elsewhere = fresh()  # an agent the config puts in ANOTHER session keeps it
    seed_all(
        elsewhere,
        config_with(tmp_path, agent="helper", session="elsewhere"),
        lead_name="atlas",
        lead_session="main",
    )
    kept = {
        r["principal_id"]: r["herdr_session"]
        for r in elsewhere.query("SELECT principal_id, herdr_session FROM agents")
    }
    assert (kept["helper"], kept["postman"], kept["atlas"]) == ("elsewhere", "main", "main")
    ok = fresh()
    seed_all(
        ok, config_with(tmp_path, agent="helper"), lead_name="atlas"
    )  # the other agent keeps its own row
    assert sorted(
        r["principal_id"] for r in ok.query("SELECT principal_id FROM agents WHERE role = 'lead'")
    ) == ["atlas", "helper"]


def test_seed_all_holds_its_own_arguments_to_the_patterns_of_the_settings() -> None:
    for kwargs in (
        {"lead_name": "Atlas"},
        {"lead_name": "-atlas"},
        {"lead_name": "a"},
        {"lead_name": "atlas\n"},
        {"lead_session": "bad session"},
        {"lead_session": ""},
    ):
        db = fresh()
        with pytest.raises(ConfigError, match="CHL_LEAD_"):
            seed_all(db, GENERIC, **kwargs)
        assert db.query_one("SELECT 1 FROM meta WHERE key = 'seed_adopted_at'") is None
