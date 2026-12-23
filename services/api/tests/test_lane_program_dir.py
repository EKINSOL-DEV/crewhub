"""CL-744 (1 of 4), in memory, no app: a codex lane carries its program's own folder (`desired_program_dir`, its codex home). The owner sets it
through the narrow road of `lanes.model` (one `lanes.program_dir` audit row; every refusal writes nothing); a later lane write that does not name
it keeps it, a lane that turns claude holds none (the column's CHECK as well); admins see it, others do not; the export writes it as CODEX_HOME
in the lane's env, the import reads it back into the column (never as stored env) and the restore helper takes it."""

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from conftest import TEST_HOME as HOME
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.inventory import lane_out
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.owner_requests import LaneSetPayload, LeadNewPayload
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import agents, export
from crewhub_loops.domain import inventory as inv
from crewhub_loops.domain import owner_requests as requests
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from test_lane_account import OTHER_TEAM, OWNER, STALE, world
from world_db import migrated

HOME_DIR = f"{HOME}/.codex-two"
_spec = importlib.util.spec_from_file_location(
    "crewhub_restore_cl744", Path(__file__).resolve().parents[3] / "clients" / "crewhub_restore.py"
)
assert _spec is not None and _spec.loader is not None
restore = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(restore)


def lane(db: Database, name: str = "press-lead") -> dict[str, object]:
    row = db.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (name,))
    assert row is not None
    return dict(row)


def put(
    db: Database, actor: object, folder: str | None, name: str = "press-lead"
) -> dict[str, object]:
    return agents.set_lane_program_dir(
        db, None, actor=actor, name=name, program_dir=folder, owner_user_id=OWNER_ID
    )


def test_the_owner_sets_a_codex_lanes_home_once_audited_and_every_refusal_writes_nothing() -> None:
    db = world()
    before = lane(db)

    def refused(actor: object, folder: str | None, name: str = "press-lead") -> ApiError:
        with pytest.raises(ApiError) as caught:
            put(db, actor, folder, name)
        return caught.value

    assert refused(OTHER_TEAM, HOME_DIR).code == "not_your_team"
    assert refused(STALE, HOME_DIR).code == "not_your_team"
    assert refused(OWNER, HOME_DIR, "loop-lead").status == 409  # a claude lane keeps its account
    for bad in ("relative/dir", f"{HOME}/../x", f"{HOME}//x", f"{HOME}/x/", "/", f"{HOME}/a b"):
        assert refused(OWNER, bad).status == 400, bad
    assert lane(db) == before and not db.query("SELECT 1 FROM audit_entries")
    done = put(db, OWNER, HOME_DIR)
    assert done["outcome"] == "changed" and lane(db)["desired_program_dir"] == HOME_DIR
    assert {k: v for k, v in lane(db).items() if k not in ("desired_program_dir", "revision")} == {
        k: v for k, v in before.items() if k not in ("desired_program_dir", "revision")
    }, "nothing else of the lane moved"
    assert put(db, OWNER, HOME_DIR)["outcome"] == "unchanged"
    assert put(db, OWNER, None)["outcome"] == "changed" and lane(db)["desired_program_dir"] is None
    audits = db.query(
        "SELECT actor_id, evidence FROM audit_entries WHERE action = 'lanes.program_dir'"
    )
    assert [(a["actor_id"], a["evidence"]) for a in audits] == [
        (OWNER_ID, f'{{"from":null,"to":"{HOME_DIR}","revision":2}}'),
        (OWNER_ID, f'{{"from":"{HOME_DIR}","to":null,"revision":3}}'),
    ]
    put(db, OWNER, HOME_DIR)
    view = next(v for v in agents.list_lanes(db) if v.row["agent_id"] == "press-lead")
    assert lane_out(view, admin=True).program_dir == HOME_DIR  # a host fact: admins only
    assert lane_out(view, admin=False).program_dir is None


def test_only_the_narrow_road_sets_the_home_and_a_kind_change_waits_until_it_is_cleared() -> None:
    """Sol r1 P1 (1) and (2): the general lane write REFUSES a folder (a sentence, never ignored) and keeps the stored one; a kind change
    while a folder is stored is refused until the narrow road clears it."""
    db = world()
    put(db, OWNER, HOME_DIR)

    def write(kind: str, **more: object) -> dict[str, object]:
        return agents.upsert_lane(
            db, None, actor=OWNER, name="press-lead", session="s", pane="w1:p2", kind=kind,
            model="gpt-6", effort="high", cwd=f"{HOME}/x", account_dir=None, **more,
        )  # fmt: skip

    def refused(kind: str, **more: object) -> ApiError:
        with pytest.raises(ApiError) as caught:
            write(kind, **more)
        return caught.value

    write("codex")  # the write after a start, which does not name the folder, keeps it
    assert lane(db)["desired_program_dir"] == HOME_DIR
    stored = lane(db)
    narrow = refused("codex", program_dir=f"{HOME}/.codex-other")
    assert narrow.status == 422 and "lane/program-dir" in narrow.message
    for kind, more in (("claude", {"account_id": 1}), ("opencode", {})):
        changed = refused(kind, **more)
        assert changed.status == 409 and "clear it first" in changed.message
    assert lane(db) == stored, "a refused write wrote nothing"
    put(db, OWNER, None)  # cleared through the narrow road: now the kind may change
    write("claude", account_id=1)
    assert lane(db)["kind"] == "claude" and lane(db)["desired_program_dir"] is None
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:  # the column's own CHECK
        conn.execute(
            "UPDATE agent_lanes SET desired_program_dir = ? WHERE agent_id = 'press-lead'",
            (HOME_DIR,),
        )


def test_lead_new_gives_a_new_codex_lane_its_home_with_the_audit_line_and_lane_set_refuses_one() -> (
    None
):
    """Sol r1 P1 (1): the owner's confirmed lead.new writes a NEW lane's folder with the narrow road's audit line; lane.set never sets
    one (a sentence), and its card shows the folder it keeps."""
    db = world()
    lane_fields = dict(session="s", kind="codex", model="gpt-6", cwd=f"{HOME}/proj")
    with db.write() as conn:
        tx = Tx(conn)
        wanted = LeadNewPayload(
            name="fresh", key_digest="a" * 64, program_dir=HOME_DIR, **lane_fields
        )
        target, expect, card = requests._lead_new_prepare(tx, wanted)
        assert card["after"]["program folder"] == HOME_DIR  # the owner sees it before the click
        row = {"id": "or_none", "target": target, "expect": json.dumps(expect),
               "payload": wanted.model_dump_json(by_alias=True)}  # fmt: skip
        done = requests._lead_new_run(tx, row, OWNER_ID)
        made = conn.execute(
            "SELECT id, desired_program_dir, revision FROM agent_lanes WHERE agent_id = 'fresh'"
        ).fetchone()
        assert made["desired_program_dir"] == HOME_DIR and done["revision"] == made["revision"]
        audit = conn.execute(
            "SELECT actor_id, target_id, evidence FROM audit_entries WHERE action = 'lanes.program_dir'"
        ).fetchall()
        assert [(a["actor_id"], a["target_id"]) for a in audit] == [(OWNER_ID, made["id"])]
        assert f'"to":"{HOME_DIR}"' in audit[0]["evidence"]
        again = dict(name="press-lead", pane="w1:p2", **lane_fields)
        with pytest.raises(ApiError) as caught:
            requests._lane_set_prepare(tx, LaneSetPayload(program_dir=HOME_DIR, **again))
        assert caught.value.status == 422 and "lane/program-dir" in caught.value.message
    put(db, OWNER, HOME_DIR)
    with db.write() as conn:
        card = requests._lane_set_prepare(Tx(conn), LaneSetPayload(**again))[2]
        assert card["after"]["program folder"] == HOME_DIR  # kept, and the card says so
        with pytest.raises(ApiError) as caught:
            requests._lane_set_prepare(
                Tx(conn), LaneSetPayload(**{**again, "kind": "claude"}, account_id=1)
            )
        assert caught.value.status == 409 and "clear it first" in caught.value.message


def test_whoever_may_start_a_codex_lane_reads_its_saved_home_and_another_lead_is_refused() -> None:
    """The coordinator's route (#1721): the crewhub lead's key and the owner (its login, and the
    admin read) start an existing codex lane with its saved folder; another lead's key is refused."""
    db = world()
    put(db, OWNER, HOME_DIR)
    lead_key = Principal(
        id="boing", kind="agent", display_name="b", via="key", agent_role="lead", key_scope="admin"
    )

    def read(actor: object) -> dict[str, object]:
        return agents.lane_program_dir_for_start(db, actor=actor, name="press-lead")

    with pytest.raises(ApiError) as other:  # boing is still a plain lead: another lead's key
        read(lead_key)
    assert other.value.code == "not_your_team"
    with db.write() as conn:
        conn.execute("UPDATE agents SET is_crewhub_lead = 1 WHERE principal_id = 'boing'")
    for actor in (lead_key, OWNER):
        assert read(actor) == {
            "name": "press-lead", "lane": True, "kind": "codex", "program_dir": HOME_DIR,
            "revision": lane(db)["revision"],
        }  # fmt: skip
    # the owner's login: any lane, the operator lead's too, which its agent view hides
    assert agents.lane_program_dir_for_login(db, "press-lead")["program_dir"] == HOME_DIR
    assert requests.agent_context(db, "loop-lead")["lane"] is None
    assert agents.lane_program_dir_for_login(db, "loop-lead") == {
        "name": "loop-lead", "lane": True, "kind": "claude", "program_dir": None,
        "revision": lane(db, "loop-lead")["revision"],
    }  # fmt: skip
    assert (
        agents.lane_program_dir_for_start(db, actor=OWNER, name="loop-lead")["program_dir"] is None
    )


def test_the_export_writes_the_home_as_codex_home_and_the_import_and_the_restore_read_it_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = world()
    with db.write() as conn:  # a pane and a folder under the test's HOME: the lanes are exported
        conn.execute(
            "UPDATE agent_lanes SET pane = 'w1:p' || sort, cwd = ? || '/' || name,"
            " desired_model = 'm1', desired_effort = 'high'",
            (HOME,),
        )
    put(db, OWNER, HOME_DIR)
    now = now_iso()
    inventory = export.load(db, now)
    sources = {name: "" for name in export.FILES}
    export.build(inventory, sources, now, home=HOME)  # re-imports its bundle and compares
    tsv, problems = export.render_tsv(inventory)
    assert problems == []
    rows = {c[1]: c for c in (line.split("\t") for line in tsv.splitlines() if line[:1] != "#")}
    assert f"CODEX_HOME={HOME_DIR}" in rows["press-lead"][7].split(";")
    assert "CODEX_HOME" not in rows["loop-lead"][7]
    scratch = Database(":memory:")
    migrated(scratch)
    report = inv.import_inventory(
        scratch, {**sources, export.TSV: tsv}, home=HOME, timezone=inv.TIMEZONE, now=now
    )
    assert [p for p in report.problems if p.file == export.TSV] == []
    back = scratch.query_one(
        "SELECT desired_program_dir, env FROM agent_lanes WHERE name = 'press-lead'"
    )
    assert back is not None and back["desired_program_dir"] == HOME_DIR
    assert "CODEX_HOME" not in back["env"]  # never stored env
    with pytest.raises(ApiError):
        rules.validate_env({"CODEX_HOME": HOME_DIR})
    cols = list(rows["loop-lead"])
    cols[7] = f"CODEX_HOME={HOME_DIR}"  # a claude row that names a codex home is refused
    claude = tsv.replace("\t".join(rows["loop-lead"]), "\t".join(cols))
    assert claude != tsv
    assert any(p.code == "env:program_dir" for p in inv.parse_tsv(claude)[1])
    # the restore helper takes the row with its home (a path, judged as the account's folder is)
    monkeypatch.setattr(restore, "absolute_path", lambda value: value.startswith(f"{HOME}/"))
    under_home = lambda _kind, value: None if value.startswith(f"{HOME}/") else "refused"  # noqa: E731
    monkeypatch.setattr(restore, "client", lambda: {"refuse_program_dir": under_home})
    restored = {row["name"]: row["env"] for row in restore.parse(tsv, "agent")}
    assert f"CODEX_HOME={HOME_DIR}" in restored["press-lead"]
