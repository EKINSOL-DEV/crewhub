"""The writers of people, agents and accounts: each write names its own row and columns, and after an
error halfway nothing is kept. In memory."""

import ast
import logging
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

import crewhub_loops
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import setup_token
from crewhub_loops.auth import store as account_store
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.service import HOST, Acting, AuthService
from crewhub_loops.auth.store import AuthStore
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import activity_seen, dm, notifications, write_journal
from crewhub_loops.domain.agent_admin import create_agent, patch_agent
from crewhub_loops.domain.agents import remove_agent
from crewhub_loops.domain.projects import create_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import SETUP
from crewhub_loops.seed import config_loader as seed
from crewhub_loops.timeutil import iso_after
from test_park_kept_every_writer import world

SESSION = ("s" * 64, "2999-01-01T00:00:00.000Z", None)


def first_admin(db: Database) -> object:
    return AuthStore(db).complete_setup(
        token_digest="d" * 64, user_id="ada", display_name="Ada", password_hash="h",
        session_hash=SESSION[0], session_expires_at=SESSION[1], user_agent=None,
    )  # fmt: skip


def open_setup(db: Database) -> None:
    """An installation without a person, whose setup token is `first_admin`'s."""
    with db.write() as conn:
        conn.execute("DELETE FROM users")
        setup_token.put(conn, setup_token.STATE, "open")
        setup_token.put(conn, setup_token.DIGEST, "d" * 64)
        setup_token.put(conn, setup_token.EXPIRES, SESSION[1])


def event(db: Database) -> None:
    with write_tx(db) as tx:
        tx.emit("agent.updated", actor_id="nick", payload={"agentId": "lead"})


def seed_rows(db: Database) -> None:
    with write_tx(db) as tx:
        seed.insert_users(
            tx, [seed.UserSeed(id="kim", display_name="Kim", role="member")], "t", action=SETUP
        )
        seed.insert_agent(
            tx, seed.AgentSeed(name="filed", session="s", role="lead"), "t", action=IDENTITY
        )


BARE: dict[str, Callable[[Database], object]] = {
    "a new person": lambda db: AuthStore(db).create_user("ada", "Ada", "member", "h"),
    "the first admin": first_admin,
    "an own profile": lambda db: AuthStore(db).update_profile(
        "nick", theme="dark", display_name="New"
    ),
    "a changed account": lambda db: AuthStore(db).update_user(
        "nick", display_name="New", password_hash="h", new_session=SESSION
    ),
    "the initial password": lambda db: AuthStore(db).apply_initial_password("nick", "h"),
    "a login": lambda db: AuthStore(db).create_session_if_current(
        user_id="nick", expected_cred_version=0, rehash="h2", token_hash=SESSION[0],
        expires_at=SESSION[1], user_agent=None,
    ),
    "the seen marker": lambda db: activity_seen.mark_seen(db, "nick", 1),
    "the notice switches": lambda db: notifications.update_prefs(
        db, "nick", types={"mention": False}, dnd_until=iso_after(600)
    ),
    "the seed": seed_rows,
}  # fmt: skip


def rows(db: Database) -> list[list[tuple[object, ...]]]:
    return [
        [tuple(r) for r in db.query(f"SELECT * FROM {table} ORDER BY 1")]  # noqa: S608
        for table in ("principals", "users", "agents", "sessions", "meta", "audit_entries")
    ]


@pytest.mark.parametrize("road", BARE)
def test_an_error_halfway_keeps_nothing(road: str, monkeypatch: pytest.MonkeyPatch) -> None:
    db, _ = world()
    if road == "the first admin":
        open_setup(db)
    event(db)
    before = rows(db)
    halfway: list[object] = []

    def fail(tx: object) -> None:
        halfway.append(rows(db))
        raise RuntimeError("halfway")

    with monkeypatch.context() as broken:
        broken.setattr(write_journal, "observe", fail)
        with pytest.raises(RuntimeError, match="halfway"):
            BARE[road](db)
    assert halfway and halfway[0] != before  # the rows were written, then the error came
    assert rows(db) == before
    BARE[road](db)
    assert rows(db) != before


def new_agent(db: Database) -> None:
    create_agent(
        db, None, actor_id="nick", owner_user_id="nick", name="fresh", display_name="Fresh",
        herdr_session="s", authorization=OWNER,
    )  # fmt: skip


def switched_off(db: Database) -> None:
    AuthStore(db).create_user("ada", "Ada", "admin", "h")
    write_journal.reset_process_state()
    after = AuthStore(db).update_user("ada", role="member", disabled=True)
    assert after is not None
    assert (after.role, after.disabled, after.password_hash) == ("member", True, "h")
    assert after.cred_version == 1  # a login made before this is over


def pinned(db: Database) -> None:
    dm.set_bubbles(db, ["lead"], actor_id="nick", owner_user_id="nick")


def pin_of_a_removed_agent(db: Database) -> None:
    pinned(db)
    write_journal.reset_process_state()
    with write_tx(db) as tx:
        dm.unpin_removed_agent(tx, "lead")


def rename_agent(db: Database) -> None:
    patch_agent(
        db, None, actor_id="nick", owner_user_id="nick", name="lead", revision=1,
        changes={"display_name": "New"}, authorization=OWNER,
    )  # fmt: skip


def removed_agent(db: Database) -> None:
    new_agent(db)
    write_journal.reset_process_state()
    remove_agent(db, None, actor=OWNER, name="fresh")


def removed_lead_of_an_archived_project(db: Database) -> None:
    """The principal is deleted to see what points at it, and put back: its history keeps the name."""
    new_agent(db)
    create_project(db, slug="old", key="OLD", name="Old", lead_id="lead")
    with db.write() as conn:
        conn.execute(
            "UPDATE projects SET lead_id = 'fresh', archived_at = 'now' WHERE slug = 'old'"
        )
    write_journal.reset_process_state()
    remove_agent(db, None, actor=OWNER, name="fresh")


OWNER = Principal(id="nick", kind="user", display_name="N", via="session", role="admin")
ROADS = BARE | {
    "an account switched off": switched_off,
    "pinned chats": pinned,
    "the pin of a removed agent": pin_of_a_removed_agent,
    "a new agent": new_agent,
    "a renamed agent": rename_agent,
    "a removed agent": removed_agent,
    "a removed lead of an archived project": removed_lead_of_an_archived_project,
}
# the rows that each road writes, every one named by its scope
USERS = {
    "a new person": {"insert": 1},
    "the first admin": {"insert": 1},
    "an own profile": {"update": 1},
    "a changed account": {"update": 2},
    "the initial password": {"update": 1},
    "a login": {"update": 1},
    "the seen marker": {"update": 1},
    "the notice switches": {"update": 2},
    "the seed": {"insert": 1},
    "an account switched off": {"update": 3},
    "pinned chats": {"update": 1},
    "the pin of a removed agent": {"update": 1},
}
PRINCIPALS = {
    "a new person": {"insert": 1},
    "the first admin": {"insert": 1},
    "an own profile": {"update": 1},
    "a changed account": {"update": 1},
    "the seed": {"insert": 2},
    "a new agent": {"insert": 1},
    "a renamed agent": {"update": 1},
    "a removed agent": {"delete": 1},
}


@pytest.mark.parametrize("road", ROADS)
def test_each_write_names_its_row_and_columns(road: str) -> None:
    db, _ = world()
    if road == "the first admin":
        open_setup(db)
    event(db)
    write_journal.reset_process_state()
    ROADS[road](db)
    named = {
        (table, op, "covered"): n
        for table, by_road in (("principals", PRINCIPALS), ("users", USERS))
        for op, n in by_road.get(road, {}).items()
    }
    counts = write_journal.counts()
    assert {k: n for k, n in counts.items() if k[0] in ("principals", "users")} == named


def test_an_empty_name_is_refused_before_the_write() -> None:
    """The short form raises on an empty name, so no road may come that far with one."""
    db, _ = world()
    store = AuthStore(db)
    before = rows(db)
    assert store.update_user("", disabled=True) is None
    assert not store.apply_initial_password("", "h")
    assert store.update_profile("", theme="dark", display_name="New") is None
    with pytest.raises(ApiError):
        remove_agent(db, None, actor=OWNER, name="")
    assert rows(db) == before


SERVICE: dict[str, Callable[[AuthService], object]] = {
    "a restricted person": lambda auth: auth.create_user(
        "ada", "Ada", "member", acting=ACTING, restricted=True
    ),
    "another role": lambda auth: auth.update_user("kim", role="admin", acting=ACTING),
    "another role, from the host": lambda auth: auth.update_user("kim", role="admin", acting=HOST),
    "an own name": lambda auth: auth.update_own_profile("kim", theme=None, display_name="New"),
}
ACTING = Acting(actor_id="nick", owner_user_id="nick")


@pytest.mark.parametrize("road", SERVICE)
def test_what_follows_an_account_change_is_in_its_own_transaction(
    road: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rules, the roles and the audit get THE transaction of the change: a second object on the
    same connection has no journal, so what it writes could never be named."""
    db, _ = world()
    auth = AuthService(db)
    auth.create_user("kim", "Kim", "member", acting=HOST)
    made: list[Tx] = []
    real = Tx.__init__

    def counted(self: Tx, *args: Any) -> None:
        made.append(self)
        real(self, *args)

    monkeypatch.setattr(Tx, "__init__", counted)
    audits = len(rows(db)[-1])
    SERVICE[road](auth)
    assert len(made) == 1 and len(rows(db)[-1]) == audits + 1


HASH = "$argon2id$planted-hash"
HASHES: dict[str, Callable[[AuthStore], object]] = {
    "a new person": lambda store: store.create_user("ada", "Ada", "member", HASH),
    "a new password": lambda store: store.update_user("nick", password_hash=HASH),
    "the initial password": lambda store: store.apply_initial_password("nick", HASH),
    "a login": lambda store: store.create_session_if_current(
        user_id="nick", expected_cred_version=0, rehash=HASH, token_hash=SESSION[0],
        expires_at=SESSION[1], user_agent=None,
    ),
}  # fmt: skip


@pytest.mark.parametrize("named", [True, False], ids=["named", "not named"])
@pytest.mark.parametrize("road", HASHES)
def test_a_password_hash_is_never_in_the_journal_or_the_log(
    road: str, named: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Also when a write is not named, since that is the one the log speaks about."""
    db, _ = world()
    write_journal.sandbox(db)  # the write that is not named is planted, not a gap
    write_journal.reset_process_state()
    caplog.set_level(logging.DEBUG)
    kept: list[object] = []
    real = write_journal.observe

    def look(tx: Tx) -> None:
        kept.extend(tuple(r) for r in tx.query("SELECT * FROM temp.write_journal"))
        kept.append(tx.write_scopes)
        real(tx)

    monkeypatch.setattr(write_journal, "observe", look)
    if not named:
        monkeypatch.setattr(account_store, "authorize", lambda *_args, **_kw: nullcontext())
    HASHES[road](AuthStore(db))
    assert db.query("SELECT 1 FROM users WHERE password_hash = ?", (HASH,))  # it was written
    assert len(kept) > 1 and "planted" not in repr(kept)
    assert bool(caplog.records) is not named and "planted" not in caplog.text


# who may use the four helpers that `scripts/standing-writers.txt` names in place of their callers
STANDING_CALLERS = {
    "add_account": [
        "auth/store.py.AuthStore.complete_setup",
        "auth/store.py.AuthStore.create_user",
        "seed/config_loader.py.insert_users",
    ],
    "_change_account": ["auth/store.py.AuthStore.update_user"],
    "_make_lead": ["domain/agent_admin.py.set_lead"],
    "set_disabled_in_tx": [
        "auth/agents.py.AgentKeys.update_agent",
        "domain/agent_admin.py.patch_agent",
    ],
    # and these bring the lead's triage role in line after it
    "follow_agent": [
        "auth/agents.py.AgentKeys.update_agent",
        "domain/agent_admin.py.patch_agent",
    ],
}


def test_only_these_roads_change_who_has_a_standing_role() -> None:
    """A new road must also decide the project roles, and the list no longer sees it, so it shows
    here first. Any use of the name counts, not only a call."""
    package = Path(crewhub_loops.__file__).parent
    found: dict[str, list[str]] = {name: [] for name in STANDING_CALLERS}

    def look(node: ast.AST, place: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = place
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                inner = f"{place}.{child.name}"
            used = [getattr(child, field, None) for field in ("id", "attr", "value")]
            if isinstance(child, ast.alias) and child.asname:
                used.append(child.name)
            for name in found:
                if name in used:
                    found[name].append(inner)
            look(child, inner)

    for file in package.rglob("*.py"):
        text = file.read_text(encoding="utf-8")
        if any(name in text for name in found):
            look(ast.parse(text), file.relative_to(package).as_posix())
    assert {name: sorted(places) for name, places in found.items()} == STANDING_CALLERS
    # who switches an agent on or off also decides about the triage role of a lead
    assert set(found["set_disabled_in_tx"]) <= set(found["follow_agent"])
