"""CL-856: the one last look of `write_tx` (`before_save`). Who gives it, and who is not taken back
by it, are FIXED lists: a new name is a decision. A write that gives it is taken back when the record
of changes fails, and taking access away may never be."""

import ast
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import crewhub_loops
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import write_journal
from crewhub_loops.domain.tx import Tx, write_tx

SOURCE = Path(crewhub_loops.__file__).parent
PLUGINS = SOURCE.parents[3] / "plugins"
GIVEN_BY = {"api/intake.py::Endpoint.service"}
# Who says that a change closed something, so that it stands all the same. Only when the server saw,
# in that very write, that somebody reads less than before; in doubt it did not
CLOSED_BY = {
    "domain/intake_service.py::Intake",  # the default: no
    "domain/intake_service.py::Intake.set_visibility",  # from the full ticket to the outcome only
}
_UNREAD = re.compile(r"write_tx\([^)]*\*\*")


def _own_database() -> Database:
    """An empty one, without the tables of crewhub: the record of changes cannot watch it, and what
    is written there is no write of the product."""
    db = Database(":memory:")
    write_journal.sandbox(db)
    return db


def _found(path: Path, name: str) -> tuple[set[str], set[str]]:
    """Every function that names `before_save` in a call, or gives `write_tx` arguments nobody can
    read here; and every place that sets `closed`, in the files of Intake."""
    text = path.read_text()
    given: set[str] = set()
    closed: set[str] = set()

    def walk(node: ast.AST, where: tuple[str, ...]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            where = (*where, node.name)
        place = f"{name}::{'.'.join(where)}"
        if isinstance(node, ast.Call):
            called = getattr(node.func, "attr", getattr(node.func, "id", ""))
            names = {k.arg for k in node.keywords}
            if "before_save" in names or (called == "write_tx" and None in names):
                given.add(place)
        if isinstance(node, ast.Assign | ast.AnnAssign) and "intake" in name:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if "closed" in {getattr(t, "attr", getattr(t, "id", "")) for t in targets}:
                closed.add(place)
        for child in ast.iter_child_nodes(node):
            walk(child, where)

    if "before_save" in text or _UNREAD.search(text) or ("intake" in name and "closed" in text):
        walk(ast.parse(text), ())
    return given, closed


def test_only_these_give_the_last_look_and_only_these_stand_without_it() -> None:
    assert PLUGINS.is_dir()
    files = [(p, p.relative_to(root).as_posix()) for root in (SOURCE, PLUGINS) for p in root.rglob("*.py")]  # fmt: skip
    found = [_found(*file) for file in files]
    assert set().union(*(given for given, _ in found)) == GIVEN_BY
    assert set().union(*(closed for _, closed in found)) == CLOSED_BY


def test_the_last_look_comes_after_the_tally_and_takes_everything_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _own_database()
    order: list[str] = []
    real = write_journal.observe
    monkeypatch.setattr(write_journal, "observe", lambda tx: (order.append("tally"), real(tx)))

    def write(**look: object) -> None:
        with write_tx(db, after_commit=lambda: order.append("saved"), **look) as tx:  # type: ignore[arg-type]
            tx.execute("CREATE TABLE seen (x)")
            order.append("body")

    def no(tx: Tx) -> None:
        assert not tx.ended and tx.query("SELECT * FROM seen") == []
        order.append("look")
        raise RuntimeError("no")

    with pytest.raises(RuntimeError, match="no"):
        write(before_save=no)
    assert order == ["body", "tally", "look"]
    order.clear()
    write()  # nobody asked: saved, and the table was not there any more
    assert order == ["body", "tally", "saved"]


def _rows(db: Database) -> list[int]:
    return [row["x"] for row in db.query("SELECT x FROM seen ORDER BY x")]


def _insert(tx: Tx) -> None:
    tx.execute("INSERT INTO seen VALUES (2)")


def _changes_nothing_in_the_end(tx: Tx) -> None:
    tx.execute("INSERT INTO seen VALUES (2)")
    tx.execute("DELETE FROM seen WHERE x=2")


@pytest.mark.parametrize("look", [_insert, _changes_nothing_in_the_end])
def test_a_last_look_that_writes_takes_the_whole_change_back(
    caplog: pytest.LogCaptureFixture, look: Callable[[Tx], None]
) -> None:
    db = _own_database()
    with write_tx(db) as tx:
        tx.execute("CREATE TABLE seen (x)")
    saved: list[str] = []
    with (
        caplog.at_level(logging.ERROR, "crewhub_loops.domain.tx"),
        pytest.raises(RuntimeError, match="may not write"),
        write_tx(db, after_commit=lambda: saved.append("saved"), before_save=look) as tx,
    ):
        tx.execute("INSERT INTO seen VALUES (1)")
    assert _rows(db) == [] and saved == []
    [line] = [r.getMessage() for r in caplog.records if r.name == "crewhub_loops.domain.tx"]
    assert line == f"the last look {look.__name__} wrote; the whole change is taken back"
    with write_tx(db, before_save=lambda tx: None) as tx:  # and the next one is saved
        tx.execute("INSERT INTO seen VALUES (1)")
    assert _rows(db) == [1]


def test_a_write_without_a_last_look_takes_the_same_steps_as_ever() -> None:
    db = _own_database()
    with write_tx(db) as tx:
        tx.execute("CREATE TABLE seen (x)")

    def steps(**look: Any) -> list[str]:
        said: list[str] = []
        with write_tx(db, **look) as tx:
            tx.conn.set_trace_callback(said.append)
            tx.execute("INSERT INTO seen VALUES (1)")
            conn = tx.conn
        conn.set_trace_callback(None)
        return said

    assert steps() == ["INSERT INTO seen VALUES (1)", "COMMIT"]
    assert steps(before_save=lambda tx: None) == steps()  # and a look that only looks adds none
