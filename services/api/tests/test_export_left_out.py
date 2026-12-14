"""CL-573 (a block seen on prod, 26/10): a lane row with no pane whose agent is disabled is left out of the
export and named in its report; an enabled, open lane that once ran, without a pane, still refuses it."""

import pytest

from conftest import TEST_HOME as HOME
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import export
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

SOURCES = {name: "" for name in export.FILES}


def world(*, ghost_disabled: bool, ghost_ran: bool) -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for name in (OWNER_ID, "ghost", "boing"):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
            if name != OWNER_ID:
                conn.execute(
                    "INSERT INTO agents (principal_id, herdr_session, role, disabled) VALUES (?, 's', 'lead', ?)",
                    (name, int(ghost_disabled and name == "ghost")),
                )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, cwd, desired_model)"
            " VALUES ('l1', 'boing', 's', 'boing', 'codex', 'p1', ?, 'gpt-5')",
            (f"{HOME}/proj",),
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind) VALUES ('l2', 'ghost', 's', 'ghost', 'codex')"
        )
        if ghost_ran:
            conn.execute(
                "INSERT INTO lead_start_requests (id, agent_id, requested_by, requested_at, answered_at, answer)"
                f" VALUES ('r1', 'ghost', '{OWNER_ID}', ?, ?, 'ok')",
                (now, now),
            )
    return db


def test_a_disabled_lead_lane_without_a_pane_is_left_out_and_an_open_one_still_refuses() -> None:
    now = now_iso()
    db = world(ghost_disabled=True, ghost_ran=True)
    inventory = export.load(db, now)
    bundle = export.build(inventory, SOURCES, now, home=HOME)
    assert bundle.diff["leftOut"] == ["left out: s/ghost: no pane (disabled)"]
    kept = export.redact_diff(
        export.allow_diff(bundle.diff, inventory)
    )  # what the generation records
    assert kept["leftOut"] == bundle.diff["leftOut"]
    assert "ghost" not in "".join(bundle.files.values())
    assert "boing" in bundle.files[export.TSV]
    # CL-595: the same disabled lane naming a (dead) pane is left out too; boing stays
    with db.write() as conn:
        conn.execute("UPDATE agent_lanes SET pane = 'p9' WHERE id = 'l2'")
    assert export.build(export.load(db, now), SOURCES, now, home=HOME).diff["leftOut"] == [
        "left out: s/ghost: disabled"
    ]

    # enabled, open, once ran: refused as before
    db = world(ghost_disabled=False, ghost_ran=True)
    with pytest.raises(ApiError) as refused:
        export.build(export.load(db, now), SOURCES, now, home=HOME)
    assert refused.value.code == "export_mismatch"
    # enabled, open, never started: left out with its own word
    db = world(ghost_disabled=False, ghost_ran=False)
    left = export.build(export.load(db, now), SOURCES, now, home=HOME).diff["leftOut"]
    assert left == ["left out: s/ghost: no pane (never started)"]
