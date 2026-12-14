"""CL-782: a lane brought back from the inventory after a reboot starts with its question tool off (CL-772). The export writes the switch on
every claude and codex lane row of agents.tsv, the import reads it back (the round trip is stable) and the restore helper accepts it. opencode's
switch is a pane variable the restorer types, never the env column. In memory: no herdr, claude, codex or opencode; the restore's file checks
are faked (the cwd is the test's HOME)."""

import importlib.util
from pathlib import Path

import pytest

from conftest import TEST_HOME as HOME
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import export
from crewhub_loops.domain import inventory as inv
from crewhub_loops.timeutil import now_iso

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "crewhub_restore_cl782", ROOT / "clients" / "crewhub_restore.py"
)
assert _spec is not None and _spec.loader is not None
restore = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(restore)
SOURCES = {name: "" for name in export.FILES}
LANES = (
    ("lead", "claude", "opus", "high"),
    ("builder", "codex", "gpt-6-sol", "medium"),
    ("helper", "opencode", "anthropic/sonnet", None),
)
SWITCH = {
    "lead": ["--disallowedTools", "AskUserQuestion"],
    "builder": ["--disable", "default_mode_request_user_input"],
}


def _database() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    return db


def world() -> Database:
    db = _database()
    now = now_iso()
    with db.write() as conn:
        for number, (name, kind, model, effort) in enumerate(LANES):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (name,),
            )
            conn.execute(
                "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, cwd, desired_model, desired_effort, desired_account)"
                " VALUES (?, ?, 's', ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"l{number}",
                    name,
                    name,
                    kind,
                    f"w1:p{number}",
                    f"{HOME}/{name}",
                    model,
                    effort,
                    1 if kind == "claude" else None,
                ),
            )
    return db


def exported(db: Database) -> str:
    """The export, whole (`build` re-imports its bundle and compares), and its agents.tsv."""
    now = now_iso()
    inventory = export.load(db, now)
    export.build(inventory, SOURCES, now, home=HOME)
    tsv, problems = export.render_tsv(inventory)
    assert problems == []
    return tsv


def columns(tsv: str) -> dict[str, list[str]]:
    rows = [line.split("\t") for line in tsv.splitlines() if line and not line.startswith("#")]
    return {cols[1]: cols for cols in rows}


def test_the_export_writes_the_question_switch_on_every_claude_and_codex_lane_row() -> None:
    rows = columns(exported(world()))
    for name, switch in SWITCH.items():
        assert rows[name][6].split()[-2:] == switch, name
    assert "--dis" not in rows["helper"][6]  # opencode: no flag for it
    assert "OPENCODE_PERMISSION" not in rows["helper"][7]  # and never the env column


def test_an_exported_agents_tsv_imports_again_and_exports_the_same_arguments() -> None:
    tsv = exported(world())
    db = _database()
    report = inv.import_inventory(
        db, {**SOURCES, export.TSV: tsv}, home=HOME, timezone=inv.TIMEZONE, now=now_iso()
    )
    assert [p for p in report.problems if p.file == export.TSV] == []
    again, problems = export.render_tsv(export.load(db, now_iso()))
    assert problems == []
    assert (
        {name: cols[6] for name, cols in columns(again).items()}
        == {name: cols[6] for name, cols in columns(tsv).items()}
    )  # the arguments column, switch included (the env column names the agent rows of the first world)
    # the switch has ONE value: any other is refused, never carried along
    with pytest.raises(inv._RowError):
        inv.parse_arguments("claude", "--model opus --disallowedTools Bash")


def test_the_restore_helper_accepts_every_exported_row_and_names_a_row_without_its_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        restore.QUESTION_SWITCH == rules.QUESTION_SWITCH
    )  # the helper (stdlib-only) mirrors the ONE list
    monkeypatch.setattr(restore, "absolute_path", lambda value: value.startswith(f"{HOME}/"))
    tsv = exported(world())
    parsed = restore.parse(tsv, "agent")
    rows = {row["name"]: row["args"] for row in parsed}
    assert sorted(rows) == ["builder", "helper", "lead"]
    for name, switch in SWITCH.items():
        assert rows[name][-2:] == switch, name
    assert [row["name"] for row in parsed if restore.without_switch(row)] == []
    # an agents.tsv of before CL-782 (no switch): every row is still restored, the claude and codex rows are NAMED
    old = tsv.replace(" --disallowedTools AskUserQuestion", "").replace(
        " --disable default_mode_request_user_input", ""
    )
    assert old != tsv
    named = [row["name"] for row in restore.parse(old, "agent") if restore.without_switch(row)]
    assert sorted(named) == ["builder", "lead"]
