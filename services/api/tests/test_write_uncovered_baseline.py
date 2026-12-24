"""CL-853 B1: the shape of `scripts/write-uncovered-baseline.txt`: a reason per line, no duplicate, sorted, each group named
module::function table operation, and the table one the journal governs (a line for an ungoverned table could never be reached)."""

import collections
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import wj_baseline
from crewhub_loops.auth.write_catalogue import GOVERNED


def test_every_baseline_line_has_a_reason_a_valid_group_and_is_listed_once_in_order() -> None:
    lines = [
        raw
        for raw in (
            Path(__file__).resolve().parents[3] / "scripts" / "write-uncovered-baseline.txt"
        )
        .read_text(encoding="utf-8")
        .splitlines()
        if raw.strip() and not raw.startswith("#")
    ]
    keys = [raw.partition(" | ")[0].strip() for raw in lines]
    assert keys == sorted(set(keys)), "sorted, no duplicate"
    for raw in lines:
        key, sep, reason = raw.partition(" | ")
        assert sep and reason.strip(), f"no reason: {raw}"
        site, table, op = key.rsplit(" ", 2)
        opener, arrow, issuer = site.partition(" > ")
        assert arrow and "::" in opener and "::" in issuer, raw  # opener > issuer
        assert not opener.startswith("tests/") and not issuer.startswith("tests/"), raw
        assert table in GOVERNED and op in ("insert", "update", "delete"), raw
    assert set(wj_baseline()) == set(keys)


UNKNOWN = ("tickets", "update", "tk_1", "domain/zz.py::open > domain/zz.py::write")
RAW = ("tickets", "update", "tk_1", "")


def _run_fixture(rows: list, off: tuple = (), mode: str = "full", before: tuple = ()) -> None:
    """Runs the REAL autouse fixture `_strict_write_journal` around a window that holds `rows`
    (`before`: records made before the fixture was entered): returns, or raises its failure."""
    import conftest
    from crewhub_loops.domain import write_journal as wj

    request = SimpleNamespace(
        config=SimpleNamespace(getini=lambda _name: mode),
        node=SimpleNamespace(nodeid="tests/test_x.py::test_y"),
    )
    wj._strict_log.extend(before)
    gen = conftest._strict_write_journal.__wrapped__(request)  # type: ignore[attr-defined]
    next(gen)
    wj._strict_log.extend(rows)
    wj._strict_off.extend(off)
    try:
        next(gen)
    except StopIteration:
        return


@pytest.fixture
def judged(swapped_session_logs: None, monkeypatch: pytest.MonkeyPatch) -> None:
    import conftest

    monkeypatch.setattr(conftest, "_wj_seen", set())
    monkeypatch.setattr(conftest, "_wj_raw", collections.Counter())
    monkeypatch.setattr(conftest, "_wj_late", [])


def test_the_fixture_fails_a_test_whose_window_holds_a_group_the_baseline_does_not_list(
    judged: None,
) -> None:
    with pytest.raises(pytest.fail.Exception, match="domain/zz.py::open > domain/zz.py::write"):
        _run_fixture([UNKNOWN])


def test_a_group_made_before_the_fixture_was_entered_is_still_judged_after_a_look_and_a_reset(
    judged: None,
) -> None:
    """No setup drain, and neither a test's own look nor an observation reset takes what the
    judge still has to see."""
    from crewhub_loops.domain import write_journal as wj

    wj._strict_log.append(UNKNOWN)
    wj.strict_take()  # a test's own look
    wj.reset_process_state()  # an observation reset (ready_ticket does it)
    with pytest.raises(pytest.fail.Exception, match="domain/zz.py::open"):
        _run_fixture([])


def test_the_fixture_passes_a_test_whose_window_holds_only_raw_sql_and_counts_it(
    judged: None,
) -> None:
    import conftest

    _run_fixture([RAW, RAW])
    assert conftest._wj_raw == {"tests/test_x.py": 2}  # the summary line shows it, no group


def test_the_fixture_fails_a_write_transaction_run_while_the_journal_was_off_and_the_session_keeps_it(
    judged: None,
) -> None:
    import conftest

    with pytest.raises(pytest.fail.Exception, match="not watching"):
        _run_fixture([], off=("dead",))
    assert any("not watching" in line for line in conftest._wj_late)  # an xfail cannot absorb it


def test_a_sandboxed_database_never_reaches_the_session_judge_and_every_other_one_does(
    strict_on: None,
) -> None:
    """Synthetic records of a test go to its sandbox, by database instance; the real writes of
    any other database reach the session's log whatever a sandboxed test does meanwhile."""
    from crewhub_loops.domain import write_journal as wj
    from crewhub_loops.domain.tickets import create_ticket
    from crewhub_loops.domain.tx import write_tx
    from test_write_journal import world

    sandboxed, _ = world()
    real, _ = world()
    wj.sandbox(sandboxed)
    before = len(wj._strict_log)
    # Ticket creation is scoped. A test's raw update is still recorded on each connection.
    first = create_ticket(sandboxed, None, actor_id="nick", project="demo", title="synthetic")
    with write_tx(sandboxed) as tx:
        tx.execute("UPDATE tickets SET title = 'one' WHERE id = ?", (first["id"],))
    assert len(wj._strict_log) == before  # the sandbox's rows never reached the session log
    assert wj.sandbox_take() == ([("tickets", "update", first["id"], "")], [])
    second = create_ticket(real, None, actor_id="nick", project="demo", title="a real write")
    with write_tx(real) as tx:
        tx.execute("UPDATE tickets SET title = 'two' WHERE id = ?", (second["id"],))
    assert wj._strict_log[before:] == [("tickets", "update", second["id"], "")]


def test_a_new_database_is_never_in_the_sandbox_of_an_old_one() -> None:
    """Python can give the address of a dead database to a new one, whose writes must be judged: so
    the sandbox ends with its database, and an address is no way into it."""
    from crewhub_loops.db.connection import Database
    from crewhub_loops.domain import write_journal as wj

    old = Database(":memory:")
    wj.sandbox(old)
    assert wj._row_log(SimpleNamespace(strict_db=old)) is wj._sandbox_log  # type: ignore[arg-type]
    del old
    assert not list(wj._sandboxed)
    new = Database(":memory:")
    assert wj._row_log(SimpleNamespace(strict_db=new)) is wj._strict_log  # type: ignore[arg-type]


def test_what_a_test_planted_is_gone_when_it_ends(judged: None) -> None:
    from crewhub_loops.domain import write_journal as wj

    class Planted:
        pass

    db = Planted()
    wj.sandbox(db)
    wj._sandbox_log.append(UNKNOWN)
    wj._sandbox_off.append("dead")
    _run_fixture([])
    assert (list(wj._sandboxed), wj.sandbox_take()) == ([], ([], []))


def _session(mode: str = "full", seen: str = "", args: Any = None, **option: Any) -> Any:
    whole = [str(Path(__file__).resolve().parent)]  # the whole test root
    return SimpleNamespace(
        config=SimpleNamespace(
            args=whole if args is None else args,
            getini=lambda name: (
                seen
                if name == "write_sites_seen"
                else ["test_*.py", "*_test.py"]
                if name == "python_files"
                else mode
            ),
            option=SimpleNamespace(
                **{
                    "keyword": "",
                    "markexpr": "",
                    "deselect": None,
                    "ignore": None,
                    "ignore_glob": None,
                    **option,
                }
            ),
        ),
        exitstatus=0,
    )


@pytest.fixture
def finishing(swapped_session_logs: None, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The controller's state, set aside and complete: every baseline group seen, one worker. The
    session's other end-of-run steps are stubbed; the registered hooks themselves run."""
    import conftest

    # Exercise stale entries even once the real baseline is empty.
    baseline = {**wj_baseline(), "domain/a.py::open > domain/a.py::write tickets insert": "fixture"}
    monkeypatch.setattr(conftest, "wj_baseline", lambda: baseline)
    monkeypatch.setattr(conftest, "_wj_seen", set(baseline))
    for name in ("_wj_seen_by_workers", "_wj_raw_by_workers"):
        monkeypatch.setattr(conftest, name, type(getattr(conftest, name))())
    for name in ("_wj_late", "_wj_late_by_workers", "_wj_worker_errors"):
        monkeypatch.setattr(conftest, name, [])
    monkeypatch.setattr(conftest, "_wj_workers", {"started": 1, "reported": 1})
    monkeypatch.setattr(conftest, "_wj_deselected", [0])
    monkeypatch.setattr(conftest, "_wj_deselected_by_workers", [0])
    monkeypatch.setattr(conftest.caller_env, "sweep_sentinels", lambda: None)
    monkeypatch.setattr(conftest.live_paths_guard, "drain", lambda: [])
    monkeypatch.setattr(conftest.release_env, "drain", lambda: [])
    monkeypatch.setattr(conftest, "_take_process_starts", lambda: [])
    return conftest


def _finish(conftest: Any, session: Any, later: int | None = None) -> Any:
    """The REGISTERED hooks, not the helpers behind them: the controller's session-end hook and
    the wrapper that publishes the file around it (`later`: an exit status a hook outside
    them sets afterwards, as pytest's own `--max-warnings` verdict does)."""
    wrapper = conftest._WjPublisher().pytest_sessionfinish(session, 0)
    next(wrapper)
    conftest.pytest_sessionfinish(session, 0)
    if later is not None:
        session.exitstatus = later
    try:
        next(wrapper)
    except StopIteration:
        pass
    return session.exitstatus


def test_a_complete_full_run_passes(finishing: Any) -> None:
    assert _finish(finishing, _session()) == 0


def test_a_full_run_writes_one_seen_file_with_every_workers_sites_and_a_targeted_run_none(
    finishing: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """CL-853 B2a: the controller writes the write sites the run saw (its own and its workers'),
    only in full mode and only to the path pytest's configuration names."""
    import json

    from crewhub_loops.domain import write_journal as wj

    monkeypatch.setattr(wj, "_seen_issuers", {"domain/x.py::f"})
    monkeypatch.setattr(finishing, "_wj_issuers_by_workers", set())
    monkeypatch.setattr(wj, "_seen_roads", {"a | tickets | insert"})
    monkeypatch.setattr(finishing, "_wj_roads_by_workers", set())
    finishing.pytest_testnodedown(  # the registered hook: a worker's hand-over
        SimpleNamespace(
            workeroutput={
                "wj_seen": sorted(finishing._wj_seen),
                "wj_issuers": ["domain/y.py::g"],
                "wj_roads": ["b | tickets | update"],
            }
        ),
        None,
    )
    finishing._wj_workers.update(started=1, reported=1)
    worker = _session()
    worker.config.workeroutput = {}  # a worker's own end of session exports its set
    finishing.pytest_sessionfinish(worker, 0)
    assert worker.config.workeroutput["wj_issuers"] == ["domain/x.py::f"]
    target = tmp_path / "seen.json"
    assert _finish(finishing, _session(seen=str(target))) == 0
    document = json.loads(target.read_text())
    assert document["issuers"] == ["domain/x.py::f", "domain/y.py::g"]
    assert document["roads"] == ["a | tickets | insert", "b | tickets | update"]
    assert document["complete"] is True and document["workers_started"] == 1
    assert document["python_files"] == ["test_*.py", "*_test.py"]  # what the run collected by
    other = tmp_path / "targeted.json"
    assert _finish(finishing, _session(mode="1", seen=str(other))) == 0
    assert not other.exists()  # a targeted run proves nothing about the whole set
    assert _finish(finishing, _session(seen=str(tmp_path))) == 1  # a path that cannot be written


def _document(path: Path) -> Any:
    import json

    return json.loads(path.read_text())


def test_a_run_that_failed_for_any_reason_never_publishes_complete(
    finishing: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`complete` is true only when the exit status is still 0 after every guard AND the journal
    checks found nothing: each failing shape is checked against the file itself."""
    target = tmp_path / "seen.json"
    stale_line = _session(seen=str(target))
    finishing._wj_seen.discard(next(iter(finishing._wj_seen)))
    assert _finish(finishing, stale_line) == 1 and _document(target)["complete"] is False
    finishing._wj_seen.update(finishing.wj_baseline())  # everything reached again
    narrowed = [
        _session(seen=str(target), keyword="x"),
        _session(seen=str(target), args=[str(tmp_path / "test_one.py")]),  # a file selection
        _session(seen=str(target), args=[str(Path(__file__).resolve()) + "::test_x"]),  # a node
    ]
    for session in narrowed:
        assert _finish(finishing, session) == 1
        assert _document(target)["complete"] is False
    failing = _session(seen=str(target))
    failing.exitstatus = 1  # an ordinary test failed
    finishing.pytest_sessionfinish(failing, 1)
    assert _document(target)["complete"] is False
    monkeypatch.setattr(finishing.live_paths_guard, "drain", lambda: ["a live path"])
    guarded = _session(seen=str(target))  # a guard that speaks after the journal's own check
    assert _finish(finishing, guarded) == 1 and _document(target)["complete"] is False
    monkeypatch.setattr(finishing.live_paths_guard, "drain", lambda: [])
    finishing.pytest_testnodedown(SimpleNamespace(workeroutput={}), RuntimeError("down"))
    assert _finish(finishing, _session(seen=str(target))) == 1
    assert _document(target)["complete"] is False
    finishing._wj_worker_errors.clear()
    session = _session(seen=str(target))
    session.testscollected = 5902
    assert _finish(finishing, session) == 0  # and a whole, clean run is complete
    document = _document(target)
    assert document["complete"] is True and document["collected"] == 5902
    assert document["args"] == ["tests"]  # names only, never a path of this host


def test_the_file_is_published_after_a_later_hook_changed_the_exit_status(
    finishing: Any, tmp_path: Path
) -> None:
    target = tmp_path / "seen.json"
    assert _finish(finishing, _session(seen=str(target)), later=6) == 6  # --max-warnings' verdict
    assert _document(target)["complete"] is False


def test_the_publisher_wraps_the_session_end_from_the_outside(finishing: Any) -> None:
    options = finishing._WjPublisher.pytest_sessionfinish.pytest_impl
    assert options["wrapper"] and options["tryfirst"]  # outermost: it sees every later verdict


def test_the_publisher_is_registered_for_a_full_controller_only(finishing: Any) -> None:
    import pluggy

    for extra, expected in (({}, True), ({"workerinput": {}}, False)):
        manager = pluggy.PluginManager("pytest")
        config = _session().config
        config.pluginmanager = manager
        for name, value in extra.items():
            setattr(config, name, value)
        finishing.pytest_configure(config)
        assert (manager.get_plugin("wj_publish") is not None) is expected
    manager = pluggy.PluginManager("pytest")
    config = _session(mode="1").config
    config.pluginmanager = manager
    finishing.pytest_configure(config)
    assert manager.get_plugin("wj_publish") is None  # a targeted run writes nothing


def test_a_start_time_removal_error_names_the_file_never_its_path(
    finishing: Any, tmp_path: Path
) -> None:
    destination = tmp_path / "seen.json"
    destination.mkdir()  # cannot be unlinked: not a file
    with pytest.raises(pytest.UsageError) as raised:
        finishing.pytest_configure(_session(seen=str(destination)).config)
    assert "seen.json" in str(raised.value) and str(tmp_path) not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_a_leftover_complete_file_is_removed_at_start_and_a_failed_replace_leaves_none(
    finishing: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "seen.json"
    target.write_text('{"complete": true}')
    session = _session(seen=str(target))
    session.config.pluginmanager = __import__("pluggy").PluginManager("pytest")
    finishing.pytest_configure(session.config)
    assert not target.exists()  # an earlier run's file is never read as this run's
    monkeypatch.setattr(
        finishing.os, "replace", lambda *a: (_ for _ in ()).throw(OSError(28, "no space"))
    )
    assert _finish(finishing, _session(seen=str(target))) == 1
    assert list(tmp_path.iterdir()) == []  # no half file, no stray temporary
    seen = capsys.readouterr().err
    assert "seen.json" in seen and str(tmp_path) not in seen  # the file name, never its path


def test_check_sh_quotes_the_seen_path_inside_its_bash_command() -> None:
    line = [
        row
        for row in (Path(__file__).resolve().parents[3] / "scripts" / "check.sh")
        .read_text(encoding="utf-8")
        .splitlines()
        if "write_sites_seen" in row
    ]
    assert len(line) == 1 and 'write_sites_seen=\\$TMPDIR/write-sites-seen.json\\"' in line[0]
    assert '-o \\"write_sites_seen=' in line[0]  # quoted for the inner shell: a path with a space


def test_a_stale_baseline_line_fails_the_run(finishing: Any) -> None:
    finishing._wj_seen.discard(next(iter(finishing._wj_seen)))
    assert _finish(finishing, _session()) == 1


def test_a_seen_group_that_is_not_in_the_baseline_fails_the_run_even_if_a_test_xfailed(
    finishing: Any,
) -> None:
    finishing._wj_seen.add("domain/zz.py::open > domain/zz.py::write tickets update")
    assert _finish(finishing, _session()) == 1


def test_a_write_outside_every_tests_window_is_judged_at_the_end_of_the_session(
    finishing: Any,
) -> None:
    from crewhub_loops.domain import write_journal as wj

    wj._strict_log.append(UNKNOWN)  # a module fixture's, an app shutdown's: no test window
    assert _finish(finishing, _session()) == 1


def test_a_worker_that_went_down_or_sent_no_report_fails_a_full_run(finishing: Any) -> None:
    finishing.pytest_testnodedown(SimpleNamespace(workeroutput={}), RuntimeError("crashed"))
    assert _finish(finishing, _session()) == 1


def test_a_worker_with_no_journal_report_fails_a_full_run_and_a_report_passes(
    finishing: Any,
) -> None:
    finishing._wj_workers.update(started=0, reported=0)
    finishing.pytest_configure_node(SimpleNamespace())
    finishing.pytest_testnodedown(SimpleNamespace(workeroutput={}), None)  # no wj_seen in it
    assert _finish(finishing, _session()) == 1
    finishing._wj_workers.update(started=0, reported=0)
    finishing.pytest_configure_node(SimpleNamespace())
    finishing.pytest_testnodedown(
        SimpleNamespace(workeroutput={"wj_seen": sorted(finishing._wj_seen)}), None
    )  # no wj_issuers: a missing key is not an empty list
    assert _finish(finishing, _session()) == 1
    finishing._wj_workers.update(started=0, reported=0)
    finishing.pytest_configure_node(SimpleNamespace())
    finishing.pytest_testnodedown(
        SimpleNamespace(workeroutput={"wj_seen": sorted(finishing._wj_seen), "wj_issuers": []}),
        None,
    )  # no wj_roads
    assert _finish(finishing, _session()) == 1
    finishing._wj_workers.update(started=0, reported=0)
    finishing.pytest_configure_node(SimpleNamespace())
    finishing.pytest_testnodedown(
        SimpleNamespace(
            workeroutput={"wj_seen": sorted(finishing._wj_seen), "wj_issuers": [], "wj_roads": []}
        ),
        None,
    )  # a legitimate empty list
    assert _finish(finishing, _session()) == 0


@pytest.mark.parametrize("option", ["keyword", "markexpr", "deselect", "ignore", "ignore_glob"])
def test_a_narrowed_collection_fails_a_full_run(finishing: Any, option: str) -> None:
    narrowed = _session(**{option: "x" if option in ("keyword", "markexpr") else ["x"]})
    assert _finish(finishing, narrowed) == 1


def test_a_deselection_on_a_worker_or_here_fails_a_full_run(finishing: Any) -> None:
    finishing.pytest_testnodedown(
        SimpleNamespace(workeroutput={"wj_seen": sorted(finishing._wj_seen), "wj_deselected": 2}),
        None,
    )
    finishing._wj_workers.update(started=1, reported=1)
    assert _finish(finishing, _session()) == 1
    finishing._wj_deselected_by_workers[0] = 0
    finishing.pytest_deselected([object()])
    assert _finish(finishing, _session()) == 1


def test_a_targeted_run_judges_but_proves_nothing_about_the_whole_set(finishing: Any) -> None:
    finishing._wj_seen.clear()
    assert _finish(finishing, _session(mode="1", keyword="some_test")) == 0


def test_the_baselines_are_read_from_their_fixed_paths_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.util

    import conftest

    root = Path(__file__).resolve().parents[3] / "scripts"
    growth = _growth()
    assert growth.FILES == (
        "scripts/write-uncovered-baseline.txt",
        "scripts/write-pending-baseline.txt",
        "scripts/write-journal-off-tests.txt",
        "scripts/write-not-exercised-baseline.txt",
        "scripts/write-generic-executors.txt",
        "scripts/write-pending-writers.txt",
        "scripts/write-other-databases.txt",
        "scripts/write-scoped-writers.txt",
        "scripts/write-table-words.txt",
        "scripts/migrations-not-additive.txt",
    )
    assert conftest._WJ_BASELINE == root / "write-uncovered-baseline.txt"
    assert conftest._WJ_OFF_TESTS == root / "write-journal-off-tests.txt"
    spec = importlib.util.spec_from_file_location("inventory", root / "check_write_inventory.py")
    assert spec and spec.loader
    inventory = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "inventory", inventory)  # its dataclasses look it up
    spec.loader.exec_module(inventory)
    assert inventory.BASELINE == root / "write-pending-baseline.txt"
    assert "check_baseline_growth.py" in (root / "check.sh").read_text(encoding="utf-8")
    for name in growth.FILES:  # each a real file
        assert (root.parent / name).is_file(), name


def test_the_off_tests_list_has_a_reason_per_line_and_every_test_exists() -> None:
    from conftest import wj_off_tests

    here = Path(__file__).resolve().parent
    for test_id, reason in wj_off_tests().items():
        assert reason, test_id
        path, _, name = test_id.partition("::")
        assert f"def {name.split('[')[0]}(" in (here.parent / path).read_text("utf-8"), test_id


def test_a_product_write_inside_a_test_opened_tx_is_judged_by_its_own_group(
    strict_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bite of the one rule: a product function writing a governed table inside a transaction a
    TEST opened is judged by its own group (`test-entry:... > issuer`), so without its line in the
    baseline the fixture fails the test; a test's own raw SQL is no group."""
    from conftest import wj_unknown
    from crewhub_loops.auth.permission_transitions import CREATIONS
    from crewhub_loops.domain import write_journal as wj
    from crewhub_loops.domain.tickets import create_ticket_in_tx
    from crewhub_loops.domain.tx import write_tx
    from test_write_journal import world

    db, _ = world()
    wj.sandbox(db)  # the group below is judged by the assertion, not by the session
    monkeypatch.delitem(CREATIONS, "backlog")  # deliberately leave this creation uncovered
    with write_tx(db, None) as tx:  # opened by this test
        create_ticket_in_tx(tx, actor_id="nick", project="demo", title="a product write")
        tx.execute("UPDATE tickets SET title = 'raw' WHERE title = 'a product write'")
    rows = wj.sandbox_take()[0]
    assert wj_unknown(rows, {}) == [
        "test-entry:domain/tickets.py::create_ticket_in_tx > domain/tickets.py::create_ticket_in_tx"
        " tickets insert"
    ]
    assert any(site == "" for _t, _o, _b, site in rows)  # the raw UPDATE: counted, not a group


_GROWTH: list[Any] = []


def _growth() -> Any:
    """The growth script as ONE module object for the whole test file (its exception classes
    must be the ones its code catches)."""
    import importlib.util

    if _GROWTH:
        return _GROWTH[0]
    path = Path(__file__).resolve().parents[3] / "scripts" / "check_baseline_growth.py"
    spec = importlib.util.spec_from_file_location("check_baseline_growth", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _GROWTH.append(module)
    return module


DIFF = (
    "diff --git a/scripts/write-uncovered-baseline.txt b/scripts/write-uncovered-baseline.txt\n"
    "--- a/scripts/write-uncovered-baseline.txt\n+++ b/scripts/write-uncovered-baseline.txt\n"
    "@@ -3,1 +3,0 @@\n-removed line\n@@ -9,0 +9,3 @@\n+new group one | why\n+   \n+new group two | why\n"
)
SHA_HEAD, SHA_DEV = "a" * 40, "b" * 40


class FakeGit:
    """A stand-in for `check_baseline_growth._git`: records every call."""

    def __init__(
        self,
        *,
        merge_base: str | None = "c" * 40,
        diff: str | None = DIFF,
        ref_missing: bool = False,
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.merge_base, self.diff, self.ref_missing = merge_base, diff, ref_missing

    def __call__(self, *args: str) -> str:
        self.calls.append(args)
        if args[0] == "rev-parse" and args[1] == "--verify":
            if self.ref_missing:
                raise _growth().GitError(1, "")
            return "c" * 40
        if args[0] == "rev-parse":
            return {"HEAD": SHA_HEAD, "HEAD^1": SHA_DEV}[args[1]]
        if args[0] == "merge-base":
            if self.merge_base is None:
                raise _growth().GitError(1, "")  # no shared history
            return self.merge_base
        if args[0] == "diff":
            if "write-reached-roads" in args[-1]:  # the list that must stay: nothing changed
                return ""
            if self.diff is None:
                raise _growth().GitError(128, "fatal: bad diff algorithm")
            return self.diff
        raise AssertionError(args)


def test_an_added_baseline_line_is_refused_unless_the_word_names_it_literally() -> None:
    growth = _growth()
    added = growth.added_lines(DIFF)
    assert added == ["new group one | why", "new group two | why"]  # blank and removed: nothing
    assert growth.refused(added, None) == added  # no trailer, no marker: every added line
    assert growth.refused(added, {"new group one | why"}) == ["new group two | why"]
    assert growth.refused(added, set(added)) == []
    cr = "@@ -1,0 +1,1 @@\n+# allowed\rnew_pending_table\n"  # records split on LF only
    assert growth.added_lines(cr) == ["# allowed\rnew_pending_table"]
    assert growth.added_lines("@@ -1,0 +1,1 @@\n+\r\n+\x0b\n") == []  # POSIX blank: no word needed


MUST = (
    "diff --git a/scripts/write-reached-roads.txt b/scripts/write-reached-roads.txt\n"
    "--- a/scripts/write-reached-roads.txt\n+++ b/scripts/write-reached-roads.txt\n"
    "@@ -1,1 +1,1 @@\n-# old\n+# new\n@@ -3,1 +3,0 @@\n-a | tickets | update\n"
    "@@ -5,1 +5,1 @@\n-moved\n+b | tickets | insert\n@@ -9,0 +9,1 @@\n+moved\n"
)


def test_a_list_that_must_stay_grows_freely_and_loses_a_line_only_with_the_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-916: the other way round than a baseline; a word to add is never a word to remove."""
    growth = _growth()
    must = growth.ROOT + "/" + growth.REQUIRED[0]
    assert Path(must).is_file() and not set(growth.REQUIRED) & set(growth.FILES)
    assert growth.removed_lines(MUST) == ["REMOVE a | tickets | update"]
    git = FakeGit()

    def answer(*args: str) -> str:
        if args[0] == "diff":
            return MUST if growth.REQUIRED[0] in args[-1] else ""
        return git(*args)

    monkeypatch.setattr(growth, "_git", answer)
    monkeypatch.delenv(growth.WORD_ENV, raising=False)
    assert growth.main() == growth.NOT_JUDGED  # without the word file nobody can say yes or no
    assert "- REMOVE a | tickets | update" in capsys.readouterr().out
    word = tmp_path / "word.txt"
    monkeypatch.setenv(growth.WORD_ENV, str(word))
    for text, result in (("a | tickets | update\n", 1), ("REMOVE a | tickets | update\n", 0)):
        word.write_text(text)
        assert growth.main() == result, text


def test_the_growth_check_fails_on_a_bad_word_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    growth = _growth()
    for bad in (tmp_path / "missing", tmp_path):  # absent, or not a plain file
        with pytest.raises(OSError):
            growth.read_worded(str(bad))
        monkeypatch.setenv(growth.WORD_ENV, str(bad))
        monkeypatch.setattr(growth, "_git", FakeGit(diff=""))
        assert growth.main() == 1


def test_the_git_calls_are_independent_of_the_callers_directory_and_of_git_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    growth = _growth()
    fake = FakeGit()
    monkeypatch.setattr(growth, "_git", fake)
    monkeypatch.delenv(growth.WORD_ENV, raising=False)
    assert growth.main() == growth.NOT_JUDGED == 3
    diff, kept = [call for call in fake.calls if call[0] == "diff"]
    assert kept[kept.index("--") + 1 :] == tuple(f":(top,literal){n}" for n in growth.REQUIRED)
    for flag in ("--no-color", "--text", "--no-ext-diff", "--no-textconv", "--no-renames"):
        assert flag in diff, flag  # without these a git setting can hide every added line
    assert "--unified=0" in diff and any(a.startswith("--diff-algorithm=") for a in diff)
    paths = diff[diff.index("--") + 1 :]
    assert paths == tuple(f":(top,literal){name}" for name in growth.FILES)  # not the cwd's
    seen: list[Any] = []

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        seen.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.undo()
    monkeypatch.setattr(growth.subprocess, "run", fake_run)
    growth._git("status")
    argv, kwargs = seen[0]
    assert argv[:3] == ["git", "-C", growth.ROOT]  # the repository root, whatever the cwd
    assert "-c" in argv and "color.ui=never" in argv  # the settings that change a diff are forced


def _tool_file(tmp_path: Path, content: str, mode: int = 0o600) -> Path:
    word = tmp_path / "word.txt"
    word.write_text("")
    base = tmp_path / "word.txt.base"
    base.write_text(content)
    base.chmod(mode)
    return word


GOOD = f"merge {SHA_HEAD} develop {SHA_DEV}\n"


def test_the_tools_merge_commit_is_recognised_only_through_its_own_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    growth = _growth()
    monkeypatch.setattr(growth, "_git", FakeGit())
    word = _tool_file(tmp_path, GOOD)
    monkeypatch.setenv(growth.WORD_ENV, str(word))
    assert growth._base() == SHA_DEV  # the tool's case: develop's side
    monkeypatch.delenv(growth.WORD_ENV)  # a branch that merged develop into itself: no file, no env
    assert growth._base() == "c" * 40  # the ordinary merge base, never HEAD^1


def test_a_forged_or_mismatching_tool_file_gets_the_ordinary_merge_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    growth = _growth()
    monkeypatch.setattr(growth, "_git", FakeGit())
    forged = tmp_path / "forged.txt"
    forged.write_text("")
    cases = {
        "no file": None,
        "mode 0644": (GOOD, 0o644),
        "head differs": (f"merge {'d' * 40} develop {SHA_DEV}\n", 0o600),
        "develop differs": (f"merge {SHA_HEAD} develop {'d' * 40}\n", 0o600),
        "no final LF": (GOOD.rstrip("\n"), 0o600),
        "a CR": (GOOD.replace("\n", "\r\n"), 0o600),
        "a second line": (GOOD + GOOD, 0o600),
        "upper case": (GOOD.replace("a", "A"), 0o600),
    }
    for name, case in cases.items():
        word = tmp_path / f"{name}.txt".replace(" ", "_")
        word.write_text("")
        if case is not None:
            Path(str(word) + ".base").write_text(case[0], newline="")
            Path(str(word) + ".base").chmod(case[1])
        monkeypatch.setenv(growth.WORD_ENV, str(word))
        assert growth._base() == "c" * 40, name
    link = tmp_path / "link.txt"
    link.write_text("")
    real = tmp_path / "real.base"
    real.write_text(GOOD)
    real.chmod(0o600)
    Path(str(link) + ".base").symlink_to(real)  # a link is no tool file
    monkeypatch.setenv(growth.WORD_ENV, str(link))
    assert growth._base() == "c" * 40


def test_an_unavailable_base_fails_locally_and_is_only_a_note_in_ci_and_every_diff_failure_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    growth = _growth()
    monkeypatch.delenv(growth.WORD_ENV, raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(growth, "_git", FakeGit(merge_base=None))
    assert growth.main() == 1  # locally: always a failure
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    assert growth.main() == 1
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert growth.main() == 0  # CI, base really unavailable: a note
    monkeypatch.setattr(growth, "_git", FakeGit(diff=None))
    assert growth.main() == 1  # CI, base readable, the diff itself failed: a failure
    monkeypatch.setattr(growth, "_git", FakeGit())
    assert (
        growth.main() == 3
    )  # CI with a readable base: checked; no word can be there, so never good


def test_added_lines_without_the_word_file_are_not_judged_and_with_it_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    growth = _growth()
    monkeypatch.setattr(growth, "_git", FakeGit())
    monkeypatch.delenv(growth.WORD_ENV, raising=False)
    assert growth.main() == 3
    said = capsys.readouterr().out
    assert "NOT JUDGED: 2" in said and "+ new group two | why" in said  # never silent
    word = tmp_path / "word.txt"
    word.write_text("new group one | why\n")
    monkeypatch.setenv(growth.WORD_ENV, str(word))
    assert growth.main() == 1  # the word names one of the two
    word.write_text("new group one | why\nnew group two | why\n")
    assert growth.main() == 0
    monkeypatch.delenv(growth.WORD_ENV)
    monkeypatch.setattr(growth, "_git", FakeGit(diff=""))
    assert growth.main() == 0  # an ordinary branch needs no setting


def test_git_runs_without_the_callers_git_variables_and_keeps_its_config_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    growth = _growth()
    for name in (
        "GIT_LITERAL_PATHSPECS",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_CONFIG_COUNT",
        "GIT_EXTERNAL_DIFF",
        "GIT_CONFIG_GLOBAL",
    ):
        monkeypatch.setenv(name, "1")
    monkeypatch.setenv("HOME", "/home/someone")
    seen: list[Any] = []

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        seen.append(kwargs["env"])
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(growth.subprocess, "run", fake_run)
    growth._git("status")
    env = seen[0]
    assert [name for name in env if name.startswith("GIT_") and name != "GIT_PAGER"] == []
    assert env["HOME"] == "/home/someone"  # a global safe.directory keeps working


def test_the_base_is_the_remote_tracking_ref_never_the_short_name() -> None:
    growth = _growth()
    assert growth.BASE_REF == "refs/remotes/origin/develop"
    fake = FakeGit()
    growth_calls = fake
    import contextlib

    with contextlib.ExitStack() as stack:
        mp = stack.enter_context(pytest.MonkeyPatch.context())
        mp.setattr(growth, "_git", growth_calls)
        mp.delenv(growth.WORD_ENV, raising=False)
        growth._base()
    assert ("merge-base", "refs/remotes/origin/develop", "HEAD") in fake.calls


def test_the_ci_note_is_only_for_a_missing_ref_or_history_never_another_git_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    growth = _growth()
    monkeypatch.delenv(growth.WORD_ENV, raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(growth, "_git", FakeGit(ref_missing=True))
    assert growth.main() == 0  # no remote-tracking develop: a note
    monkeypatch.setattr(growth, "_git", FakeGit(merge_base=None))
    assert growth.main() == 0  # no shared history: a note

    def broken(*args: str) -> str:
        raise growth.GitError(128, "fatal: detected dubious ownership in repository")

    monkeypatch.setattr(growth, "_git", broken)
    assert growth.main() == 1  # any other git error fails, in CI too


def test_git_output_and_the_word_file_are_read_without_newline_conversion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    growth = _growth()
    raw = b"@@ -1,0 +1,1 @@\n+\rentry\r\n"  # a pasted CR before and after the entry

    monkeypatch.setattr(
        growth.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=raw, stderr=b""),
    )
    out = growth._git("diff")
    assert out == raw.decode() and "\r" in out  # not turned into LF
    assert growth.added_lines(out) == ["\rentry\r"]  # still an added, non-blank record
    word = tmp_path / "word.txt"
    word.write_bytes(b"one\r\ntwo\n")
    assert growth.read_worded(str(word)) == {"one\r", "two"}  # LF only
