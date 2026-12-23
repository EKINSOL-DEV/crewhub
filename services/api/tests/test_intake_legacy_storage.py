"""Existing plugin identities and retained tables survive an upgrade in memory."""

from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import intake_store
from crewhub_loops.domain.tx import verified_storage, write_tx
from crewhub_loops.plugins import bundled, intake_guard

ROOT = bundled.program_plugins_dir()


def kept(db: Database) -> list[tuple[object, ...]]:
    return [
        tuple(row)
        for sql in (
            "SELECT * FROM plugin_schema ORDER BY plugin_id",
            "SELECT * FROM project_plugins ORDER BY project_id, plugin_id",
            "SELECT * FROM project_feature_state ORDER BY project_id, feature_id",
            "SELECT type,name,sql FROM sqlite_schema WHERE lower(name) GLOB 'p_intake_*' ORDER BY name",
        )
        for row in db.query(sql)
    ]


@pytest.mark.parametrize(
    "old",
    ["switch", "disabled", "mirror", "installed", "record", "prefix", "table", "mixed", "foreign"],
)
def test_conflicting_storage_is_left_untouched_and_intake_stays_off(
    project_db: Database, old: str, caplog: pytest.LogCaptureFixture
) -> None:
    db = project_db
    if old in {"installed", "mixed"}:
        assert intake_guard.startup(db, ROOT) == "off"
    with db.write() as conn:
        if old in {"switch", "installed"}:
            conn.execute("INSERT INTO project_plugins VALUES ('pr_1','intake',1,7,'t','ada')")
        if old == "disabled":
            conn.execute("INSERT INTO project_plugins VALUES ('pr_1','intake',0,7,'t','ada')")
        if old == "mirror":
            conn.execute("INSERT INTO project_feature_state VALUES ('pr_1','intake',1,7,'t','ada')")
        if old in {"prefix", "record"}:
            plugin = "intake" if old == "record" else "intake-other"
            conn.execute("INSERT INTO plugin_schema VALUES (?,1,'previous')", (plugin,))
        if old in {"table", "mixed"}:
            conn.execute("CREATE TABLE P_INTAKE_NOTES (note TEXT)")
            conn.execute("INSERT INTO P_INTAKE_NOTES VALUES ('previous')")
        if old == "foreign":
            conn.execute("CREATE TABLE p_intake_requests (note TEXT)")
            conn.execute("INSERT INTO p_intake_requests VALUES ('previous')")
    previous = kept(db)
    assert intake_guard.startup(db, ROOT) == "unavailable"
    assert "Intake" in caplog.text and "back up" in caplog.text.lower()
    assert not verified_storage(db)
    with write_tx(db) as tx, pytest.raises(intake_store.UnavailableError):
        intake_store.submit(tx, "pr_1", "r", "ada", {})
    assert kept(db) == previous
    if old in {"table", "mixed"}:
        assert [r["note"] for r in db.query("SELECT note FROM P_INTAKE_NOTES")] == ["previous"]
    if old == "foreign":
        assert [r["note"] for r in db.query("SELECT note FROM p_intake_requests")] == ["previous"]


@pytest.mark.parametrize("filename", ["plugin.json", "plugin.py"])
def test_previous_package_files_in_the_program_folder_cannot_be_adopted(
    project_db: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    filename: str,
) -> None:
    folder = ROOT / "intake"
    iterdir = Path.iterdir
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda p: iter((*iterdir(p), p / filename)) if p == folder else iterdir(p),
    )
    before = kept(project_db)
    assert intake_guard.startup(project_db, ROOT) == "unavailable"
    assert not verified_storage(project_db)
    assert kept(project_db) == before
    assert "back up" in caplog.text.lower()


def test_nearby_name_does_not_prevent_verified_restarts(project_db: Database) -> None:
    with project_db.write() as conn:
        conn.execute("INSERT INTO plugin_schema VALUES ('intakes',1,'previous')")
        conn.execute("CREATE TABLE p_intakes_notes (note TEXT)")
        conn.execute("INSERT INTO p_intakes_notes VALUES ('previous')")
    assert intake_guard.startup(project_db, ROOT) == "off"
    assert intake_guard.startup(project_db, ROOT) == "off"
    assert intake_guard.intact(project_db)
    assert [r["note"] for r in project_db.query("SELECT note FROM p_intakes_notes")] == ["previous"]
