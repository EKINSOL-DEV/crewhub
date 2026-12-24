"""The import of the inventory is one write transaction, and a lane names the row of its agent.
In memory."""

from collections.abc import Iterator

import pytest

from crewhub_loops.auth.write_catalogue import Governed
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import export, write_journal
from crewhub_loops.domain import inventory as inv
from crewhub_loops.domain.tx import Tx, write_tx
from test_lane_effort_shape import HOME, SOURCES, exported, world

TABLES = ("agents", "agent_lanes", "inventory_files", "meta", "audit_entries")
WRITTEN = {("agents", "update", "covered"): 1}


@pytest.fixture(autouse=True)
def observed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """`agents` is still pending in the product: here its rows are recorded already."""
    monkeypatch.setitem(write_journal.GOVERNED, "agents", Governed("principal_id", None, None))
    write_journal.reset_process_state()
    yield
    write_journal.reset_process_state()


def without_lanes() -> Database:
    db = world()
    with db.write() as conn:
        conn.execute("DELETE FROM agent_lanes")
    return db


def rows(db: Database) -> dict[str, list[tuple[object, ...]]]:
    return {t: sorted(map(tuple, db.query(f"SELECT * FROM {t}")), key=str) for t in TABLES}  # noqa: S608


def imports(db: Database, tsv: str, *, dry_run: bool = False) -> inv.Report:
    return inv.import_inventory(db, {**SOURCES, export.TSV: tsv}, home=HOME, dry_run=dry_run)


def agent_rows() -> dict[tuple[str, str, str], int]:
    return {k: n for k, n in write_journal.counts().items() if k[0] == "agents"}


def test_an_error_halfway_keeps_nothing_and_the_same_import_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, tsv = without_lanes(), exported(world())
    before = rows(db)
    halfway: list[object] = []

    def fail(tx: Tx) -> None:
        halfway.extend(tx.query("SELECT id FROM agent_lanes"))
        raise RuntimeError("halfway")

    with monkeypatch.context() as broken:
        broken.setattr(write_journal, "observe", fail)
        with pytest.raises(RuntimeError, match="halfway"):
            imports(db, tsv)
    assert len(halfway) == 3 and rows(db) == before
    dry = imports(db, tsv, dry_run=True)
    assert dry.lanes.added == 3 and rows(db) == before
    assert imports(db, tsv).lanes.added == 3
    assert rows(db)["agent_lanes"] != before["agent_lanes"]


def test_a_row_that_the_database_refuses_stops_only_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    db, tsv = without_lanes(), exported(world())
    monkeypatch.setattr(inv, "new_id", lambda _: "the-same")  # the second and third lane clash
    report = imports(db, tsv)
    assert [p.code for p in report.problems] == ["refused_by_database"] * 2
    assert [r["id"] for r in db.query("SELECT id FROM agent_lanes")] == ["the-same"]


def test_an_import_that_moves_links_writes_no_agent() -> None:
    db, tsv = world(), exported(world())
    with db.write() as conn:  # a lane with an action is closed when it goes, never deleted
        conn.execute(
            "INSERT INTO agent_actions (id, kind, lane_id, params, params_hash, expected_revision,"
            " state, requested_by, created_at) VALUES ('a', 'close', 'l1', '{}', ?, 1, 'done',"
            " 'deep', 't')",
            ("0" * 64,),
        )
    before = rows(db)["agents"]
    write_journal.reset_process_state()
    kept = "".join(x for x in tsv.splitlines(True) if "\tdeep\t" not in x)
    # one lane goes, one loses its agent, one changes its pane
    report = imports(db, kept.replace("s\tdeeper\t", "#s\tdeeper\t").replace("w1:p0", "w1:p9"))
    linked = {r["name"]: r["agent_id"] for r in db.query("SELECT name, agent_id FROM agent_lanes")}
    assert report.problems == [] and linked == {"big": "big", "deep": None, "deeper": None}
    assert rows(db)["agents"] == before and agent_rows() == {}


@pytest.mark.parametrize("new", [True, False])
def test_the_agent_that_follows_its_lane_is_named(new: bool) -> None:
    db = without_lanes() if new else world()
    row = None if new else db.query_one("SELECT * FROM agent_lanes WHERE id = 'l0'")
    lane = {"agent_id": "big", "session": "other", "name": "big", "kind": "claude"}
    write_journal.reset_process_state()
    with write_tx(db) as tx:
        inv._write(tx, "agent_lanes", {"id": "l0"}, lane, row, inv.Counts(), agent="big")
    moved = db.query("SELECT principal_id FROM agents WHERE herdr_session = 'other'")
    assert [r["principal_id"] for r in moved] == ["big"] and agent_rows() == WRITTEN
