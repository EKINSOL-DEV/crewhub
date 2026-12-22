"""Replay a synthetic publication through the shipped SDK 2 entry without activating plugins."""

import sqlite3
import sys
from contextlib import closing
from datetime import timedelta

import pytest

import test_release_report_candidate as candidate
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import reports
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain.feature_enablement import ReaderContext
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.report_input import ReportSample
from crewhub_loops.domain.tx import Tx, dumps
from crewhub_loops.domain.watchdog_shadow import compare
from crewhub_loops.hooks import Dispatcher, dispatch
from crewhub_loops.hooks.dispatch import Targeted
from crewhub_loops.hooks.nudge_views import ReleaseReportComposition, ReleaseReportFacts
from crewhub_loops.plugins import bundled, hook_load, loader, loader_state
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.timeutil import parse_iso
from test_bundled_builtins import removal
from test_hooks_loading import bare
from test_release_report_candidate import FEATURE, HOOK, PACKAGE
from test_report_system import _published_release, _report_after
from world_db import migrated

db = candidate.db


def committed_facts(
    db: Database, release: str, *, keys_only: bool = False, retry: bool = False
) -> reports.Publication:
    """Keep the one snapshot the writer saw, including when its first savepoint rolled back."""
    read_facts = reports.publication_facts
    captured: list[reports.Publication | None] = []

    def capture(tx: Tx, release_id: str) -> reports.Publication | None:
        facts = read_facts(tx, release_id)
        captured.append(facts)
        return facts

    with pytest.MonkeyPatch.context() as scoped:
        scoped.setattr(reports, "publication_facts", capture)
        if keys_only:
            attempts = candidate.refuse_full_text_once(scoped, after_write=True)
        if retry:
            assert reports.retry_due_release_report(db, None)
        else:
            _report_after(db, release)
        if keys_only:
            assert len(attempts) == 2
    (publication,) = captured
    assert publication is not None and publication.release_id == release
    assert reports.publication_facts(db, release) is None
    return publication


def replay(db: Database, publication: reports.Publication | ReportSample) -> Targeted:
    """Use discovery's verdict and the loader's source-only imports for this package alone."""
    facts = ReleaseReportFacts(
        label=publication.label,
        day=publication.day,
        count=publication.count,
        members=publication.members,
    )
    read = bundled.read_removals(db)
    removed = (read or {}).keys()
    found = loader.discover_plugins(PACKAGE.parent, removed)
    packages = [(path, m) for path, m in found if m.id == FEATURE]
    name = loader_state.builtin_package(FEATURE)
    names = (name, f"{name}.compose")
    with pytest.MonkeyPatch.context() as scoped:
        # A previous startup may have left these modules and a finder in the test process.
        scoped.setattr(sys, "meta_path", [f for f in sys.meta_path if f is not loader._FINDER])
        scoped.setattr(loader, "_FINDER", loader._PackageSourceOnly())
        scoped.setattr(sys, "path", list(sys.path))
        scoped.setattr(sys, "path_importer_cache", sys.path_importer_cache.copy())
        scoped.setattr(dispatch, "_targeted_logged", set())
        for module in names:
            scoped.delitem(sys.modules, module, raising=False)
        loader._serve_bundled_from_source(found)
        try:
            prepared = hook_load.prepare(
                manifests=[m for _, m in packages],
                sdk1_contexts={},
                sdk2=packages,
                make_context=bare,
                load_module=loader._load_module,
                isolated=found.genuine,
                absent=removed,
                decisions_open=read is not None,
            )
            if FEATURE in removed:
                assert FEATURE in prepared.graph.absent
                assert not any(module in sys.modules for module in names)
            else:
                assert all(isinstance(sys.modules[m].__loader__, loader._SourceOnly) for m in names)
            reader = ReaderContext(db, FeatureStateStore(), prepared.graph)
            with Dispatcher(prepared.registry).session(reader) as session:
                result = session.run_targeted(
                    HOOK, FEATURE, project_id=publication.project_id, facts=facts
                )
            assert not session.alive
            return result
        finally:
            for module in names:
                sys.modules.pop(module, None)
            assert not list(PACKAGE.rglob("*.pyc"))


@pytest.mark.parametrize("count", [49, 52])
@pytest.mark.parametrize("keys_only", [False, True])
def test_loaded_decision_matches_the_committed_attempt_without_writing(
    db: Database, count: int, keys_only: bool
) -> None:
    release = _published_release(db, 1, "1.2.3", [f"Part {i}" for i in range(count)])
    publication = committed_facts(db, release, keys_only=keys_only)
    assert_loaded_report(db, publication, count, keys_only=keys_only)


def assert_loaded_report(
    db: Database, publication: reports.Publication | ReportSample, count: int, *, keys_only: bool
) -> None:
    before = db.query_one("SELECT total_changes()")
    answer = replay(db, publication)
    assert answer.status == "ok" and type(answer.value) is ReleaseReportComposition
    assert len(answer.value.bullets) == min(count, 50)
    assert answer.value.lines[1:] == (("And 2 more.",) if count == 52 else ())

    # Compare only the branch the real writer committed. Never choose by which one matches.
    def payload(value: object) -> tuple[str, str, str, str]:
        assert type(value) is ReleaseReportComposition
        items = value.keys_only if keys_only else value.bullets
        body, text = reports.facts_body(list(value.lines), list(items))
        return value.title, value.summary, dumps(body), text

    (saved,) = db.query("SELECT title, summary, body_json, body_text FROM reports")
    outcome, digest = compare(tuple(saved), answer, payload)
    assert outcome == "equal"
    kind = "keys_only" if keys_only else "full"
    with closing(Database(":memory:")) as ledger:
        migrated(ledger)
        boot = ev.start_boot(ledger, owner=FEATURE)
        result = ev.Result(FEATURE, HOOK, kind, outcome, digest)
        ev.record_batch(ledger, boot, [result], owner=FEATURE, stop=True)
        (row,) = ledger.query("SELECT feature_id, hook, kind, outcome, count FROM builtin_shadow")
        assert tuple(row) == (FEATURE, HOOK, kind, "equal", 1)
        assert not ledger.query("SELECT id FROM builtin_shadow_cases")
    assert not db.query("SELECT boot_id FROM builtin_shadow_boots")
    assert db.query_one("SELECT total_changes()") == before


@pytest.mark.parametrize("removed", [False, True])
def test_a_removed_package_or_unreadable_removals_cannot_supply_a_decision(
    db: Database, removed: bool
) -> None:
    release = _published_release(db, 1, "1.2.3", ["First"])
    publication = committed_facts(db, release)
    if removed:
        with db.write() as conn:
            removal(conn, "r1", FEATURE, 1)
    before = db.query_one("SELECT total_changes()")
    if removed:
        assert replay(db, publication) == Targeted("missing", reason="absent")
    else:

        def block_removals(op: int, table: str, *_: object) -> int:
            if op == sqlite3.SQLITE_READ and table == "bundled_removals":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        with db.authorizing(block_removals), pytest.raises(PluginError) as refused:
            replay(db, publication)
        assert (refused.value.reason, refused.value.plugin) == ("hooks_invalid", FEATURE)
    assert db.query_one("SELECT total_changes()") == before


@pytest.mark.parametrize("keys_only", [False, True])
def test_loaded_decision_matches_recovery_after_edits_and_late_smoke_labels(
    db: Database, monkeypatch: pytest.MonkeyPatch, keys_only: bool
) -> None:
    release = _published_release(db, 1, "1.2.3", [f"Part {i}" for i in range(52)])
    clock = parse_iso(candidate.STAMP)
    monkeypatch.setattr(reports, "utcnow", lambda: clock)
    with db.write() as conn:
        conn.execute(
            "UPDATE releases SET published_at = ?, version = ?, title = ? WHERE id = ?",
            (candidate.STAMP, None if keys_only else "1.2.3", "Original " + "a1" * 20, release),
        )
        # The only non-smoke ticket is outside the first fifty shown in a report.
        conn.execute(
            "INSERT INTO ticket_labels (ticket_id, label_id)"
            " SELECT ticket_id, 'lb_smoke' FROM release_tickets WHERE release_id = ? AND position < 52",
            (release,),
        )
    with monkeypatch.context() as scoped:
        scoped.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
        _report_after(db, release)
    assert not db.query("SELECT id FROM reports")
    with db.write() as conn:
        conn.execute(
            "UPDATE releases SET version = '2.0.0', title = 'Edited' WHERE id = ?", (release,)
        )
        conn.execute(
            "INSERT INTO ticket_labels (ticket_id, label_id)"
            " SELECT ticket_id, 'lb_smoke' FROM release_tickets WHERE release_id = ? AND position = 52",
            (release,),
        )
    clock += timedelta(minutes=1)
    publication = committed_facts(db, release, keys_only=keys_only, retry=True)
    assert publication.label == ("Original [redacted]" if keys_only else "1.2.3")
    assert publication.day == "2026-03-01" and publication.count == 52
    assert_loaded_report(db, publication, 52, keys_only=keys_only)
    assert not reports.retry_due_release_report(db, None)


def test_removing_smoke_labels_cannot_turn_an_omission_into_pending_work(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = _published_release(db, 1, "1.2.3", ["Smoke test"])
    clock = parse_iso(candidate.STAMP)
    monkeypatch.setattr(reports, "utcnow", lambda: clock)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO ticket_labels (ticket_id, label_id)"
            " SELECT ticket_id, 'lb_smoke' FROM release_tickets WHERE release_id = ?",
            (release,),
        )
    with monkeypatch.context() as scoped:
        scoped.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 0)
        _report_after(db, release)
    with db.write() as conn:
        assert conn.execute("DELETE FROM ticket_labels WHERE label_id = 'lb_smoke'").rowcount == 1
    clock += timedelta(days=1)
    assert not reports.retry_due_release_report(db, None)
    assert not db.query("SELECT id FROM reports")
    assert not db.query("SELECT seq FROM events WHERE type = 'report.created'")
