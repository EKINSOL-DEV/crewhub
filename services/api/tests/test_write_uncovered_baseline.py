"""CL-853 B1: the shape of `scripts/write-uncovered-baseline.txt`: a reason per line, no duplicate, sorted, each group named
module::function table operation, and the table one the journal governs (a line for an ungoverned table could never be reached)."""

import collections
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


def _run_fixture(rows: list, off: tuple = (), mode: str = "full") -> None:
    """Runs the REAL autouse fixture `_strict_write_journal` around a window that holds `rows`
    (the session's own logs and counters are set aside for it): returns, or raises its failure."""
    import conftest
    from crewhub_loops.domain import write_journal as wj

    request = SimpleNamespace(
        config=SimpleNamespace(getini=lambda _name: mode),
        node=SimpleNamespace(nodeid="tests/test_x.py::test_y"),
    )
    gen = conftest._strict_write_journal.__wrapped__(request)  # type: ignore[attr-defined]
    next(gen)
    wj._strict_log.extend(rows)
    wj._strict_off.extend(off)
    try:
        next(gen)
    except StopIteration:
        return


@pytest.fixture
def judged(strict_isolated: None, monkeypatch: pytest.MonkeyPatch) -> None:
    import conftest

    monkeypatch.setattr(conftest, "_wj_seen", set())
    monkeypatch.setattr(conftest, "_wj_raw", collections.Counter())


def test_the_fixture_fails_a_test_whose_window_holds_a_group_the_baseline_does_not_list(
    judged: None,
) -> None:
    with pytest.raises(pytest.fail.Exception, match="domain/zz.py::open > domain/zz.py::write"):
        _run_fixture([UNKNOWN])


def test_the_fixture_passes_a_test_whose_window_holds_only_raw_sql_and_counts_it(
    judged: None,
) -> None:
    import conftest

    _run_fixture([RAW, RAW])
    assert conftest._wj_raw == {"tests/test_x.py": 2}  # the summary line shows it, no group


def test_the_fixture_fails_a_write_transaction_run_while_the_journal_was_off(judged: None) -> None:
    with pytest.raises(pytest.fail.Exception, match="not watching"):
        _run_fixture([], off=("dead",))


def _session(mode: str = "full", keyword: str = "") -> Any:
    return SimpleNamespace(
        config=SimpleNamespace(
            getini=lambda _name: mode, option=SimpleNamespace(keyword=keyword, markexpr="")
        ),
        exitstatus=0,
    )


@pytest.fixture
def finishing(strict_isolated: None, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The controller's state, set aside and complete: every baseline group seen, one worker."""
    import conftest

    monkeypatch.setattr(conftest, "_wj_seen", set(wj_baseline()))
    for name in ("_wj_seen_by_workers", "_wj_raw_by_workers"):
        monkeypatch.setattr(conftest, name, type(getattr(conftest, name))())
    for name in ("_wj_late", "_wj_late_by_workers", "_wj_worker_errors"):
        monkeypatch.setattr(conftest, name, [])
    monkeypatch.setattr(conftest, "_wj_workers", {"started": 1, "reported": 1})
    monkeypatch.setattr(conftest, "_wj_deselected", [0])
    return conftest


def test_a_complete_full_run_passes(finishing: Any) -> None:
    session = _session()
    finishing._wj_finish(session)
    assert session.exitstatus == 0


def test_a_stale_baseline_line_fails_the_run(finishing: Any) -> None:
    finishing._wj_seen.discard(next(iter(finishing._wj_seen)))
    session = _session()
    finishing._wj_finish(session)
    assert session.exitstatus == 1


def test_a_seen_group_that_is_not_in_the_baseline_fails_the_run_even_if_a_test_xfailed(
    finishing: Any,
) -> None:
    finishing._wj_seen.add("domain/zz.py::open > domain/zz.py::write tickets update")
    session = _session()
    finishing._wj_finish(session)
    assert session.exitstatus == 1


def test_a_write_outside_every_tests_window_is_judged_at_the_end_of_the_session(
    finishing: Any,
) -> None:
    from crewhub_loops.domain import write_journal as wj

    wj._strict_log.append(UNKNOWN)  # a module fixture's, an app shutdown's: no test window
    session = _session()
    finishing._wj_finish(session)
    assert session.exitstatus == 1


def test_a_worker_that_sent_no_report_or_a_narrowed_collection_fails_a_full_run(
    finishing: Any,
) -> None:
    finishing._wj_workers["reported"] = 0
    session = _session()
    finishing._wj_finish(session)
    assert session.exitstatus == 1
    finishing._wj_workers["reported"] = 1
    narrowed = _session(keyword="some_test")
    finishing._wj_finish(narrowed)
    assert narrowed.exitstatus == 1
    targeted = _session(mode="1")  # a targeted run judges but proves nothing about the whole set
    finishing._wj_seen.clear()
    finishing._wj_finish(targeted)
    assert targeted.exitstatus == 0


def test_the_baseline_is_read_from_its_two_fixed_paths_only() -> None:
    import conftest

    root = Path(__file__).resolve().parents[3] / "scripts"
    assert conftest._WJ_BASELINE == root / "write-uncovered-baseline.txt"
    assert (root / "write-pending-baseline.txt").is_file()
    assert "check_baseline_growth.py" in (root / "check.sh").read_text(encoding="utf-8")
    for name in _growth().FILES:  # the growth check watches exactly these paths, each a real file
        assert (root.parent / name).is_file(), name


def test_the_off_tests_list_has_a_reason_per_line_and_every_test_exists() -> None:
    from conftest import wj_off_tests

    here = Path(__file__).resolve().parent
    for test_id, reason in wj_off_tests().items():
        assert reason, test_id
        path, _, name = test_id.partition("::")
        assert f"def {name.split('[')[0]}(" in (here.parent / path).read_text("utf-8"), test_id


def test_a_product_write_inside_a_test_opened_tx_is_judged_by_its_own_group(
    strict_isolated: None,
) -> None:
    """The bite of the one rule: a product function writing a governed table inside a transaction a
    TEST opened is judged by its own group (`test-entry:... > issuer`), so without its line in the
    baseline the fixture fails the test; a test's own raw SQL is no group."""
    from conftest import wj_unknown
    from crewhub_loops.domain import write_journal as wj
    from crewhub_loops.domain.tickets import create_ticket_in_tx
    from crewhub_loops.domain.tx import write_tx
    from test_write_journal import world

    db, _ = world()
    with write_tx(db, None) as tx:  # opened by this test
        create_ticket_in_tx(tx, actor_id="nick", project="demo", title="a product write")
        tx.execute("UPDATE tickets SET title = 'raw' WHERE title = 'a product write'")
    rows = wj.strict_take()
    assert wj_unknown(rows, {}) == [
        "test-entry:domain/tickets.py::create_ticket_in_tx > domain/tickets.py::create_ticket_in_tx"
        " tickets insert"
    ]
    assert any(site == "" for _t, _o, _b, site in rows)  # the raw UPDATE: counted, not a group


def _growth() -> Any:
    import importlib.util

    path = Path(__file__).resolve().parents[3] / "scripts" / "check_baseline_growth.py"
    spec = importlib.util.spec_from_file_location("check_baseline_growth", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DIFF = (
    "diff --git a/scripts/write-uncovered-baseline.txt b/scripts/write-uncovered-baseline.txt\n"
    "--- a/scripts/write-uncovered-baseline.txt\n+++ b/scripts/write-uncovered-baseline.txt\n"
    "@@ -3,1 +3,0 @@\n-removed line\n@@ -9,0 +9,3 @@\n+new group one | why\n+   \n+new group two | why\n"
)


def test_an_added_baseline_line_is_refused_unless_the_word_names_it_literally() -> None:
    growth = _growth()
    added = growth.added_lines(DIFF)
    assert added == ["new group one | why", "new group two | why"]  # blank and removed: nothing
    assert growth.refused(added, None) == added  # no trailer, no marker: every added line
    assert growth.refused(added, {"new group one | why"}) == ["new group two | why"]
    assert growth.refused(added, set(added)) == []


def test_the_growth_check_reads_only_the_fixed_baseline_paths_and_a_bad_word_file_fails(
    tmp_path: Path,
) -> None:
    growth = _growth()
    assert growth.FILES[:2] == (
        "scripts/write-uncovered-baseline.txt",
        "scripts/write-pending-baseline.txt",
    )
    for bad in (tmp_path / "missing", tmp_path):  # absent, or not a plain file
        with pytest.raises(OSError):
            growth.read_worded(str(bad))


def test_an_unreadable_base_fails_locally_and_is_only_a_note_in_ci_and_a_readable_base_is_checked_in_ci(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    growth = _growth()

    def unreadable(*_args: str) -> str:
        raise RuntimeError("no base")

    monkeypatch.setattr(growth, "_git", unreadable)
    monkeypatch.delenv(growth.WORD_ENV, raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert growth.main() == 1  # locally: always a failure
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    assert growth.main() == 1
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert growth.main() == 0  # CI, base really unreadable: a note
    monkeypatch.setattr(growth, "_git", lambda *a: DIFF if a[0] == "diff" else "abc123")
    assert growth.main() == 1  # CI with a readable base: checked, and the added lines fail
