"""CL-853 B3a: WRITE_INVENTORY (`scripts/write_roads.py`): the governed writers (pairs of writer and table)
that some road reaches without a write scope, and the tables of other database files, equal their pinned
lists. Each case plants one miss in a small fixture (sources are strings; nothing runs) and the check must
name it; a road that cannot be read is a road start, never SCOPED. The real package is judged by the check
step of `check.sh` (`scripts/check_write_inventory.py`), as for B2b."""

import sys
from pathlib import Path

import pytest

import crewhub_loops

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import write_roads as wr  # noqa: E402
import write_scan as ws  # noqa: E402


@pytest.mark.parametrize("case", wr.CASES, ids=[c.label for c in wr.CASES])
def test_the_inventory_names_each_planted_miss_and_holds_on_a_clean_tree(case: wr.Case) -> None:
    assert wr.run_case(case) == []


@pytest.mark.parametrize("case", wr.READER_CASES, ids=[c[0] for c in wr.READER_CASES])
def test_a_pinned_list_is_read_by_the_rules_of_the_growth_check(
    case: tuple[str, bytes, str],
) -> None:
    assert wr.run_reader(case) == []


SCOPED_FILE = SCRIPTS / "write-scoped-writers.txt"
SRC = Path(crewhub_loops.__file__).parent


def test_the_scoped_list_parses_and_a_caller_form_names_a_module_level_function() -> None:
    lines = wr.read_lines(SCOPED_FILE)
    entries, problems = wr.parse_scoped(lines)
    assert problems == []
    assert len(entries) == len(lines) == 88
    assert "domain/plugin_receipts.py::_append | plugin_permission_receipts | - | -" in lines
    for e in entries.values():
        if (
            e.caller != wr.NONE
        ):  # a method can be overridden: only a module-level function takes the caller form
            assert e.writer.count("::") == 1 and "." not in e.writer.split("::")[1]


def test_the_named_text_and_the_runner_are_pinned_to_the_journals_own_places() -> None:
    assert ws.NAMED_TEXTS == {"domain/write_journal.py::_trigger_sql.<locals>.row"}
    s = ws.Scanner()
    s.add_module(
        "domain/write_journal.py", (SRC / "domain/write_journal.py").read_text(encoding="utf-8")
    )
    s.analyse()
    assert s.funcs["domain/write_journal.py::_trigger_sql.<locals>.row"].unplaced
    assert not [
        u for u in s.funcs.values() if u.problems and u.ident != "domain/write_journal.py::_run"
    ]


def test_a_trigger_that_writes_through_a_comment_still_reaches_its_governed_table() -> None:
    import sqlite3

    import check_write_sites as cws

    c = sqlite3.connect(":memory:")
    c.executescript(
        "CREATE TABLE tickets(id, status); CREATE TABLE zz(a);"
        "CREATE TRIGGER t AFTER UPDATE ON zz BEGIN UPDATE /* hidden */ tickets SET status = 'x'; END;"
    )
    assert cws.trigger_closure(c, frozenset({"tickets"})) == {"zz": {"tickets"}}
    assert cws.trigger_problems(c) == []


def test_a_dash_dash_inside_a_string_is_no_comment_and_an_unreadable_target_is_a_problem() -> None:
    import sqlite3

    import check_write_sites as cws

    assert ws.strip_comments("UPDATE tickets SET a = '--' -- note\nWHERE b = 1") == (
        "UPDATE tickets SET a = '--' \nWHERE b = 1"
    )
    c = sqlite3.connect(":memory:")
    c.executescript(
        "CREATE TABLE zz(a); CREATE TABLE tickets(id);"
        "CREATE TRIGGER t AFTER UPDATE ON zz BEGIN UPDATE zz SET a = (SELECT 1 FROM tickets) WHERE a = 'x update'; END;"
    )
    assert cws.trigger_problems(c)


def test_the_inventory_of_the_program_reports_the_trigger_problems_of_the_schema() -> None:
    import inspect  # noqa: PLC0415

    import check_write_inventory as cwi  # noqa: PLC0415

    assert "cws.trigger_problems(conn)" in inspect.getsource(cwi.inventory)


ACTION_RUN = """
from crewhub_loops.domain.helper import save as edit

def _apply(tx, action):
    if action["type"] == "edit":
        return _apply_edit(tx)
    return _apply_watch(tx)

def _apply_edit(tx):
    return edit(tx)

def _apply_watch(tx):
    return tx.emit()
"""
HELPER = """
def save(tx, *, extra=None):
    if extra is not None:
        extra(tx)
    _store(tx)

def _store(tx):
    tx.execute("UPDATE tickets SET a = 1")
"""
TX = """
class Tx:
    def emit(self):
        self.execute("INSERT INTO events VALUES (1)")
"""
ACTIONS = {"edit": frozenset({"tickets"}), "watch": frozenset()}


def _actions(
    *,
    types: str = "('edit', 'watch')",
    run: str = ACTION_RUN,
    helper: str = HELPER,
    tx: str = TX,
    triggers: str = "",
    declared: dict[str, frozenset[str]] = ACTIONS,
    direct: dict[str, frozenset[str]] = ACTIONS,
) -> list[str]:
    import sqlite3
    from contextlib import closing

    import check_write_inventory as cwi

    scanner, _ = wr.fixture_scan(
        {
            "domain/automations": f"ACTION_TYPES = {types}",
            "domain/automation_run": run,
            "domain/helper": helper,
            "domain/tx": tx,
        }
    )
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(triggers)
        return cwi.check_system_actions(conn, scanner, declared, direct)


def test_system_actions_require_an_exact_set_even_for_actions_without_governed_effects() -> None:
    assert _actions() == []
    assert _actions(declared={"edit": ACTIONS["edit"], "read": frozenset()}) == [
        "undeclared action watch",
        "stale action read",
    ]
    assert "undeclared action move" in _actions(types="('edit', 'watch', 'move')")
    assert _actions(direct={"edit": ACTIONS["edit"], "read": frozenset()}) == [
        "missing direct action watch",
        "stale direct action read",
    ]


@pytest.mark.parametrize(
    "types",
    [
        "load_types()",
        "('edit', other)",
        "('edit', 'watch', 'edit')",
        "('edit', 'watch')\nACTION_TYPES += more",
        "('edit', 'watch')\nfrom other import ACTION_TYPES",
    ],
)
def test_system_actions_refuse_an_unresolved_or_duplicate_type(types: str) -> None:
    assert "ACTION_TYPES" in _actions(types=types)[0]


def test_system_actions_need_each_tied_handler_including_the_final_return() -> None:
    missing = ACTION_RUN.replace("def _apply_watch", "def removed")
    assert _actions(run=missing) == ["watch: missing or misrouted handler"]
    swapped = ACTION_RUN.replace("return _apply_edit", "return _apply_watch")
    assert _actions(run=swapped) == ["edit: missing or misrouted handler"]


@pytest.mark.parametrize(
    "run",
    [
        ACTION_RUN + "\n_apply_watch = _apply_edit",
        ACTION_RUN + "\nfrom other import _apply_watch",
        ACTION_RUN.replace("tx, action):", "tx, action, _apply_watch=None):"),
        ACTION_RUN.replace("def _apply_watch", "@wrap\ndef _apply_watch"),
        ACTION_RUN.replace("def _apply_watch", "async def _apply_watch"),
    ],
    ids=["reassigned", "imported", "shadowed", "decorated", "async"],
)
def test_system_actions_refuse_ambiguous_handler_bindings(run: str) -> None:
    assert _actions(run=run) == ["watch: missing or misrouted handler"]


def test_only_an_omitted_and_unchanged_callback_is_ignored() -> None:
    run = ACTION_RUN.replace(
        "def _apply_watch(tx):", "def _apply_watch(tx, *, extra=None):\n    if extra: extra(tx)"
    )
    assert _actions(run=run) == []
    for changed in (
        run.replace("return _apply_watch(tx)", "return _apply_watch(tx, extra=edit)"),
        run.replace("return _apply_watch(tx)", "return _apply_watch(tx, **hooks)"),
        run.replace("    if extra:", "    extra = edit\n    if extra:"),
        run.replace("return _apply_watch(tx)", "return _apply_watch(tx, extra=edit)")
        + "\ndef extra(tx): pass",
    ):
        assert "watch: unresolved transaction call" in _actions(run=changed)[0]


def test_a_transaction_forwarded_under_other_names_still_reaches_the_trigger() -> None:
    run = ACTION_RUN.replace(
        "def _apply_watch(tx):\n    return tx.emit()",
        "def _apply_watch(writer):\n    return notify(connection=writer)\n"
        "def notify(*, connection):\n    alias = connection\n    return alias.emit()",
    )
    triggers = """
        CREATE TABLE events(a);
        CREATE TABLE ticket_labels(a);
        CREATE TRIGGER label AFTER INSERT ON events BEGIN INSERT INTO ticket_labels VALUES(1); END;
    """
    assert _actions(run=run) == []
    assert _actions(run=run, triggers=triggers) == ["watch: undeclared effect ticket_labels"]
    missing = run.replace("alias.emit()", "unresolved(alias)")
    assert "watch: unresolved transaction call" in _actions(run=missing)[0]


def test_system_actions_name_changed_effects_through_imports_and_a_recursive_helper() -> None:
    changed = HELPER.replace("UPDATE tickets", "UPDATE ticket_labels") + "    save(tx)\n"
    assert _actions(helper=changed) == [
        "edit: undeclared effect ticket_labels",
        "edit: stale effect tickets",
        "edit: undeclared direct effect ticket_labels",
        "edit: stale direct effect tickets",
    ]


@pytest.mark.parametrize("use", ["send = tx.emit\n    return send()", "return send(tx.emit)"])
def test_bound_transaction_methods_must_be_called_where_the_inventory_can_follow_them(
    use: str,
) -> None:
    run = ACTION_RUN.replace("return tx.emit()", use)
    assert _actions(run=run) == [
        "watch: unresolved transaction reference in domain/automation_run.py::_apply_watch"
    ]


@pytest.mark.parametrize("receiver", ["self", "writer"])
def test_the_receiver_of_a_transaction_method_is_the_transaction(receiver: str) -> None:
    tx = TX.replace(
        "self.execute", "connection = self\n        unknown(connection)\n        self.execute"
    )
    assert _actions(tx=tx.replace("self", receiver)) == [
        "watch: unresolved transaction call domain/tx.py::Tx.emit -> unknown"
    ]


def test_a_local_binding_cannot_hide_a_write_behind_a_module_helper() -> None:
    run = ACTION_RUN.replace("return tx.emit()", "read = edit\n    return read(tx)")
    run += "\ndef read(tx): pass"
    assert _actions(run=run) == [
        "watch: unresolved transaction call domain/automation_run.py::_apply_watch -> read"
    ]
    # A single local import is tied to its source, so its writes are known.
    imported = run.replace("read = edit", "from crewhub_loops.domain.helper import save as read")
    assert _actions(run=imported) == [
        "watch: undeclared effect tickets",
        "watch: undeclared direct effect tickets",
    ]


def test_a_trigger_cannot_hide_a_new_or_removed_direct_label_write() -> None:
    # The helper only updates tickets.
    triggers = """
        CREATE TABLE tickets(a);
        CREATE TABLE ticket_labels(a);
        CREATE TRIGGER label AFTER UPDATE ON tickets BEGIN INSERT INTO ticket_labels VALUES(1); END;
    """
    both = {**ACTIONS, "edit": frozenset({"tickets", "ticket_labels"})}
    label = HELPER + '    tx.execute("INSERT INTO ticket_labels VALUES(1)")\n'
    assert _actions(triggers=triggers, declared=both) == []
    assert _actions(triggers=triggers, declared=both, helper=label) == [
        "edit: undeclared direct effect ticket_labels"
    ]
    assert _actions(triggers=triggers, declared=both, direct=both, helper=label) == []
    assert _actions(triggers=triggers, declared=both, direct=both) == [
        "edit: stale direct effect ticket_labels"
    ]
    only_new = triggers.replace("AFTER UPDATE", "AFTER INSERT")  # an update never sets it off
    assert _actions(triggers=only_new, declared=both) == ["edit: stale effect ticket_labels"]


def test_system_actions_include_a_trigger_chain_and_cycle_from_an_ungoverned_tx_write() -> None:
    triggers = """
        CREATE TABLE events(a);
        CREATE TABLE middle(a);
        CREATE TABLE ticket_labels(a);
        CREATE TRIGGER first AFTER INSERT ON events BEGIN INSERT INTO middle VALUES(1); END;
        CREATE TRIGGER relay AFTER INSERT ON middle BEGIN INSERT INTO ticket_labels VALUES(1); END;
        CREATE TRIGGER back AFTER INSERT ON ticket_labels BEGIN INSERT INTO events VALUES(1); END;
    """
    assert _actions(triggers=triggers) == ["watch: undeclared effect ticket_labels"]
    expected = {**ACTIONS, "watch": frozenset({"ticket_labels"})}
    assert _actions(triggers=triggers, declared=expected) == []


def test_system_actions_refuse_unreadable_trigger_bodies() -> None:
    triggers = """
        CREATE TABLE events(a);
        CREATE TRIGGER bad AFTER INSERT ON events BEGIN UPDATE events SET a = 'x update'; END;
    """
    assert _actions(triggers=triggers) == ["trigger bad: a write whose target table cannot be read"]


@pytest.mark.parametrize(
    ("call", "reason"),
    [
        ("tx.execute(sql())", "unresolved writer"),
        ("tx.missing()", "unresolved transaction call"),
        ("missing(tx)", "unresolved transaction call"),
        ("missing(*(tx,))", "unresolved transaction reference"),
        ("edit(tx, extra=hook)", "unresolved transaction call"),
    ],
)
def test_system_actions_never_count_unknown_effects_as_empty(call: str, reason: str) -> None:
    problems = _actions(run=ACTION_RUN.replace("tx.emit()", call))
    assert any(p.startswith(f"watch: {reason}") for p in problems)
