"""CL-307: a claude lane can be set to the STANDARD account (number 1, whose folder is null) through the lane write, and the export takes that row; account 2 as before; nothing sent
stays NULL and stays the refused row; an unknown number, a number together with a folder and a number for another program are refused with their sentence."""

import pytest

from conftest import TEST_HOME as HOME
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agents, export
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from world_db import migrated

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")


def world() -> Database:
    db = Database(":memory:")
    migrated(db)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'n', ?), ('boing', 'agent', 'b', ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)", (now,)
        )
    return db


def put(db: Database, kind: str = "claude", **account: object) -> None:
    agents.upsert_lane(
        db,
        None,
        actor=OWNER,
        name="boing",
        session="s",
        pane="p1",
        kind=kind,
        model="opus",
        effort=None,
        cwd=f"{HOME}/proj",
        account_dir=account.get("account_dir"),
        account_id=account.get("account_id"),
    )  # type: ignore[arg-type]


def row(db: Database) -> tuple[object, str]:
    """(desired_account, the lane's columns in the export, or the refusal's code)."""
    inv = export.load(db, now_iso())
    lane = next(lane for lane in inv.lanes if lane["name"] == "boing")
    try:
        return lane["desired_account"], " ".join(export._lane_columns(lane, inv))
    except export._RowError as refused:
        return lane["desired_account"], f"REFUSED {refused.what}:{refused.reason}"


def test_a_lane_can_be_set_to_the_standard_account_and_the_export_takes_it() -> None:
    db = world()
    with pytest.raises(ApiError) as nothing:
        put(
            db
        )  # CL-388: nothing sent for a claude lane is refused (409), no "no account" row is written
    assert nothing.value.status == 409 and "a claude lane needs an account" in str(
        nothing.value.message
    )
    put(db, "codex")  # another program has no account: still fine
    put(db, account_id=1)
    account, columns = row(db)
    assert (
        account == 1 and "CLAUDE_CONFIG_DIR" not in columns
    )  # the standard account: no folder in the row
    put(db, account_id=2)
    account, columns = row(db)
    assert account == 2 and "CLAUDE_CONFIG_DIR=" in columns  # account 2 as before
    put(
        db, account_dir="claude-account-2"
    )  # the old road (the basename) still resolves (CL-491: the seeded placeholder)
    assert row(db)[0] == 2
    for kwargs, kind, sentence in (
        ({"account_id": 99}, "claude", "there is no claude account with that number"),
        ({"account_id": 1}, "codex", "only a claude lane has an account"),
        ({"account_id": 1, "account_dir": "x"}, "claude", "Send accountId or accountDir, not both"),
    ):
        with pytest.raises(ApiError) as refused:
            put(db, kind, **kwargs)
        assert sentence in str(refused.value.message), kwargs
    assert row(db)[0] == 2  # a refusal changed nothing


def test_an_old_claude_lane_without_an_account_no_longer_stops_the_export_and_is_repaired_once() -> (
    None
):
    """CL-397: a claude lane with a NULL account (a row from before CL-388) used to end the WHOLE export in `export_mismatch` (account:missing). It is exported as the standard account (no
    folder, as account 1 is), the way back matches, and the one-time repair gives it account 1: only kind claude AND a NULL account, the revision moves, a second run finds nothing."""
    db = world()
    now = now_iso()
    with db.write() as conn:
        for name in ("ruby", "zed"):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
    put(db, account_id=1)  # boing: claude
    for name, pane, kind, account in (("ruby", "p2", "codex", None), ("zed", "p3", "claude", 2)):
        agents.upsert_lane(
            db, None, actor=OWNER, name=name, session="s", pane=pane, kind=kind, model="opus",
            effort=None, cwd=f"{HOME}/{name}", account_dir=None, account_id=account,
        )  # type: ignore[arg-type]  # fmt: skip
    with db.write() as conn:  # the old row: written before the server refused it
        conn.execute("UPDATE agent_lanes SET desired_account = NULL WHERE agent_id = 'boing'")
    assert "REFUSED" not in row(db)[1]  # the lane's columns, no refusal
    made = export.create(db, {name: "" for name in export.FILES}, OWNER_ID)
    assert made["generation"]  # the export completed: no export_mismatch, the round trip matched
    revisions = {
        r["agent_id"]: r["revision"] for r in db.query("SELECT agent_id, revision FROM agent_lanes")
    }
    assert agents.repair_claude_lanes_without_account(db) == (["boing"], 0)
    after = {
        r["agent_id"]: (r["desired_account"], r["revision"])
        for r in db.query("SELECT * FROM agent_lanes")
    }
    assert after["boing"] == (1, revisions["boing"] + 1)  # the standard account, the revision moved
    assert after["ruby"] == (None, revisions["ruby"])  # another program: untouched
    assert after["zed"] == (2, revisions["zed"])  # a lane with an account: untouched
    assert agents.repair_claude_lanes_without_account(db) == (
        [],
        0,
    )  # one time: nothing the second run


def test_the_repair_ignores_an_old_open_action_and_a_missing_account_row_is_refused() -> None:
    """CL-397 (outside review r1), CL-610: (1) a lane with an old unfinished row of the frozen `agent_actions` is repaired like any other (nothing writes that table, so no check on it); (2) a lane that points at an account row that is GONE is refused by the
    export (`account:no_such_account`), never exported as the standard account, which a NULL account is."""
    db = world()
    put(db, account_id=1)
    with db.write() as conn:
        conn.execute("UPDATE agent_lanes SET desired_account = NULL WHERE agent_id = 'boing'")
        lane = conn.execute("SELECT id FROM agent_lanes WHERE agent_id = 'boing'").fetchone()
        conn.execute(
            "INSERT INTO agent_actions (id, kind, lane_id, params, params_hash, expected_revision, state, requested_by, attempt, created_at)"
            f" VALUES ('aa_1', 'restart', ?, '{{}}', ?, 1, 'running', '{OWNER_ID}', 1, ?)",
            (lane["id"], "0" * 64, now_iso()),
        )
    assert agents.repair_claude_lanes_without_account(db) == (
        ["boing"],
        0,
    )  # an old unfinished row of the frozen table no longer holds the lane: repaired, none skipped
    with db.exclusive("test: a PRAGMA is a setting of the connection") as raw:
        raw.execute("PRAGMA foreign_keys = OFF")  # the account row is deleted with the keys off
    with db.write() as conn:
        conn.execute("UPDATE agent_lanes SET desired_account = 99 WHERE agent_id = 'boing'")
    assert row(db)[1] == "REFUSED account:no_such_account"
    with pytest.raises(ApiError) as refused:
        export.create(db, {name: "" for name in export.FILES}, OWNER_ID)
    assert refused.value.code == "export_mismatch"
