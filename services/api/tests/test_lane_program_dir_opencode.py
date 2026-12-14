"""CL-770 (1 of 4), in memory, no app: an opencode lane carries its own settings folder in the
column CL-744 made (`desired_program_dir`), told to its pane as OPENCODE_CONFIG_DIR. The narrow
road and lead.new set it with the audit line; a claude lane still has none; a kind change with a
stored folder waits until it is cleared (a codex home is not an opencode folder, and back); the
variable is derived, never stored env; the export writes it, the import reads it back into the
column and refuses it on a lane of another kind."""

import json

import pytest

from conftest import TEST_HOME as HOME
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.owner_requests import LaneSetPayload, LeadNewPayload
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import agents, export
from crewhub_loops.domain import inventory as inv
from crewhub_loops.domain import owner_requests as requests
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from test_lane_account import OWNER, world
from test_lane_program_dir import lane, put

FOLDER = f"{HOME}/.opencode-two"
MODEL = "anthropic/claude-sonnet-5-5"


def opencode_world() -> Database:
    """The test world, its codex lead `press-lead` turned into an opencode lead (no folder yet)."""
    db = world()
    with db.write() as conn:
        conn.execute(
            "UPDATE agent_lanes SET kind = 'opencode', desired_model = ?, desired_effort = NULL"
            " WHERE agent_id = 'press-lead'",
            (MODEL,),
        )
    return db


def test_an_opencode_lane_gets_its_folder_through_the_narrow_road_and_lead_new_audited() -> None:
    db = opencode_world()
    done = put(db, OWNER, FOLDER)
    assert done["outcome"] == "changed" and lane(db)["desired_program_dir"] == FOLDER
    audits = db.query("SELECT evidence FROM audit_entries WHERE action = 'lanes.program_dir'")
    assert [a["evidence"] for a in audits] == [f'{{"from":null,"to":"{FOLDER}","revision":2}}']
    with pytest.raises(ApiError) as claude:  # a claude lane still keeps its account
        put(db, OWNER, FOLDER, "loop-lead")
    assert claude.value.status == 409
    with pytest.raises(ApiError) as shaped:
        rules.validate_program_dir("claude", FOLDER)
    assert shaped.value.status == 400 and "codex or opencode" in shaped.value.message
    # a kind change with a stored folder waits until it is cleared: the folder is its kind's own
    with db.write() as conn:
        again = dict(name="press-lead", session="s", pane="w1:p2", kind="codex", model="gpt-6",
                     cwd=f"{HOME}/proj")  # fmt: skip
        with pytest.raises(ApiError) as kind_change:
            requests._lane_set_prepare(Tx(conn), LaneSetPayload(**again))
        assert kind_change.value.status == 409 and "clear it first" in kind_change.value.message
    with pytest.raises(ApiError) as upsert:
        agents.upsert_lane(
            db, None, actor=OWNER, name="press-lead", session="s", pane="w1:p2", kind="codex",
            model="gpt-6", effort="high", cwd=f"{HOME}/x", account_dir=None,
        )  # fmt: skip
    assert upsert.value.status == 409 and lane(db)["kind"] == "opencode"
    # lead.new: a NEW opencode lane with its folder, the narrow road's audit line
    with db.write() as conn:
        tx = Tx(conn)
        wanted = LeadNewPayload(name="fresh", key_digest="a" * 64, program_dir=FOLDER,
                                session="s", kind="opencode", model=MODEL, cwd=f"{HOME}/proj")  # fmt: skip
        target, expect, card = requests._lead_new_prepare(tx, wanted)
        assert card["after"]["program folder"] == FOLDER
        row = {"id": "or_none", "target": target, "expect": json.dumps(expect),
               "payload": wanted.model_dump_json(by_alias=True)}  # fmt: skip
        requests._lead_new_run(tx, row, OWNER_ID)
        made = conn.execute(
            "SELECT id, desired_program_dir FROM agent_lanes WHERE agent_id = 'fresh'"
        ).fetchone()
        assert made["desired_program_dir"] == FOLDER
        audit = conn.execute(
            "SELECT target_id FROM audit_entries WHERE action = 'lanes.program_dir'"
            " AND target_id = ?",
            (made["id"],),
        ).fetchall()
        assert len(audit) == 1


def test_the_export_writes_opencode_config_dir_and_the_import_reads_it_back_never_as_env() -> None:
    db = opencode_world()
    with db.write() as conn:  # a pane and a folder under the test's HOME: the lanes are exported
        conn.execute(
            "UPDATE agent_lanes SET pane = 'w1:p' || sort, cwd = ? || '/' || name,"
            " desired_model = CASE kind WHEN 'opencode' THEN desired_model ELSE 'm1' END,"
            " desired_effort = CASE kind WHEN 'opencode' THEN NULL ELSE 'high' END",
            (HOME,),
        )
    put(db, OWNER, FOLDER)
    for key in ("OPENCODE_CONFIG_DIR", "CODEX_HOME"):  # derived, never stored env
        with pytest.raises(ApiError) as derived:
            rules.validate_env({key: FOLDER})
        assert "is derived, never stored" in derived.value.message, key
    now = now_iso()
    inventory = export.load(db, now)
    sources = {name: "" for name in export.FILES}
    export.build(inventory, sources, now, home=HOME)  # re-imports its bundle and compares
    tsv, problems = export.render_tsv(inventory)
    assert problems == []
    rows = {c[1]: c for c in (line.split("\t") for line in tsv.splitlines() if line[:1] != "#")}
    env = rows["press-lead"][7].split(";")
    assert f"OPENCODE_CONFIG_DIR={FOLDER}" in env and not any("CODEX_HOME" in e for e in env)
    assert "OPENCODE_CONFIG_DIR" not in rows["loop-lead"][7]
    scratch = Database(":memory:")
    migrate(scratch.conn)
    report = inv.import_inventory(
        scratch, {**sources, export.TSV: tsv}, home=HOME, timezone=inv.TIMEZONE, now=now
    )
    assert [p for p in report.problems if p.file == export.TSV] == []
    back = scratch.query_one(
        "SELECT kind, desired_program_dir, env FROM agent_lanes WHERE name = 'press-lead'"
    )
    assert back is not None and back["kind"] == "opencode"
    assert back["desired_program_dir"] == FOLDER and "OPENCODE_CONFIG_DIR" not in back["env"]
    # a claude row, or an opencode row that names a codex home: refused, never stored
    for name, wrong in (("loop-lead", f"OPENCODE_CONFIG_DIR={FOLDER}"),
                        ("press-lead", f"CODEX_HOME={FOLDER}")):  # fmt: skip
        cols = list(rows[name])
        cols[7] = wrong
        changed = tsv.replace("\t".join(rows[name]), "\t".join(cols))
        assert changed != tsv
        assert any(p.code == "env:program_dir" for p in inv.parse_tsv(changed)[1]), name
