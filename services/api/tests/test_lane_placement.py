"""CL-286 piece B: a lane says where its agent is started (`placement`: split, tab, space), the lead start hands it to the host as `where`, and a lead start can be answered `no_session`."""

import shutil
import sqlite3
from pathlib import Path

import pytest

from conftest import TEST_HOME as HOME
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import MIGRATIONS_DIR
from crewhub_loops.domain import agents, inventory
from crewhub_loops.domain import lead_starts as ls
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from world_db import migrated

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
HOST = "hs_AAAAAAAAAAAA"


def world() -> Database:
    db = Database(":memory:")
    migrated(db)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'n', ?),"
            " ('boing', 'agent', 'b', ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, 'h', 1, ?)", (HOST, now)
        )  # CL-768: THE local host, with a live key
        conn.execute(
            "INSERT INTO host_keys (fingerprint, host_id, digest, created_at) VALUES ('fp-h', ?, 'digest-h', ?)",
            (HOST, now),
        )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)", (now,)
        )
    return db


def put(db: Database, where: str | None = None) -> None:
    agents.upsert_lane(
        db, None, actor=OWNER, name="boing", session="s", pane="p1", kind="claude", model="opus",
        effort=None, cwd=f"{HOME}/proj", account_dir=None, account_id=1, where=where,
    )  # fmt: skip


def last_evidence(db: Database) -> str:
    return db.query_one("SELECT evidence FROM audit_entries ORDER BY rowid DESC LIMIT 1")[
        "evidence"
    ]


def placement(db: Database) -> str:
    return db.query_one("SELECT placement FROM agent_lanes WHERE agent_id = 'boing'")["placement"]


def test_a_lane_write_stores_where_keeps_it_when_absent_and_refuses_an_unknown_one() -> None:
    db = world()
    put(db)
    assert placement(db) == "split"  # an older CLI never sends it: split
    put(db, "tab")
    assert placement(db) == "tab"
    assert '"where"' in last_evidence(db)  # the audit row says it was sent
    put(db)
    assert placement(db) == "tab"  # absent keeps the stored one
    with pytest.raises(ApiError):
        put(db, "window")
    assert placement(db) == "tab"
    assert '"where"' not in last_evidence(
        db
    )  # the last (refused) write left no row; the one before did not send it


def test_the_lead_start_hands_the_lane_where_to_the_host_and_no_session_is_an_answer() -> None:
    db = world()
    put(db)
    first = ls.request_start(db, "boing", OWNER_ID)
    assert ls.open_for_host(db, HOST)[0]["lane"]["where"] == "split"
    ls.answer(db, None, HOST, first["id"], "no_session")
    assert ls.last_request(db, "boing")["answer"] == "no_session"
    put(db, "space")
    ls.request_start(db, "boing", OWNER_ID)
    assert ls.open_for_host(db, HOST)[0]["lane"]["where"] == "space"
    with pytest.raises(ApiError):  # the set is closed: one word more, nothing else
        ls.answer(db, None, HOST, ls.last_request(db, "boing")["id"], "no_such_word")


def test_migration_060_keeps_every_request_widens_the_answer_check_and_old_lanes_read_split(
    tmp_path: Path,
) -> None:
    old = tmp_path / "m"
    old.mkdir()
    for path in MIGRATIONS_DIR.glob("*.sql"):
        if int(path.name.split("_")[0]) <= 59:
            shutil.copy(path, old / path.name)
    db = Database(":memory:")
    assert migrated(db, old) == 59
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'n', ?),"
            " ('boing', 'agent', 'b', ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd, lifecycle, sort)"
            " VALUES ('la_1', 'boing', 's', 'boing', 'claude', 'w1:p1', 'w1', '/home/x', 'fixed', 1)"
        )
        conn.execute(
            "INSERT INTO lead_start_requests (id, agent_id, requested_by, requested_at, answered_at, answer)"
            f" VALUES ('ls_1', 'boing', '{OWNER_ID}', ?, ?, 'ok')",
            (now, now),
        )
        conn.execute(
            f"INSERT INTO lead_start_requests (id, agent_id, requested_by, requested_at) VALUES ('ls_2', 'boing', '{OWNER_ID}', ?)",
            (now,),
        )
    assert migrated(db) >= 60
    assert db.query_one("SELECT placement FROM agent_lanes")["placement"] == "split"
    rows = {
        r["id"]: r["answer"]
        for r in db.conn.execute("SELECT id, answer FROM lead_start_requests").fetchall()
    }
    assert rows == {"ls_1": "ok", "ls_2": None}
    with db.write() as conn:
        conn.execute(
            "UPDATE lead_start_requests SET answered_at = ?, answer = 'no_session' WHERE id = 'ls_2'",
            (now,),
        )
    with pytest.raises(sqlite3.IntegrityError):  # the CHECK is still a closed list
        with db.write() as conn:
            conn.execute("UPDATE lead_start_requests SET answer = 'nope' WHERE id = 'ls_1'")
    with pytest.raises(
        sqlite3.IntegrityError
    ):  # at most one OPEN request per lead: the index came back
        with db.write() as conn:
            for n in (3, 4):
                conn.execute(
                    "INSERT INTO lead_start_requests (id, agent_id, requested_by, requested_at)"
                    f" VALUES (?, 'boing', '{OWNER_ID}', ?)",
                    (f"ls_{n}", now),
                )


def test_an_inventory_file_without_a_placement_imports_as_split_and_leaves_a_stored_one() -> None:
    db = Database(":memory:")
    migrated(db)
    head = "# session\tname\tkind\tpane\tcwd\tresume-session-id\textra-args\tenv\n"
    texts = {
        "agents.tsv": head + f"s\tboing\tclaude\tp1\t{HOME}/proj\t-\t--model opus\t\n",
        "MODELS.md": "",
        "nameplates.toml": "",
    }
    report = inventory.import_inventory(db, texts)
    assert not report.problems, report.problems
    assert placement_of(db) == "split"  # an export made before this change has no key
    with db.write() as conn:
        conn.execute("UPDATE agent_lanes SET placement = 'tab'")
    inventory.import_inventory(db, texts)
    assert placement_of(db) == "tab"  # the file neither carries nor touches it


def placement_of(db: Database) -> str:
    return db.query_one("SELECT placement FROM agent_lanes WHERE name = 'boing'")["placement"]


def test_a_lane_write_bound_to_the_revision_read_is_refused_after_a_change_and_never_reopens_a_close() -> (
    None
):
    """CL-408: setup writes a restarted agent's pane bound to the revision it read before the restart."""
    db = world()
    put(db)
    revision = db.query_one("SELECT revision FROM agent_lanes WHERE agent_id = 'boing'")["revision"]
    with db.write() as conn:  # the owner closes the lane meanwhile (a close raises the revision)
        conn.execute(
            "UPDATE agent_lanes SET closed_at = ?, lifecycle = 'closed', revision = revision + 1 WHERE agent_id = 'boing'",
            (now_iso(),),
        )
    with pytest.raises(ApiError) as stale:
        agents.upsert_lane(
            db, None, actor=OWNER, name="boing", session="s", pane="p2", kind="claude",
            model="opus", effort=None, cwd=f"{HOME}/proj", account_dir=None, account_id=1,
            expected_revision=revision,
        )  # fmt: skip
    assert stale.value.code == "request_stale"
    row = db.query_one("SELECT pane, closed_at FROM agent_lanes WHERE agent_id = 'boing'")
    assert row["pane"] == "p1" and row["closed_at"] is not None  # nothing written, still closed
