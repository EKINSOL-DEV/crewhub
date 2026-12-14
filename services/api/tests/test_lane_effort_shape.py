"""CL-679: what a lane can hold as its effort (one word of 1 to 16 lower-case letters, the lanes' column) is exported, imported again and restored,
also `xhigh`, `max` and `ultra`; a word with any other character is refused by the export and the import, and the restore SKIPS that row loudly
while the others come back. In memory: no herdr, systemctl, claude or codex; the restore's file checks are faked (its cwd is the test's HOME)."""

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
    "crewhub_restore_cl679", ROOT / "clients" / "crewhub_restore.py"
)
assert _spec is not None and _spec.loader is not None
restore = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(restore)
SOURCES = {name: "" for name in export.FILES}
LANES = (
    ("big", "claude", "opus", "xhigh"),
    ("deep", "codex", "gpt-6-sol", "max"),
    ("deeper", "codex", "gpt-6-sol", "ultra"),
)


def world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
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


def restored(
    tsv: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, list[str]], list[tuple[int, str, str]]]:
    monkeypatch.setattr(
        restore, "absolute_path", lambda value: value.startswith(f"{HOME}/")
    )  # the file walk, faked: no real folder is opened
    skipped: list[tuple[int, str, str]] = []
    rows = restore.parse(tsv, "agent", skipped=skipped)
    return {row["name"]: row["args"] for row in rows}, skipped


def exported(db: Database) -> str:
    """The export, whole (`build` re-imports its bundle and compares: `export_mismatch` otherwise), and its `agents.tsv` as the file holds it."""
    now = now_iso()
    inventory = export.load(db, now)
    export.build(inventory, SOURCES, now, home=HOME)
    tsv, problems = export.render_tsv(inventory)
    assert problems == []
    return tsv


def imported(tsv: str) -> list[object]:
    report = inv.import_inventory(
        _scratch(), {**SOURCES, export.TSV: tsv}, home=HOME, timezone=inv.TIMEZONE, now=now_iso()
    )
    return [p for p in report.problems if p.file == export.TSV]


def test_xhigh_max_and_ultra_are_exported_imported_again_and_restored_in_their_fixed_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        restore.EFFORT == rules.LANE_EFFORT_RE.pattern
    )  # the restore (stdlib-only) mirrors the ONE shape
    tsv = exported(world())
    assert imported(tsv) == []
    args, skipped = restored(tsv, monkeypatch)
    assert skipped == []
    assert args["big"][args["big"].index("--effort") + 1] == "xhigh"
    for name, effort in (("deep", "max"), ("deeper", "ultra")):
        assert args[name][args[name].index("-c") + 1] == f"model_reasoning_effort={effort}"


def test_a_word_outside_a_to_z_is_refused_by_the_export_and_the_import_and_its_row_is_skipped_by_the_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(export._RowError):
        export.arguments("claude", "opus", "x-high", "default", None)
    tsv = exported(world())
    damaged = tsv.replace("--effort xhigh", "--effort X-high")  # a hand-edited agents.tsv
    assert damaged != tsv
    assert any("effort" in p.code for p in imported(damaged))  # type: ignore[attr-defined]
    args, skipped = restored(damaged, monkeypatch)
    assert [(name, reason) for _, name, reason in skipped] == [
        ("big", "the effort is not one word of lower-case letters (a-z, 1 to 16)")
    ]
    assert sorted(args) == ["deep", "deeper"]  # the other rows come back
    with pytest.raises(
        restore.Refused
    ):  # without the skip list, the row refuses as every refusal did
        restore.parse(damaged, "agent")
    # Outside review r1 P1: the bad effort is skipped only when it is the row's ONLY fault; with any other fault of that row the whole rehearsal refuses
    for other in (
        lambda c: c[:6] + [c[6] + " --unknown value"] + c[7:],  # an unknown flag after the effort
        lambda c: c[:6] + ["--effort X-high --effort high"] + c[7:],  # a repeated flag
        lambda c: c[:6] + ["--effort X-high"] + c[7:],  # no model
        lambda c: c[:7] + ["NOT_A_KEY=1"] + c[8:],  # a bad environment
        lambda c: ["-bad"] + c[1:],  # a bad session
        lambda c: c[:3] + ["not-a-pane"] + c[4:],  # a bad pane
    ):
        lines = [
            other(line.split("\t")) if "\tbig\t" in line else line.split("\t")
            for line in damaged.splitlines()
        ]
        with pytest.raises(restore.Refused):
            restored("\n".join("\t".join(cols) for cols in lines) + "\n", monkeypatch)
    # a plugin pane that names the skipped lane is judged as before (the lane passed every other check); an unknown name is refused, as before
    pane = "s\tnameplate\tmain\tw1:p9\tright\t\t--env INBOX_TARGET={}\n"
    agents, skips, plugins = restore.rehearse(damaged, pane.format("big"))
    assert [row["name"] for row in agents] == ["deep", "deeper"] and [s[1] for s in skips] == [
        "big"
    ]
    assert plugins[0]["args"] == ["--env", "INBOX_TARGET=big"]
    with pytest.raises(restore.Refused):
        restore.rehearse(damaged, pane.format("nobody"))


def _scratch() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    return db
