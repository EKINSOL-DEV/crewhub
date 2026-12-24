"""CL-853 B2b: the scanner of governed write sites and the check that compares it with the test run's seen
file (`scripts/write_scan.py`, `scripts/check_write_sites.py`). Sources are strings; nothing runs."""

import sys
from pathlib import Path
from typing import Any

import crewhub_loops

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_write_sites as cws  # noqa: E402
import write_scan as ws  # noqa: E402

GOV = frozenset({"tickets", "ticket_labels"})


def scan(**modules: str) -> ws.Scanner:
    scanner = ws.Scanner()
    for name, text in modules.items():
        scanner.add_module(f"{name}.py", text)
    scanner.analyse()
    return scanner


def doc(issuers: list[str], **over: Any) -> dict[str, Any]:
    base = {
        "version": 1,
        "complete": True,
        "workers_started": 4,
        "workers_reported": 4,
        "collected": 5000,
        "args": ["tests"],
        "python_files": ["test_*.py", "*_test.py"],
        "python_functions": ["test"],
        "python_classes": ["Test"],
        "test_functions": ["tests/test_x.py::test_it"],
        "issuers": issuers,
    }
    return {**base, **over}


SITE = "def move(tx, t):\n    tx.execute('UPDATE tickets SET status = ? WHERE id = ?', (1, t))\n"


def judge(scanner: ws.Scanner, seen: Any, tmp: Path, **kw: Any) -> list[str]:
    problems, _summary = cws.judge(
        scanner,
        seen,
        GOV,
        kw.pop("closure", {}),
        kw.pop("baseline", {}),
        kw.pop("generic", []),
        tmp,
        **kw,
    )
    return problems


def test_the_scanner_reads_a_statement_through_constants_f_strings_names_and_concatenation() -> (
    None
):
    s = scan(
        a=(
            "SQL = 'DELETE FROM ticket_labels WHERE ticket_id = ?'\n"
            "def one(tx):\n    tx.execute(SQL, (1,))\n"
            "def two(tx, x):\n    q = 'UPDATE ' + 'tickets' + ' SET a = ?'\n    tx.execute(q + ' WHERE id = 1', (x,))\n"
            "def three(tx):\n    tx.execute(f'INSERT OR REPLACE INTO \"tickets\" (id) VALUES (?)', (1,))\n"
            "def four(tx):\n    return tx.query_one('UPDATE tickets SET a = 1 RETURNING id')\n"
        )
    )
    assert {i: sorted(f.writes) for i, f in s.funcs.items() if f.writes} == {
        "a.py::one": ["ticket_labels"],
        "a.py::two": ["tickets"],
        "a.py::three": ["tickets"],
        "a.py::four": ["tickets"],
    }
    assert not any(f.unresolved or f.forwards for f in s.funcs.values())


def test_the_scanner_resolves_a_dict_subscript_a_tuple_unpack_and_a_parameter_every_caller_gives_a_literal() -> (
    None
):
    s = scan(
        a=(
            "FLAGS = {'x': 'UPDATE agents SET x = ?', 'y': 'UPDATE agents SET y = ?'}\n"
            "def flag(tx, which):\n    tx.execute(FLAGS[which], (1,))\n"
            "def swap(tx, kind):\n"
            "    table, col = ('projects', 'id') if kind == 'p' else ('agents', 'pid')\n"
            "    tx.execute(f'UPDATE {table} SET image = ? WHERE {col} = ?', (1, 2))\n"
            "def _write(conn, table, row):\n    conn.execute(f'INSERT INTO {table} (a) VALUES (?)', (row,))\n"
            "def caller(conn):\n    _write(conn, 'claude_accounts', 1)\n    _write(conn, 'agent_lanes', 2)\n"
        )
    )
    assert sorted(s.funcs["a.py::flag"].writes) == ["agents"]
    assert sorted(s.funcs["a.py::swap"].writes) == ["agents", "projects"]
    assert sorted(s.funcs["a.py::_write"].writes) == ["agent_lanes", "claude_accounts"]
    assert not any(f.unresolved for f in s.funcs.values())


def test_what_the_scanner_cannot_read_it_says() -> None:
    s = scan(
        a=(
            "def from_file(conn, path):\n    for statement in open(path):\n        conn.execute(statement)\n"
            "def _w(conn, table):\n    conn.execute(f'UPDATE {table} SET a = 1')\n"
            "def bad_caller(conn, name):\n    _w(conn, name)\n"
            "def forward(conn, sql):\n    conn.execute(sql)\n"
            "def lam(conn):\n    fetch = lambda sql, p: conn.execute(sql, p)\n    return fetch\n"
            "def not_sql(service, db):\n    service.execute(db, 1)\n"
        )
    )
    f = s.funcs
    assert f["a.py::from_file"].unresolved == 1
    assert (
        f["a.py::_w"].unresolved == 1
    )  # the caller's argument is no literal: the table stays unread
    assert (
        f["a.py::forward"].unresolved == 1
    )  # nobody in the package calls it: a pinned guard or nothing
    assert (
        f["a.py::lam.<locals>.<lambda>"].unresolved == 1
    )  # it is returned: it goes where no scan follows
    assert (
        f["a.py::not_sql"].unresolved == 1
    )  # an unknown receiver and no text it can read: not skipped


def test_the_scanner_fails_closed_on_every_form_of_execution() -> None:
    """Keyword text, `query_one`, `_sql`, any receiver, a table that is a placeholder, a text that is only
    partly known, an alias that hides a caller: each is read or UNRESOLVED, never silently skipped."""
    src = (
        "from .b import w as ww\n"
        "def kw(tx):\n    tx.execute(sql='UPDATE tickets SET a = 1')\n"
        "def kw_dyn(tx, x):\n    tx.execute(sql=x.build())\n"
        "def other(svc):\n    svc.query_one(make())\n"
        "def private(tx):\n    tx._sql(make())\n"
        "def trailing(tx, kind):\n    tx.execute(f'UPDATE ticket_{kind} SET a = 1')\n"
        "def partial(tx):\n    tx.execute(Q.UPDATE + ' WHERE id = 1')\n"
        "def commented(tx):\n    tx.execute('/* x */ -- y\\nUPDATE tickets SET a = 1')\n"
        "def grown(tx, c):\n    sql = 'UPDATE tickets SET a = 1'\n    if c:\n        sql += ' WHERE id = 1'\n    tx.execute(sql)\n"
        "def lead(tx, kind):\n    tx.execute(f'{kind} tickets SET a = 1')\n"
        "def via_alias(tx):\n    ww(tx, 'UPDATE tickets SET a = 1')\n"
        "def ddl(tx, n):\n    tx.execute(f'DROP TABLE {n}')\n    tx.execute(f'DROP TABLE temp.{n}')\n"
    )
    s = scan(a=src, b="def w(tx, sql):\n    tx.execute(sql)\n")
    f = s.funcs
    assert f["a.py::kw"].writes == {"tickets"} and not f["a.py::kw"].unresolved
    for name in ("kw_dyn", "other", "private", "trailing", "partial", "lead"):
        assert f[f"a.py::{name}"].unresolved == 1, name
    assert f["a.py::commented"].writes == {"tickets"} and not f["a.py::commented"].unresolved
    assert f["a.py::grown"].writes == {"tickets"} and not f["a.py::grown"].unresolved
    assert f["a.py::ddl"].unresolved == 1  # DDL with a placeholder is fine on temp only
    assert (
        f["b.py::w"].writes == {"tickets"} and not f["b.py::w"].unresolved
    )  # the alias is followed
    assert f["a.py::kw"].executions == 1 and f["a.py::ddl"].executions == 2
    hidden = scan(
        b="def w(tx, sql):\n    tx.execute(sql)\n",
        a="from .b import w as ww\ndef one(tx):\n    ww(tx, 'UPDATE tickets SET a = 1')\n",
        c="from .gone import w\ndef two(tx, x):\n    w(tx, x.build())\n",
    )  # a call of the same name that no import ties to a function: the texts are not every caller's
    assert hidden.funcs["b.py::w"].unresolved == 1


def test_a_lambda_that_forwards_its_text_is_read_through_the_calls_and_fails_closed() -> None:
    ok = scan(
        a=(
            "def count(fetch):\n    return fetch('SELECT 1', ())\n"
            "def run(conn):\n    fetch = lambda sql, p: conn.execute(sql, p).fetchall()\n    count(fetch)\n"
        )
    )
    lam = ok.funcs["a.py::run.<locals>.<lambda>"]
    assert lam.received == {"SELECT 1"} and not lam.unresolved
    bad = scan(
        a=(
            "def count(fetch, x):\n    return fetch(x, ())\n"
            "def run(conn):\n    fetch = lambda sql, p: conn.execute(sql, p).fetchall()\n    count(fetch, make())\n"
        )
    )
    assert (
        bad.funcs["a.py::run.<locals>.<lambda>"].unresolved == 1
    )  # a call gets a non-literal: no fallback
    gone = scan(a="def run(conn, keep):\n    keep(lambda sql: conn.execute(sql))\n")
    assert (
        gone.funcs["a.py::run.<locals>.<lambda>"].unresolved == 1
    )  # it goes where no scan follows


def test_a_nested_writer_and_a_module_level_statement_are_their_own_units() -> None:
    s = scan(
        a=(
            "def outer(tx):\n    def inner():\n        tx.execute('DELETE FROM tickets')\n    inner()\n"
            "run = lambda tx: tx.execute('DELETE FROM ticket_labels')\n"
            "def doc(tx):\n    '''UPDATE tickets SET a = 1 only in a docstring'''\n"
            "def top(tx):\n    tx.execute('SELECT 1')\n"
        )
    )
    f = s.funcs
    assert f["a.py::outer.<locals>.inner"].writes == {"tickets"} and not f["a.py::outer"].writes
    assert f["a.py::<lambda>"].writes == {"ticket_labels"}
    assert not f["a.py::doc"].writes


def test_the_five_lambda_forwarders_of_the_program_receive_these_literal_texts_and_no_write() -> (
    None
):
    """`frozen_guard`, `AgentKeys.touch`, `open_request`, `open_for_host`, `_guard` hand a connection's
    `execute` to helpers as a lambda. The texts each receives are pinned here; none writes."""
    src = Path(crewhub_loops.__file__).parent
    s = ws.Scanner()
    for module in ("auth/agents.py", "domain/lead_starts.py"):
        s.add_module(module, (src / module).read_text(encoding="utf-8"))
    s.analyse()
    cols = (
        "SELECT l.session, l.kind, l.desired_model, l.desired_effort, l.cwd, l.desired_account,"
        " l.placement, ca.config_dir FROM agent_lanes l LEFT JOIN claude_accounts ca"
        " ON ca.id = l.desired_account WHERE l.agent_id = ?"
    )
    host = (
        "SELECT h.id FROM hosts h WHERE h.is_local = 1 AND h.disabled = 0 AND h.label <> ? AND EXISTS"
        " (SELECT 1 FROM host_keys k WHERE k.host_id = h.id AND k.revoked_at IS NULL)"
    )
    lead = "SELECT id FROM projects WHERE lead_id = ? AND archived_at IS NULL"
    dm = "SELECT t.agent_id FROM dm_messages m JOIN dm_threads t ON t.id = m.thread_id WHERE m.id = ?"
    meta = "SELECT value FROM meta WHERE key = ?"
    stale = "SELECT * FROM lead_start_requests WHERE answered_at IS NULL AND approved IS NOT NULL"
    expected = {
        "auth/agents.py::frozen_guard.<locals>.check.<locals>.<lambda>": {dm, meta},
        "auth/agents.py::AgentKeys.touch.<locals>.<lambda>": {dm, meta},
        "domain/lead_starts.py::open_request.<locals>.<lambda>": {lead, cols},
        "domain/lead_starts.py::open_for_host.<locals>.<lambda>": {stale, host, lead, cols},
        "domain/lead_starts.py::_guard.<locals>.<lambda>": {host, lead, cols},
    }
    for ident, texts in expected.items():
        fn = s.funcs[ident]
        assert fn.received == texts and not fn.unresolved, ident
        assert not fn.writes and all(t.startswith("SELECT") for t in fn.received), ident


def _bad(s: ws.Scanner, ident: str) -> bool:
    return s.funcs[ident].unresolved > 0


def test_plumbing_is_exempt_per_function_never_per_file(tmp_path: Path) -> None:
    """A governed write or an unreadable statement in a file the journal skips as an issuer is still judged
    (rule 1): the seen file can never name it, so it is NEW, and an unreadable one is UNRESOLVED."""
    s = ws.Scanner()
    s.add_module("domain/write_journal.py", "def sneak(c):\n    c.execute('DELETE FROM tickets')\n")
    s.add_module("db/connection.py", "def sneak2(c, x):\n    c.execute(x.build())\n")
    s.analyse()
    found = judge(s, doc([]), tmp_path)
    assert any(p.startswith("NEW domain/write_journal.py::sneak") for p in found)
    assert any(p.startswith("UNRESOLVED db/connection.py::sneak2") for p in found)


def test_dict_get_adds_its_default_and_an_empty_set_is_no_reading() -> None:
    s = scan(
        a=(
            "D = {'a': 'DELETE FROM notes'}\n"
            "def one(tx, k):\n    tx.execute(D.get(k, 'DELETE FROM tickets'))\n"
            "def two(tx, k):\n    tx.execute(D.get(k, make()))\n"
            "E = {}\n"
            "def three(tx, k):\n    tx.execute(E[k])\n"
        )
    )
    assert s.funcs["a.py::one"].writes == {"notes", "tickets"}
    assert _bad(s, "a.py::two") and _bad(s, "a.py::three")


def test_a_parameter_assigned_again_has_no_one_text() -> None:
    s = scan(
        a=(
            "def run(tx, sql):\n    if sql is None:\n        sql = 'SELECT 1'\n    tx.execute(sql)\n"
            "def caller(tx):\n    run(tx, 'DELETE FROM tickets')\n"
        )
    )
    assert _bad(s, "a.py::run")


def test_a_collection_that_is_changed_is_no_literal() -> None:
    s = scan(
        a=(
            "def plain(tx):\n    for t in ['notes', 'tags']:\n        tx.execute(f'DELETE FROM {t}')\n"
            "def appended(tx, c):\n    ts = ['notes']\n    if c:\n        ts.append('tickets')\n"
            "    for t in ts:\n        tx.execute(f'DELETE FROM {t}')\n"
            "def extended(tx):\n    ts = ['notes']\n    ts.extend(['tickets'])\n"
            "    for t in ts:\n        tx.execute(f'DELETE FROM {t}')\n"
            "def itemset(tx):\n    ts = ['notes']\n    ts[0] = 'tickets'\n"
            "    for t in ts:\n        tx.execute(f'DELETE FROM {t}')\n"
            "def augmented(tx):\n    ts = ['notes']\n    ts += ['tickets']\n"
            "    for t in ts:\n        tx.execute(f'DELETE FROM {t}')\n"
            "MOD = {'a': 'DELETE FROM notes'}\nMOD['b'] = 'DELETE FROM tickets'\n"
            "def module_dict(tx, k):\n    tx.execute(MOD[k])\n"
        )
    )
    assert s.funcs["a.py::plain"].writes == {"notes", "tags"} and not _bad(s, "a.py::plain")
    for name in ("appended", "extended", "itemset", "augmented", "module_dict"):
        assert _bad(s, f"a.py::{name}"), name


def test_an_execution_method_that_is_not_called_directly_is_unresolved() -> None:
    s = scan(
        a=(
            "def alias(tx):\n    run = tx.execute\n    run(make())\n"
            "def either(tx, many):\n    (tx.executemany if many else tx.execute)('DELETE FROM tickets', ())\n"
            "def by_name(tx):\n    getattr(tx, 'query_one')(make())\n"
            "def handed(tx):\n    helper(tx.query_one)\n"
            "def url(u):\n    parts = urlsplit(u)\n    return parts.query\n"
            "def not_url(u):\n    return u.query\n"
        )
    )
    for name in ("alias", "either", "by_name", "handed", "not_url"):
        assert _bad(s, f"a.py::{name}"), name
    assert not _bad(s, "a.py::url")  # a named rule: the query string of a split URL (test + bite)


def test_the_named_references_are_exactly_two_places_and_the_program_keeps_them() -> None:
    assert {ident for ident, _attr in ws.NAMED_REFERENCES} == {
        "auth/agents.py::AgentKeys.identity_frozen",
        "domain/tx.py::Tx._sql",
    }
    src = Path(crewhub_loops.__file__).parent
    s = ws.Scanner()
    for module in ("auth/agents.py", "domain/tx.py"):
        s.add_module(module, (src / module).read_text(encoding="utf-8"))
    s.analyse()
    assert not s.funcs["auth/agents.py::AgentKeys.identity_frozen"].unresolved
    assert not s.funcs["domain/tx.py::Tx._sql"].unresolved
    text = (src / "auth/agents.py").read_text(encoding="utf-8")
    assert text.count("frozen_actor(self.db.query_one, principal_id, request_message)") == 1
    tx_text = (src / "domain/tx.py").read_text(encoding="utf-8")
    assert tx_text.count("(self.conn.executemany if many else self.conn.execute)(sql, params)") == 1


def test_frozen_actor_runs_only_its_two_literal_selects_with_the_callable_it_is_given() -> None:
    from crewhub_loops.auth.agents import frozen_actor

    seen: list[str] = []

    def query_one(sql: str, params: tuple[object, ...]) -> Any:
        seen.append(sql)
        return {"value": '{"ids": ["x"]}', "agent_id": "x"}

    assert frozen_actor(query_one, "other", "msg-1") is True
    assert seen == [
        "SELECT value FROM meta WHERE key = ?",
        "SELECT t.agent_id FROM dm_messages m JOIN dm_threads t ON t.id = m.thread_id"
        " WHERE m.id = ?",
    ]
    assert all(t.startswith("SELECT") for t in seen)


def test_every_statement_of_a_script_is_classified() -> None:
    s = scan(
        a=(
            "def script(c):\n    c.executescript('BEGIN; DELETE FROM tickets; COMMIT;')\n"
            "def half(c, x):\n    c.executescript(f'BEGIN; {x}; COMMIT;')\n"
            "def trigger(c):\n    c.executescript('CREATE TRIGGER t AFTER INSERT ON n BEGIN SELECT 1; END; DELETE FROM ticket_labels;')\n"
        )
    )
    assert s.funcs["a.py::script"].writes == {"tickets"}
    assert _bad(s, "a.py::half")
    assert s.funcs["a.py::trigger"].writes == {"ticket_labels"}


def test_several_lambdas_of_one_name_that_write_are_unresolved() -> None:
    two = scan(
        a="H = {'a': lambda tx: tx.execute('DELETE FROM tickets'), 'b': lambda tx: tx.execute('DELETE FROM ticket_labels')}\n"
    )
    assert _bad(two, "a.py::<lambda>")
    reads = scan(
        a="R = {'a': lambda tx: tx.execute('SELECT 1'), 'b': lambda tx: tx.execute('SELECT 2')}\n"
    )
    assert not _bad(reads, "a.py::<lambda>")
    one = scan(a="ONE = {'a': lambda tx: tx.execute('DELETE FROM tickets')}\n")
    assert not _bad(one, "a.py::<lambda>") and one.funcs["a.py::<lambda>"].writes == {"tickets"}


def test_a_parameter_or_a_local_import_that_shadows_a_module_name_is_followed_or_unresolved() -> (
    None
):
    s = scan(
        a=("from . import db\nSQL = 'DELETE FROM tickets'\ndef purge(db):\n    db.execute(SQL)\n"),
        db="def execute(x):\n    pass\n",
    )
    assert s.funcs["a.py::purge"].writes == {"tickets"} and s.funcs["a.py::purge"].executions == 1
    t = scan(
        a=(
            "def first(tx):\n    from . import ticket_sql as q\n    tx.execute(q.DEL)\n"
            "def second(tx):\n    from . import other_sql as q\n    tx.execute(q.DEL)\n"
        ),
        ticket_sql="DEL = 'DELETE FROM tickets'\n",
        other_sql="DEL = 'DELETE FROM notes'\n",
    )
    # each function's own import is followed: one reads the tickets text, the other the notes text
    assert t.funcs["a.py::first"].writes == {"tickets"} and not t.funcs["a.py::first"].unresolved
    assert t.funcs["a.py::second"].writes == {"notes"} and not t.funcs["a.py::second"].unresolved
    twice = scan(
        a=(
            "def both(tx):\n    from . import ticket_sql as q\n    from . import other_sql as q\n"
            "    tx.execute(q.DEL)\n"
        ),
        ticket_sql="DEL = 'DELETE FROM tickets'\n",
        other_sql="DEL = 'DELETE FROM notes'\n",
    )
    assert _bad(twice, "a.py::both")  # one name, two imports in one function: not read


def test_a_callable_used_in_a_nested_scope_or_with_its_text_not_first_is_unresolved() -> None:
    nested = scan(
        a=(
            "def count(fetch, x):\n    fetch('SELECT 1')\n    def extra():\n        fetch(x)\n    extra()\n"
            "def run(tx):\n    count(lambda sql: tx.execute(sql), make())\n"
        )
    )
    assert _bad(nested, "a.py::run.<locals>.<lambda>")
    second = scan(
        a=(
            "def count(fetch):\n    return fetch('SELECT 1', 'DELETE FROM tickets')\n"
            "def run(tx):\n    count(lambda label, text: tx.execute(text))\n"
        )
    )
    assert _bad(second, "a.py::run.<locals>.<lambda>")


def test_named_percent_with_without_a_verb_and_temp_ddl_with_another_target_are_unresolved() -> (
    None
):
    s = scan(
        a=(
            "def named(c):\n    c.execute('DELETE FROM ticket_%(kind)s' % {'kind': 'labels'})\n"
            "def no_verb(c):\n    c.execute('WITH keep AS (SELECT 1) {}'.format(stmt='DELETE FROM tickets'))\n"
            "def with_ok(c):\n    c.execute('WITH keep AS (SELECT 1) DELETE FROM tickets')\n"
            "def ddl_other(c, n):\n    c.execute(f'CREATE TABLE {n} AS SELECT * FROM temp.stage')\n"
            "def ddl_temp(c, n):\n    c.execute(f'CREATE TEMP TABLE {n} (a)')\n    c.execute(f'DROP TABLE IF EXISTS temp.{n}')\n"
        )
    )
    for name in ("named", "no_verb", "ddl_other"):
        assert _bad(s, f"a.py::{name}"), name
    assert not _bad(s, "a.py::with_ok") and s.funcs["a.py::with_ok"].writes == {"tickets"}
    assert not _bad(s, "a.py::ddl_temp")


def test_a_temp_table_is_the_journals_own_and_a_main_table_is_not() -> None:
    s = scan(
        a="def f(c):\n    c.execute('DELETE FROM temp.write_journal')\n    c.execute('DELETE FROM main.tickets')\n"
    )
    assert s.funcs["a.py::f"].writes == {"tickets"}


def test_a_site_a_test_run_reaches_passes_and_a_new_one_fails_by_name(tmp_path: Path) -> None:
    s = scan(a=SITE)
    assert judge(s, doc(["a.py::move"]), tmp_path) == []
    new = judge(s, doc([]), tmp_path)
    assert len(new) == 1 and new[0].startswith("NEW a.py::move writes tickets")
    assert judge(s, doc([]), tmp_path, fail_on_new=False) == []  # a report, not a refusal
    assert judge(s, doc(["a.py::move.<locals>.inner"]), tmp_path)  # a nested issuer is its own unit


def test_a_baseline_line_is_stale_when_a_test_reaches_the_site_or_it_is_no_site(
    tmp_path: Path,
) -> None:
    s = scan(a=SITE)
    assert judge(s, doc([]), tmp_path, baseline={"a.py::move": "a real clock"}) == []
    stale = judge(s, doc(["a.py::move"]), tmp_path, baseline={"a.py::move": "a real clock"})
    assert len(stale) == 1 and stale[0].startswith("STALE baseline line a.py::move")
    gone = judge(s, doc(["a.py::move"]), tmp_path, baseline={"a.py::gone": "x"})
    assert len(gone) == 1 and "no governed write site" in gone[0]


def test_a_function_the_run_saw_that_the_scanner_does_not_list_fails(tmp_path: Path) -> None:
    s = scan(a=SITE)
    found = judge(s, doc(["a.py::move", "b.py::other"]), tmp_path)
    assert len(found) == 1 and "b.py::other" in found[0]


def test_a_missing_partial_or_narrowed_seen_file_fails_closed(tmp_path: Path) -> None:
    s = scan(a=SITE)
    for bad in (
        None,
        [],
        doc(["a.py::move"], complete=False),
        doc(["a.py::move"], workers_reported=3),
        doc(["a.py::move"], collected=12),
        doc(["a.py::move"], args=["test_one.py"]),
        doc(["a.py::move"], version=2),
        doc(["a.py::move"], python_files=["test_one.py"]),  # `-o python_files=...` narrows the run
        doc("a.py::move"),
    ):
        assert judge(s, bad, tmp_path), bad
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "".join(f"def test_{i}() -> None:\n    pass\n" for i in range(5100)), encoding="utf-8"
    )
    left_out = judge(
        s, doc(["a.py::move"]), tmp_path
    )  # 5000 collected, 5100 on disk: a file was left out
    assert len(left_out) == 1 and "a test file was left out" in left_out[0]


def test_an_unresolved_or_unobserved_statement_fails_unless_its_line_is_in_the_baseline_and_a_line_locks_fail_on_new_sites(
    tmp_path: Path,
) -> None:
    unresolved = scan(a=SITE + "def f(conn, p):\n    for s in open(p):\n        conn.execute(s)\n")
    seen = doc(["a.py::move"])
    assert [p.split(":")[0] for p in judge(unresolved, seen, tmp_path)] == ["UNRESOLVED a.py"]
    line = {"a.py::f": "UNRESOLVED: statements read from a file"}
    assert judge(unresolved, seen, tmp_path, baseline=line, fail_on_new=False) == []
    locked = judge(unresolved, seen, tmp_path, baseline=line, fail_on_new=True)
    assert len(locked) == 1 and locked[0].startswith(
        "FAIL_ON_NEW_SITES cannot be on"
    )  # the lock, in code
    bare = scan(a="def move(conn):\n    conn.execute('UPDATE tickets SET a = 1')\n")
    assert judge(bare, doc(["a.py::move"]), tmp_path)[0].startswith("UNOBSERVED a.py::move")
    wrapped = scan(a=SITE + "def sneaky(conn):\n    from x import Tx\n    move(Tx(conn), 1)\n")
    assert judge(wrapped, seen, tmp_path)[0].startswith("UNOBSERVED a.py::sneaky -> a.py::move")
    held = {"a.py::move": "UNOBSERVED: a bare write"}
    assert judge(bare, doc(["a.py::move"]), tmp_path, baseline=held, fail_on_new=False) == []
    assert judge(bare, doc(["a.py::move"]), tmp_path, baseline=held)[0].startswith(
        "FAIL_ON_NEW_SITES cannot"
    )


def test_a_generic_executor_needs_a_listed_function_that_holds_such_a_statement_and_an_existing_test(
    tmp_path: Path,
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "def test_it() -> None:\n    pass\n", encoding="utf-8"
    )
    s = scan(
        a=SITE + "def run(conn, sql):\n    conn.execute(sql)\n", b="def plain(tx):\n    pass\n"
    )
    entry = cws.Generic("a.py::run", "why", "guard", "tests/test_x.py::test_it", 1)
    seen = doc(["a.py::move"])
    assert judge(s, seen, tmp_path, generic=[entry]) == []
    gone = cws.Generic("b.py::plain", "why", "guard", "tests/test_x.py::test_it", 1)
    assert judge(s, seen, tmp_path, generic=[gone])[0].startswith(
        "STALE generic executor b.py::plain"
    )
    nothing = cws.Generic("a.py::run", "why", "guard", "tests/test_x.py::test_missing", 1)
    assert "does not exist" in judge(s, seen, tmp_path, generic=[nothing])[0]
    for odd_ref in ("../x.py::test_it", "tests/../tests/test_x.py::test_it", "tests/test_x.py::it"):
        odd = cws.Generic(
            "a.py::run", "why", "guard", odd_ref, 1
        )  # a ref that exists but is no plain one
        assert "does not exist" in judge(s, seen, tmp_path, generic=[odd])[0], odd_ref
    wrong = cws.Generic("a.py::run", "why", "guard", "tests/test_x.py::test_it", 2)
    assert (
        "pins n=2" in judge(s, seen, tmp_path, generic=[wrong])[0]
    )  # a new statement is not covered
    lines = cws.parse_generic(["a | b | c | d", "a | b | c | d | n=x", "a | b | c | d | n=3"])
    assert len(lines[0]) == 1 and len(lines[1]) == 2


def test_a_table_whose_trigger_writes_a_governed_one_makes_its_writer_a_site(
    tmp_path: Path,
) -> None:
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE tickets (id); CREATE TABLE notes (id);"
        "CREATE TRIGGER t AFTER INSERT ON notes BEGIN UPDATE tickets SET id = 1; END;"
    )
    closure = cws.trigger_closure(conn, GOV)
    assert closure == {"notes": {"tickets"}}
    conn.executescript(
        "CREATE TABLE a (id); CREATE TABLE b (id);"
        "CREATE TRIGGER t1 AFTER INSERT ON a BEGIN INSERT INTO b VALUES (1); END;"
        "CREATE TRIGGER t2 AFTER INSERT ON b BEGIN INSERT INTO notes VALUES (1); END;"
        "CREATE TRIGGER t3 AFTER INSERT ON tickets BEGIN INSERT INTO a VALUES (1); END;"  # a cycle
    )
    assert cws.trigger_closure(conn, GOV)["a"] == {
        "tickets"
    }  # a -> b -> notes -> tickets, and it ends
    s = scan(a="def note(tx):\n    tx.execute('INSERT INTO notes (id) VALUES (1)')\n")
    assert [p.split(" writes")[0] for p in judge(s, doc([]), tmp_path, closure=closure)] == [
        "NEW a.py::note"
    ]


def test_the_pinned_lists_of_the_repository_parse_and_every_generic_test_exists() -> None:
    baseline, bad = cws.parse_baseline(cws.read_lines(cws.BASELINE))
    generic, bad_generic = cws.parse_generic(cws.read_lines(cws.GENERIC))
    assert bad == [] and bad_generic == []
    assert baseline == {}  # the first baseline of sites no test run reaches is empty
    assert len(generic) == 8
    for g in generic:
        assert cws.test_exists(Path(__file__).resolve().parents[1], g.test), g.test


def test_the_check_has_no_name_enforcing_and_its_switch_is_a_ci_gate_that_is_on() -> None:
    """`permission_check.ENFORCING` is the product's enforcement switch and stays OFF; this check's own
    switch has another name, so a search for the product's never lands here."""
    assert not hasattr(cws, "ENFORCING")
    assert "ENFORCING" not in Path(cws.__file__).read_text(encoding="utf-8")
    assert cws.FAIL_ON_NEW_SITES is True


def test_the_shapes_the_third_review_planted_are_seen_or_refused_by_the_site_check(
    tmp_path: Path,
) -> None:
    import write_roads as wr  # noqa: PLC0415 - the shapes are shared with the inventory check

    for label, modules in wr.SHAPES:
        found = judge(
            scan(**{k.removesuffix(".py"): v for k, v in modules.items()}), doc([]), tmp_path
        )
        assert found, label


_TABLE_WRITER = (
    "def clear(tx, table):\n    tx.execute(f'DELETE FROM {table}')\n"
    "def known(tx):\n    clear(tx, 'notes')\n"
)


def test_assigning_the_writer_to_another_name_cannot_hide_a_caller() -> None:
    s = scan(store=_TABLE_WRITER + "def edit(tx):\n    purge = clear\n    purge(tx, 'tickets')\n")
    assert _bad(s, "store.py::clear")


def test_a_reexported_writer_keeps_known_writes_and_refuses_incomplete_inference() -> None:
    s = scan(
        store=_TABLE_WRITER,
        relay="from .store import clear\n",
        route="def edit(tx):\n    from .relay import clear as purge\n    purge(tx, 'tickets')\n",
    )
    assert s.funcs["store.py::clear"].writes == {"notes"}
    assert _bad(s, "store.py::clear")


def test_a_qualified_call_to_a_renamed_reexport_cannot_hide_a_caller() -> None:
    s = scan(
        store=_TABLE_WRITER,
        relay="from .store import clear as purge\n",
        route="from . import relay\ndef edit(tx):\n    relay.purge(tx, 'tickets')\n",
    )
    assert s.funcs["store.py::clear"].writes == {"notes"}
    assert _bad(s, "store.py::clear")


def test_source_and_migration_writes_survive_comments_quotes_and_spaced_schema_dots() -> None:
    for sql in (
        "UPDATE main . tickets SET id = 1",
        "INSERT INTO main. [tickets] VALUES (1)",
        "DELETE FROM 'tickets' WHERE id = 1",
        "UPDATE/*comment*/[main] /* next */ . /* next */ [tickets] SET id = 2",
        "REPLACE INTO main . tickets VALUES(3)",
        'UPDATE"tickets" SET id = 4',
    ):
        scanner = scan(a=f"def edit(tx):\n    tx.execute({sql!r})\n")
        fn = scanner.funcs["a.py::edit"]
        assert "tickets" in fn.writes and any(table == "tickets" for _, table in fn.write_calls)
        assert any(table == "tickets" for _, table in ws.write_targets(sql))


def test_a_trigger_comment_cannot_hide_a_governed_target() -> None:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(
            "CREATE TABLE tickets(id); CREATE TABLE notes(id);"
            "CREATE TRIGGER mirror AFTER INSERT ON notes BEGIN "
            "SELECT '/* this is a string */' AS [note--header]; /* ignore this text */ "
            "UPDATE /* keep this target */ [tickets] SET id = NEW.id; END;"
        )
        assert cws.trigger_closure(conn, GOV) == {"notes": {"tickets"}}
        assert not cws.trigger_problems(conn)
        # A previous refusal remains a refusal even if we now recover the target too.
        conn.execute("CREATE TRIGGER old AFTER UPDATE ON notes BEGIN UPDATE[tickets] SET id=2; END")
        assert cws.trigger_problems(conn) == [
            "trigger old: a write whose target table cannot be read"
        ]


def test_an_audit_trigger_can_record_a_verb_as_a_value_and_keep_a_quoted_target() -> None:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(
            "CREATE TABLE notes(id); CREATE TABLE log(kind); CREATE TABLE 'update'(id);"
            "CREATE TRIGGER audit AFTER UPDATE ON notes BEGIN "
            "INSERT INTO log(kind) VALUES ('update'); END;"
            "CREATE TRIGGER mirror AFTER INSERT ON log BEGIN "
            "UPDATE 'update' SET id = 1; END;"
        )
        assert cws.trigger_problems(conn) == []
        assert cws.trigger_closure(conn, frozenset({"update"})) == {
            "notes": {"update"},
            "log": {"update"},
        }


def test_an_unreadable_trigger_write_seen_only_by_the_second_reading_is_refused() -> None:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as conn:
        # The first reading stops at the -- inside the bracketed name.
        sql = (
            "CREATE TRIGGER mirror AFTER INSERT ON notes BEGIN "
            "SELECT 1 AS [note--header]; UPDATE [two words] SET id = 'update'; END"
        )
        conn.executescript("CREATE TABLE notes(id); CREATE TABLE [two words](id);")
        conn.execute(sql)
        assert "UPDATE" not in ws.strip_comments(sql)
        assert cws.trigger_problems(conn) == [
            "trigger mirror: a write whose target table cannot be read"
        ]


def test_sql_findings_include_the_previous_reading_even_for_ambiguous_names() -> None:
    sql = "UPDATE main . tickets SET id=2; DELETE FROM notes; UPDATE main.tickets SET id=1"
    old = {
        ((m[1] or "").lower(), m[2].lower()) for m in ws.WRITE_SQL.finditer(ws.strip_comments(sql))
    }
    assert ("", "main") in old and old <= ws.write_targets(sql)
    s = scan(a=f"def move(tx):\n    tx.executescript({sql!r})\n")
    assert {name for _, name in old} <= s.funcs["a.py::move"].writes


def test_a_road_no_test_takes_any_more_is_red_also_when_its_writer_is_still_reached() -> None:
    """CL-916: both roads end in the same function, so the comparison by function stays green."""
    must = ["ticket.create | tickets | insert", "ticket.import | tickets | insert"]
    assert cws.road_problems(doc([SITE], roads=must), must)[0] == []
    (gone,) = cws.road_problems(doc([SITE], roads=must[:1]), must)[0]
    assert gone.startswith("NO LONGER REACHED ticket.import | tickets | insert")
    (new,) = cws.road_problems(doc([SITE], roads=must), must[:1])[0]
    assert new.endswith("write-reached-roads.txt: ticket.import | tickets | insert")
    assert cws.road_problems(doc([SITE]), must)[0]  # a run that says nothing about roads
    for lines in (must[::-1], [*must, must[1]], ["ticket.create | tickets"]):
        assert cws.road_problems(doc([SITE], roads=must), lines)[0], lines
