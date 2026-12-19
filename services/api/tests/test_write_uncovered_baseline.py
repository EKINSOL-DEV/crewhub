"""CL-853 B1: the shape of `scripts/write-uncovered-baseline.txt`: a reason per line, no duplicate, sorted, each group named
module::function table operation, and the table one the journal governs (a line for an ungoverned table could never be reached)."""

from pathlib import Path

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


def test_a_product_write_inside_a_test_opened_tx_fails_without_its_baseline_line() -> None:
    """The bite of the one rule: a product function writing a governed table inside a transaction a TEST opened is
    judged by its own group. Without its line in the baseline strict mode FAILS the test; a test's own raw SQL
    (no product frame) is not a group (it is only counted in the run's summary)."""
    import pytest

    from conftest import wj_unknown
    from crewhub_loops.domain import write_journal as wj
    from crewhub_loops.domain.tickets import create_ticket_in_tx
    from crewhub_loops.domain.tx import write_tx
    from test_write_journal import world

    db, _ = world()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(wj, "_strict_forced", [True])
        wj.strict_take()
        with write_tx(db, None) as tx:  # opened by this test
            create_ticket_in_tx(tx, actor_id="nick", project="demo", title="a product write")
            tx.execute("UPDATE tickets SET title = 'raw' WHERE title = 'a product write'")
        rows = wj.strict_take()
    assert wj_unknown(rows, {}) == [
        "test-entry:domain/tickets.py::create_ticket_in_tx > domain/tickets.py::create_ticket_in_tx"
        " tickets insert"
    ]
    assert any(site == "" for _t, _o, _b, site in rows)  # the raw UPDATE: counted, not a group
    assert (
        wj_unknown(rows, {key: "x" for key in wj_unknown(rows, {})}) == []
    )  # the line would pass it
