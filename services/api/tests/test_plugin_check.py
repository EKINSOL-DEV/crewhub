"""CL-915: the check before an update says what the start would do, and changes nothing."""

import sqlite3
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.plugins import check
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.loader import judge
from test_plugin_left_out import MISFITS, add, db, keep, load  # noqa: F401  (`db` is a fixture)


def asks(directory: Path, database: Database, *accepted: str) -> tuple[int, str]:
    conn = sqlite3.connect(":memory:")
    for table in ("plugin_schema", "bundled_removals"):
        conn.execute(database.query("SELECT sql FROM sqlite_master WHERE name = ?", (table,))[0][0])
    for row in database.query("SELECT plugin_id, version, checksum FROM plugin_schema"):
        conn.execute(
            "INSERT INTO plugin_schema (plugin_id, version, checksum) VALUES (?, ?, ?)", tuple(row)
        )
    code, lines = check.report(directory, *check.read_kept(conn), accepted)
    return code, "\n".join(lines)


@pytest.mark.parametrize(("plugin_id", "manifest", "reason"), MISFITS)
def test_the_check_names_what_the_start_would_leave_out(
    tmp_path: Path,
    db: Database,  # noqa: F811
    plugin_id: str,
    manifest: dict[str, object],
    reason: str,
) -> None:
    keep(db, "notes")
    add(tmp_path, plugin_id, **manifest)
    code, said = asks(tmp_path, db)
    assert code == 5 and f"[{reason}]" in said and f"--leave-out {plugin_id}" in said
    assert [(p.id, p.reason) for p in load(tmp_path, db).left_out] == [(plugin_id, reason)]
    # an update cannot go on without it: no offer, and every reason says what to do
    lines = check.report(tmp_path, set(), ["notes"], (), offer=False)[1]
    assert "--leave-out" not in str(lines) and (
        "rename the" in str(lines) or "install a" in str(lines)
    )
    # named on purpose: go on
    assert asks(tmp_path, db, plugin_id)[0] == 0


def test_the_check_says_when_the_new_version_would_not_start(tmp_path: Path, db: Database) -> None:  # noqa: F811
    keep(db, "git-tools")
    add(tmp_path, "git")  # one of ours: naming it does not help
    code, said = asks(tmp_path, db, "git")
    assert code == 4 and "would not start" in said
    # what is in the way, and no advice that nobody can follow
    assert "the kept tables p_git_tools_... are in the way. Report it to us" in said
    assert "rename" not in said


def test_the_check_sees_what_stops_a_start_without_running_a_plugin(
    tmp_path: Path,
    db: Database,  # noqa: F811
) -> None:
    sdk2 = {"sdk": 2, "requires": {"hooks": ">=2.0.0"}}
    add(
        tmp_path,
        "one",
        **{**sdk2, "requires": {"hooks": ">=2.0.0", "features": {"two": ">=1.0.0"}}},
    )
    add(
        tmp_path,
        "two",
        **{**sdk2, "requires": {"hooks": ">=2.0.0", "features": {"one": ">=1.0.0"}}},
    )
    code, said = asks(tmp_path, db)
    assert code == 4 and "in a cycle" in said
    with pytest.raises(PluginError):
        load(tmp_path, db)
    (tmp_path / "one" / "plugin.py").unlink()
    assert "no plugin.py" in asks(tmp_path, db)[1]


def test_a_database_from_before_the_tables_keeps_nothing(tmp_path: Path) -> None:
    add(tmp_path, "mine")
    removed, kept = check.read_kept(sqlite3.connect(":memory:"))
    assert (removed, kept) == (set(), [])
    assert [m.id for _, m in judge(tmp_path, removed, kept)[0]] == ["mine"]


def test_not_being_able_to_look_is_never_a_yes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check.main(["--plugins", str(tmp_path), "--db", str(tmp_path / "gone.db")]) == 2
    assert "cannot check" in capsys.readouterr().err


def test_without_a_database_the_plugins_themselves_are_still_judged(tmp_path: Path) -> None:
    asked = ["--plugins", str(tmp_path), "--no-database"]
    add(tmp_path, "mine")
    assert check.main(asked) == 0
    add(tmp_path, "-notes", requires={"hooks": ">=9.0.0"}, sdk=2)
    assert check.main(asked) == 5


def test_no_plugins_folder_is_no_plugins_as_at_the_start(tmp_path: Path) -> None:
    assert check.main(["--plugins", str(tmp_path / "none"), "--no-database"]) == 0
