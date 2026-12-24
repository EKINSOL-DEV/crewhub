"""What somebody wrote in a request stands beside its history, where it can be erased, and leaves no
copy in the database file."""

import ast
import json
import re
from pathlib import Path

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins import bundled, intake_guard

PROJECT = "pr_1"
ROOT = bundled.program_plugins_dir()
SOURCE = Path(store.__file__).parents[1]
KNOWN = {  # who opens a database it could write in, and what that is
    "connection.py": 1,  # the live one: `Database`
    "backup.py": 1,  # the rest writes a copy
    "checked_copy.py": 1,
    "crewhub_host.py": 1,
    "service_backup.py": 3,
    "agents_cli.py": 1,  # read-only, its address is put together a line earlier
    "permission_observer.py": 1,  # these two keep a file of their own
    "write_boundary_record.py": 2,
    "role_counts.py": 1,
}


def _first_version(db: Database) -> None:
    """A database of before the words had a table of their own."""
    sql = (ROOT / "intake/migrations/001_history.sql").read_text()
    with db.exclusive("a test makes the older database") as conn:
        conn.executescript(sql)
        for lock in intake_guard._FIRST_PROTECTIONS:  # noqa: SLF001
            conn.execute(lock)
        conn.execute("INSERT INTO plugin_schema VALUES ('intake', 1, ?)", (intake_guard.FIRST_PIN,))


def test_an_older_database_without_requests_goes_on(project_db: Database) -> None:
    _first_version(project_db)
    assert intake_guard.startup(project_db, ROOT) == "off"
    assert intake_guard.intact(project_db)


@pytest.mark.parametrize("what", ["step", "file"])
def test_older_requests_stop_it_and_an_admin_reads_why(
    project_db: Database, caplog: pytest.LogCaptureFixture, what: str
) -> None:
    _first_version(project_db)
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO p_intake_history VALUES"
            " ('pr_1','e','r',1,'submit','kim','{\"title\":\"Totals\"}','t')"
            if what == "step"
            else "INSERT INTO p_intake_files VALUES"
            " ('pr_1','f','kim','Totals.csv','text/csv',1,'s','k','t',NULL,NULL,NULL)"
        )
    before = project_db.query_one("SELECT group_concat(sql) FROM sqlite_schema")[0]
    assert intake_guard.startup(project_db, ROOT) == "unavailable"
    [said] = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert f"{int(what == 'step')} saved steps and {int(what == 'file')} files" in said
    assert "restore a backup" in said and "Totals" not in said
    assert project_db.query_one("SELECT group_concat(sql) FROM sqlite_schema")[0] == before


def test_the_history_holds_none_of_the_words(project_db: Database) -> None:
    intake_guard.startup(project_db, ROOT)
    said = {
        "submit": {"title": "Wtitle", "body": "Wbody"},
        "reply": {"body": "Wreply"},
        "ask": {"audience": "internal", "body": "Wnote"},
        "assess": {"classes": ["ui"], "evidence": {"ui": "Wquote"}},
        "correct": {"classes": ["ui"], "reason": "Wcorrect"},
        "sensitive_review": {"refused": [], "reason": "Wrefused"},
        "decline": {"classes": [], "reason": "Wdecline"},
    }
    with write_tx(project_db) as tx:
        store.submit(tx, PROJECT, "r", "ada", said["submit"])
        for n, kind in enumerate([k for k in said if k != "submit"], 1):
            store.append(tx, PROJECT, "r", n, kind, "ada", said[kind])
        store.append(tx, PROJECT, "r", 7, "escalate", "ada", {"reason": "invalid_classes"})
        read = store.history(tx, PROJECT, "r")
        assert {e.kind: e.payload for e in read[:-1]} == said
        kept = [
            r["payload"] for r in tx.query("SELECT payload FROM p_intake_history ORDER BY revision")
        ]
    assert not re.search("W[a-z]+", json.dumps(kept))
    assert "invalid_classes" in kept[-1]  # the server's own word decides, so it stays


def test_a_connection_that_does_not_wipe_stores_no_words(project_db: Database) -> None:
    intake_guard.startup(project_db, ROOT)
    with project_db.exclusive("a test forgets it") as conn:
        conn.execute("PRAGMA secure_delete = OFF")
    with write_tx(project_db) as tx, pytest.raises(store.UnavailableError):
        store.submit(tx, PROJECT, "r", "ada", {"title": "T", "body": "B"})
    assert not project_db.query("SELECT 1 FROM p_intake_history")


def test_nothing_rebuilds_the_words_or_renumbers_a_table() -> None:
    """VACUUM renumbers the rows of a table without a key of its own, and `ticket_reads` keeps such
    a number of a comment ("read up to here"). A rebuild of the tables with words leaves copies in
    the file: whoever needs one measures again that nothing stays behind."""
    code = [
        *SOURCE.rglob("*.py"),
        *SOURCE.rglob("*.sql"),
        *ROOT.rglob("*.py"),
        *ROOT.rglob("*.sql"),
    ]
    code += (SOURCE.parents[3] / "clients").glob("*.py")
    vacuum = re.compile(r"""["'(;\n]\s*VACUUM\b(?!\\b)""")
    assert [p.name for p in code if vacuum.search(p.read_text())] == []
    later = [p for p in code if p.suffix == ".sql" and p.name not in intake_guard.FILES]
    words = re.compile(r"p_intake_(texts|file_names)")
    assert [p.name for p in later if words.search(p.read_text())] == []


def test_a_program_that_opens_a_database_to_write_is_known_here() -> None:
    """Through `Database` a connection wipes what it overwrites. Whatever else opens a file to write
    works on a copy or on a database of its own; a new one goes through `Database`, or is refused
    when it stores words (`intake_store`)."""
    found: dict[str, int] = {}
    for path in (*SOURCE.rglob("*.py"), *(SOURCE.parents[3] / "clients").glob("*.py")):
        text = path.read_text()
        if "sqlite3.connect" not in text:
            continue
        for call in ast.walk(ast.parse(text)):
            if isinstance(call, ast.Call) and ast.unparse(call.func) == "sqlite3.connect":
                target = ast.unparse(call.args[0])
                if "mode=ro" not in target and "_ro_uri" not in target:
                    found[path.name] = found.get(path.name, 0) + 1
    assert found == KNOWN
