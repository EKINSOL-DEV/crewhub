"""Compare the dormant composer with the report written for a synthetic published release."""

import ast
import importlib.util
import json
import logging
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import release_actions, report_archive, reports
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain.feature_enablement import ReaderContext
from crewhub_loops.domain.feature_states import FeatureState, FeatureStateStore
from crewhub_loops.domain.features import RELEASES
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.domain.watchdog_shadow import compare, digest
from crewhub_loops.hooks import Dispatcher, Registration, Registry, dispatch
from crewhub_loops.hooks.dispatch import Targeted
from crewhub_loops.hooks.errors import HookError
from crewhub_loops.hooks.nudge_views import ReleaseReportComposition, ReleaseReportFacts
from crewhub_loops.hooks.specs import SPECS
from crewhub_loops.plugins import bundled, fit, hook_load, loader
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.hook_context import HookCollector
from crewhub_loops.plugins.source_scan import internal_references
from test_hooks_loading import bare
from test_park_kept_every_writer import draft_release, world
from test_report_system import _published_release, _report_after, _world
from world_db import migrated

STAMP = "2026-03-01T23:59:59.999Z"
FEATURE = "release-report"
HOOK = "compose_release_report"
PACKAGE = Path(__file__).resolve().parents[3] / "plugins" / FEATURE
# The package previously exercised offline, now checked against the generated inventory too.
PACKAGE_SHA256 = "68cbe32a4590f24f083fc1474834594ecbbf15ae8bb61b789498395906950229"


@dataclass(frozen=True, slots=True)
class OnlyHooks:
    hooks: HookCollector


def package_entry() -> ModuleType:
    """Check the entire package before loading either source. Both module names are local
    to this import. The source loader never reads or writes bytecode."""
    manifest = loader.read_manifest(PACKAGE)
    assert manifest.id == FEATURE and manifest.sdk == 2
    names = {p.name for p in PACKAGE.iterdir()} - {bundled.FINDER_FILE}
    assert names == {"plugin.json", "plugin.py", "compose.py"}
    assert bundled.inventory(PACKAGE.parent)[FEATURE]["package_sha256"] == PACKAGE_SHA256
    assert bundled.package_sha256(PACKAGE) == PACKAGE_SHA256

    def load(name: str, file: str) -> ModuleType:
        source = loader._SourceOnly(name, str(PACKAGE / file))
        spec = importlib.util.spec_from_loader(name, source, is_package=file == "plugin.py")
        assert spec is not None
        module = importlib.util.module_from_spec(spec)
        scoped.setitem(sys.modules, name, module)
        source.exec_module(module)
        return module

    with pytest.MonkeyPatch.context() as scoped:
        load("_test_release_report.compose", "compose.py")
        return load("_test_release_report", "plugin.py")


def registration(entry: ModuleType) -> Registration:
    """The parity tests grant the package only the hook collector."""
    ctx = OnlyHooks(HookCollector(FEATURE))
    returned = entry.register(ctx)
    assert returned is None
    (implementation,) = ctx.hooks.close()
    return Registration(FEATURE, (implementation,))


def test_the_package_requires_an_api_that_admits_the_report_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2.4 declared the hook and views. The package could first register it in 2.5.
    monkeypatch.setattr(loader, "HOOK_API_VERSION", "2.4.0")
    with pytest.raises(PluginError) as refused:
        loader.read_manifest(PACKAGE)
    assert (refused.value.reason, refused.value.plugin) == ("invalid_manifest", FEATURE)
    monkeypatch.setattr(loader, "HOOK_API_VERSION", "2.5.0")
    assert loader.read_manifest(PACKAGE).id == FEATURE


def test_the_package_only_contributes_the_report_decision():
    manifest = loader.read_manifest(PACKAGE)
    assert manifest.requires.hooks == ">=2.5.0 <3.0.0"
    assert manifest.requires.features == {"releases": ">=1.0.0 <2.0.0"}
    assert not (manifest.commands or manifest.host_tasks or manifest.installation_wide)
    assert not (manifest.hosts or manifest.secrets)
    assert not (manifest.contributes.project_tabs or manifest.contributes.ticket_cards)
    source = (PACKAGE / "plugin.py").read_text()
    assert not internal_references(source)
    assert {
        ast.unparse(node)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import | ast.ImportFrom)
    } == {
        "from typing import Any",
        "from crewhub_loops.hooks import hookimpl",
        "from crewhub_loops.hooks.nudge_views import ReleaseReportComposition, ReleaseReportFacts",
        "from .compose import compose",
    }
    helper = ast.parse((PACKAGE / "compose.py").read_bytes())
    assert [
        ast.unparse(node)
        for node in ast.walk(helper)
        if isinstance(node, ast.Import | ast.ImportFrom)
    ] == ["from dataclasses import dataclass"]
    table = Registry(SPECS).publish([registration(package_entry())])
    assert set(table.impls) == {HOOK}
    (impl,) = table.impls[HOOK]
    assert impl.feature_id == FEATURE and impl.params == {"facts"}
    assert not (impl.core or impl.wrapper)
    assert not list(PACKAGE.rglob("*.pyc"))
    assert "_test_release_report" not in sys.modules
    assert "_test_release_report.compose" not in sys.modules


def test_the_program_package_alone_is_genuine_and_collection_defaults_to_closed(
    monkeypatch: pytest.MonkeyPatch,
):
    manifest = loader.read_manifest(PACKAGE)
    assert FEATURE in bundled.SHIPPED_BUNDLED and not bundled.ENFORCED_BUNDLED
    assert bundled.is_bundled(PACKAGE, manifest)
    with monkeypatch.context() as override:
        override.setattr(bundled, "program_plugins_dir", lambda: PACKAGE.parent / "other")
        found = loader.discover_plugins(PACKAGE.parent, {"automations"})
        left = loader.leave_out(found, ())  # not our own folder, so not the genuine package
    assert (FEATURE, "reserved_id") in [(p.id, p.reason) for p in left]
    assert FEATURE not in {m.id for _, m in found}
    ctx = bare(manifest)
    with pytest.raises(PluginError, match="compose_release_report is not open") as closed:
        hook_load.collect(manifest, package_entry(), ctx, rank=0)
    assert (closed.value.reason, closed.value.plugin) == ("hooks_invalid", FEATURE)
    assert not ctx.timers and not ctx.router.routes


@pytest.mark.parametrize("file", ["plugin.json", "plugin.py", "compose.py"])
def test_changed_package_is_refused_at_discovery_and_again_before_import(
    file: str, monkeypatch: pytest.MonkeyPatch
):
    manifest = loader.read_manifest(PACKAGE)
    assert bundled.is_bundled(PACKAGE, manifest)
    read = Path.read_bytes

    def changed(path: Path) -> bytes:
        return read(path) + (b" " if path == PACKAGE / file else b"")

    monkeypatch.setattr(Path, "read_bytes", changed)
    found = loader.discover_plugins(PACKAGE.parent)
    assert [(p.id, p.reason) for p in loader.leave_out(found, ())] == [(FEATURE, "reserved_id")]
    with pytest.raises(PluginError) as late:
        loader._load_module(manifest, PACKAGE)
    assert (late.value.reason, late.value.plugin) == ("bundled_changed", FEATURE)


@pytest.mark.parametrize("kept", ["release", "release-report-extra"])
def test_report_table_prefix_conflicts_stop_before_loading(kept: str):
    with pytest.raises(PluginError) as present:
        loader._refuse_overlap([FEATURE, kept])
    assert present.value.reason == "prefix_overlap"
    with pytest.raises(PluginError) as recorded:
        fit.refuse_recorded_overlap([FEATURE], [kept])
    assert (recorded.value.reason, recorded.value.plugin) == ("prefix_overlap", FEATURE)
    fit.refuse_recorded_overlap([FEATURE], ["release-reports"])


def test_the_report_package_applies_no_migration_and_writes_no_schema_row(db: Database):
    manifest = loader.read_manifest(PACKAGE)
    before = db.query_one("SELECT total_changes()")
    installed, previous = loader._migrate(SimpleNamespace(db=db), manifest, PACKAGE)
    assert previous == installed.version_applied == 0
    assert db.query_one("SELECT total_changes()") == before
    assert db.query_one("SELECT 1 FROM plugin_schema WHERE plugin_id = ?", (FEATURE,)) is None


def test_a_removed_report_is_not_read_and_a_missing_package_does_not_enforce(
    monkeypatch: pytest.MonkeyPatch,
):
    read = loader._read_checked

    def guarded(folder: Path):
        assert folder != PACKAGE
        return read(folder)

    monkeypatch.setattr(loader, "_read_checked", guarded)
    found = loader.discover_plugins(PACKAGE.parent, {FEATURE})
    assert found.genuine == bundled.SHIPPED_BUNDLED - {FEATURE}
    assert FEATURE not in {m.id for _, m in found}
    bundled.require_present(found.genuine, ())
    removed = bundled.Removal(FEATURE, "admin", STAMP, "removed", 1)
    states = bundled.builtin_states(found.genuine, {FEATURE: removed}, {})
    assert [(b.id, b.state) for b in states] == [
        (name, "removed" if name == FEATURE else "ok") for name in sorted(bundled.SHIPPED_BUNDLED)
    ]


def prepare_report(db: Database) -> hook_load.Prepared:
    removed = bundled.read_removals(db)
    assert removed == {}
    found = loader.discover_plugins(PACKAGE.parent, removed)
    manifest = next(m for _, m in found if m.id == FEATURE)
    return hook_load.prepare(
        manifests=[manifest],
        sdk2=[(PACKAGE, manifest)],
        make_context=bare,
        load_module=lambda *_: package_entry(),
        isolated=found.genuine,
        decisions_open=removed is not None,
    )


@pytest.mark.parametrize("enabled", [set(), {FEATURE}, {RELEASES}, {FEATURE, RELEASES}])
def test_only_the_targeted_project_read_can_compose_and_both_switches_must_be_on(
    db: Database, monkeypatch: pytest.MonkeyPatch, enabled: set[str]
):
    monkeypatch.setattr(dispatch, "_targeted_logged", set())
    before = db.query_one("SELECT total_changes()")
    prepared = prepare_report(db)
    store = FeatureStateStore()
    switches = {name: FeatureState(True, 1, "lead", STAMP) for name in enabled}
    monkeypatch.setattr(store, "read", lambda *_: switches)
    unit = ReaderContext(db, store, prepared.graph)
    facts = ReleaseReportFacts(label="1.2.3", day=STAMP[:10], count=0, members=())
    with Dispatcher(prepared.registry).session(unit) as session:
        got = session.run_targeted(HOOK, FEATURE, project_id="demo", facts=facts)
        if enabled == {FEATURE, RELEASES}:
            assert got.status == "ok" and type(got.value) is ReleaseReportComposition
            assert got.value.title == "Release 1.2.3"
        else:
            assert got == Targeted("missing", reason="not_enabled")
        assert session.run_targeted(HOOK, FEATURE, facts=facts).reason == "bad_arguments"
        assert (
            session.run_targeted(HOOK, "watchdog-nudge", project_id="demo", facts=facts).reason
            == "not_open"
        )
        with pytest.raises(HookError, match="only through run_targeted"):
            session.call(HOOK, project_id="demo", facts=facts)
    assert db.query_one("SELECT total_changes()") == before


@pytest.fixture
def db() -> Iterator[Database]:
    database = _world()
    try:
        with database.write() as conn:
            conn.execute(
                "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by)"
                " SELECT id, ?, 'true', 1, ?, 'lead' FROM projects WHERE slug = 'demo'",
                (RELEASES, STAMP),
            )
        yield database
    finally:
        database.close()


def dispatch_report(db: Database, release_id: str) -> Targeted:
    """Core's facts boundary. No release row, raw titles or write context leave it."""
    before = db.query_one("SELECT total_changes()")
    release = db.query_one(
        "SELECT project_id, version, title, number, published_at FROM releases WHERE id = ?",
        (release_id,),
    )
    assert release is not None
    label = release["version"] or release["title"] or f"#{release['number']}"
    members = db.query(
        "SELECT key, title FROM release_tickets WHERE release_id = ? ORDER BY position",
        (release_id,),
    )
    facts = ReleaseReportFacts(
        label=reports.copied(label, 80),
        day=release["published_at"][:10],
        count=len(members),
        members=tuple(
            (reports.plain(row["key"], 40), reports.copied(row["title"], 120))
            for row in members[: reports.FACTS_SHOWN]
        ),
    )
    entry = package_entry()
    result = entry.compose(
        label=facts.label, day=facts.day, count=facts.count, members=facts.members
    )
    # The bounded preview must preserve the candidate's independent truncation behavior.
    assert result == entry.compose(
        label=reports.copied(label, 10_000),
        day=release["published_at"][:10],
        count=len(members),
        members=tuple(
            (reports.plain(row["key"], 10_000), reports.copied(row["title"], 10_000))
            for row in members[: reports.FACTS_SHOWN]
        ),
    )
    answer = registration(entry).impls[0](facts=facts)
    assert type(answer) is ReleaseReportComposition
    assert answer == ReleaseReportComposition(
        title=result.title,
        summary=result.summary,
        lines=result.lines,
        bullets=result.bullets,
        keys_only=result.keys_only,
    )
    prepared = prepare_report(db)
    unit = ReaderContext(db, FeatureStateStore(), prepared.graph)
    with Dispatcher(prepared.registry).session(unit) as session:
        got = session.run_targeted(HOOK, FEATURE, project_id=release["project_id"], facts=facts)
    assert got == Targeted("ok", answer)
    assert db.query_one("SELECT total_changes()") == before
    return got


def candidate(db: Database, release_id: str) -> ReleaseReportComposition:
    value = dispatch_report(db, release_id).value
    assert type(value) is ReleaseReportComposition
    return value


def matches_saved(
    db: Database, release_id: str, report: ReleaseReportComposition, bullets: tuple[str, ...]
) -> None:
    (saved,) = db.query("SELECT * FROM reports")
    assert (saved["source"], saved["source_ref"], saved["author_id"]) == (
        "release",
        release_id,
        "system",
    )
    assert (saved["title"], saved["summary"]) == (report.title, report.summary)
    body, _ = reports.facts_body(list(report.lines), list(bullets))
    assert saved["body_json"] == dumps(body)
    assert saved["body_text"] == "\n".join((*report.lines, *bullets))
    (event,) = db.query("SELECT payload FROM events WHERE type = 'report.created'")
    (audit,) = db.query("SELECT target_id FROM audit_entries WHERE action = 'report.create'")
    assert json.loads(event["payload"])["reportId"] == audit["target_id"] == saved["id"]


@pytest.mark.parametrize("count", [0, 1, 2, 50, 51])
def test_the_composer_matches_one_stored_report_across_the_list_boundary(db: Database, count: int):
    titles = [f"Part {count - i}" for i in range(count)]
    release = _published_release(db, 1, "1.2.3", titles)
    with db.write() as conn:
        conn.execute("UPDATE releases SET published_at = ? WHERE id = ?", (STAMP, release))
    copy = candidate(db, release)
    assert (
        copy.lines[0]
        == f"Release 1.2.3 was published on 2026-03-01 (UTC) with {count} ticket{'' if count == 1 else 's'}."
    )
    assert len(copy.bullets) == min(count, 50)
    assert copy.lines[1:] == (("And 1 more.",) if count == 51 else ())
    _report_after(db, release)
    _report_after(db, release)
    matches_saved(db, release, copy, copy.bullets)


def test_the_composer_keeps_text_literal_and_truncates_after_substitution(db: Database):
    repeated = "a1" * 20
    title = "A" * 65 + " " + repeated + " long label"
    member = "Fix\nline\u202e <b>literal</b> " + repeated + " " + "x" * 120
    release = _published_release(db, 1, "1.2.3", [member, member])
    with db.write() as conn:
        conn.execute("UPDATE releases SET version = NULL, title = ? WHERE id = ?", (title, release))
        conn.execute(
            "UPDATE release_tickets SET key = ? WHERE release_id = ? AND position = 2",
            ("K" * 41, release),
        )
    copy = candidate(db, release)
    assert copy.title == "Release " + "A" * 65 + " [redacted] lon"
    assert copy.bullets[0].startswith("DM-11 Fix line <b>literal</b> [redacted] ")
    assert len(copy.bullets[0]) == len("DM-11 ") + 120
    assert copy.keys_only == ("DM-11", "K" * 40)
    _report_after(db, release)
    matches_saved(db, release, copy, copy.bullets)


def test_the_saved_title_is_trimmed_when_cleaning_removes_the_entire_label(db: Database):
    release = _published_release(db, 1, "1.2.3", ["First"])
    with db.write() as conn:
        conn.execute(
            "UPDATE releases SET version = NULL, title = ? WHERE id = ?", (" \u202e ", release)
        )
    copy = candidate(db, release)
    assert copy.title == "Release"
    _report_after(db, release)
    matches_saved(db, release, copy, copy.bullets)


def refuse_full_text_once(
    monkeypatch: pytest.MonkeyPatch, *, after_write: bool = False
) -> list[str]:
    create = reports.create_report_in_tx
    attempts: list[str] = []

    def refuse_titles_once(*args, **kwargs):
        attempts.append(kwargs["body_text"])
        if len(attempts) == 1:
            if after_write:
                create(*args, **kwargs)
            raise ApiError("validation_error", detail={"reason": "key_like"})
        return create(*args, **kwargs)

    monkeypatch.setattr(reports, "create_report_in_tx", refuse_titles_once)
    return attempts


@pytest.mark.parametrize("after_write", [False, True])
def test_the_keys_only_retry_matches_the_real_writer(
    db: Database, monkeypatch: pytest.MonkeyPatch, after_write: bool
):
    release = _published_release(db, 1, "1.2.3", ["First", "Second"])
    copy = candidate(db, release)
    attempts = refuse_full_text_once(monkeypatch, after_write=after_write)
    _report_after(db, release)
    matches_saved(db, release, copy, copy.keys_only)
    _report_after(db, release)
    assert attempts == [
        "\n".join((*copy.lines, *items)) for items in (copy.bullets, copy.keys_only)
    ]
    matches_saved(db, release, copy, copy.keys_only)


@pytest.mark.parametrize("state", ["saved", "archived", "deleted"])
def test_a_saved_report_never_reaches_the_writer_again(db: Database, state: str):
    release = _published_release(db, 1, "1.2.3", ["First"])
    copy = candidate(db, release)
    _report_after(db, release)
    if state == "archived":
        report_archive.archive_report(db, None, "demo", 1, actor_id="system", is_admin=False)
    elif state == "deleted":
        reports.delete_report(db, None, "demo", 1, actor_id="system", is_admin=False)
    before = db.query("SELECT * FROM reports")
    with patch.object(reports, "create_report_in_tx", wraps=reports.create_report_in_tx) as writer:
        _report_after(db, release)
    writer.assert_not_called()
    assert db.query("SELECT * FROM reports") == before
    matches_saved(db, release, copy, copy.bullets)


def test_another_source_with_the_same_reference_does_not_suppress_the_release(db: Database):
    release = _published_release(db, 1, "1.2.3", ["First"])
    reports.create_report(
        db,
        None,
        "demo",
        actor_id="system",
        title="Other",
        summary="Other work",
        body=None,
        source="automation",
        source_ref=release,
    )
    _report_after(db, release)
    _report_after(db, release)
    rows = db.query("SELECT source FROM reports WHERE source_ref = ? ORDER BY number", (release,))
    assert [row["source"] for row in rows] == ["automation", "release"]


def emit_publication(tx: Tx, release: str) -> None:
    (row,) = tx.query("SELECT ticket_id FROM releases WHERE id = ?", (release,))
    tx.emit(
        "release.published",
        actor_id="lead",
        ticket_id=row["ticket_id"],
        payload={"releaseId": release},
    )


@pytest.mark.parametrize("published_event", [False, True])
@pytest.mark.parametrize("reason", ["other", "key_like"])
def test_a_rolled_back_report_never_notifies_the_bus_and_can_be_retried(
    db: Database, monkeypatch: pytest.MonkeyPatch, published_event: bool, reason: str
):
    release = _published_release(db, 1, "1.2.3", ["First"])
    copy = candidate(db, release)
    bus = Bus()
    create = reports.create_report_in_tx
    attempts: list[str] = []

    def fail_after_write(*args, **kwargs):
        create(*args, **kwargs)
        attempts.append(kwargs["body_text"])
        raise ApiError("validation_error", detail={"reason": reason})

    with monkeypatch.context() as scoped:
        scoped.setattr(reports, "create_report_in_tx", fail_after_write)
        with write_tx(db, bus) as tx:
            if published_event:
                emit_publication(tx, release)
            committed_seq = tx.max_seq
            reports.release_report_after_publish(tx, release)
    # Even another key-like refusal on the fallback must end the retry and undo both writes.
    expected = ["\n".join((*copy.lines, *copy.bullets))]
    if reason == "key_like":
        expected.append("\n".join((*copy.lines, *copy.keys_only)))
    assert attempts == expected
    assert not db.query("SELECT id FROM reports")
    assert not db.query("SELECT seq FROM events WHERE type = 'report.created'")
    assert not db.query("SELECT target_id FROM audit_entries WHERE action = 'report.create'")
    published = db.query("SELECT seq FROM events WHERE type = 'release.published'")
    assert [row["seq"] for row in published] == ([committed_seq] if published_event else [])
    assert (bus.version, bus.last_seq) == (int(published_event), committed_seq)
    for _ in range(2):  # A clean retry succeeds immediately. A repeat adds no second notification.
        with write_tx(db, bus) as tx:
            reports.release_report_after_publish(tx, release)
        (event,) = db.query("SELECT seq FROM events WHERE type = 'report.created'")
        assert (bus.version, bus.last_seq) == (int(published_event) + 1, event["seq"])
        matches_saved(db, release, copy, copy.bullets)


@pytest.mark.parametrize(
    ("error", "why", "broken_handler"),
    [
        (ValueError, "validation", False),
        (ValueError, "validation", True),
        (sqlite3.OperationalError, "database", False),
        (RuntimeError, "internal", False),
    ],
)
def test_report_failure_warning_says_why_and_cannot_undo_publication_or_reveal_the_error(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception], why: str, broken_handler: bool
) -> None:
    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)
            if broken_handler:
                raise OSError("Warning unavailable")

    logger = logging.Logger(__name__)
    logger.addHandler(Capture())
    create = reports.create_report_in_tx

    def fail_after_write(*args: Any, **kwargs: Any) -> None:
        create(*args, **kwargs)
        raise error("Synthetic report content")

    bus = Bus()
    database, _ = world()
    with closing(database) as db:
        draft, carrier = draft_release(db)
        rid = draft["id"]
        with db.write() as conn:
            conn.execute("UPDATE releases SET notes_text = 'Changes' WHERE id = ?", (rid,))
        with monkeypatch.context() as scoped:
            scoped.setattr(reports, "logger", logger)
            scoped.setattr(reports, "create_report_in_tx", fail_after_write)
            release_actions.publish_release(
                db, bus, rid, actor_id="nick", is_admin=True, revision=draft["revision"], force=True
            )
        (release,) = db.query("SELECT state, revision FROM releases WHERE id = ?", (rid,))
        assert tuple(release) == ("published", draft["revision"] + 1)
        (ticket,) = db.query("SELECT status FROM tickets WHERE id = ?", (carrier,))
        assert ticket["status"] == "review"
        (event,) = db.query("SELECT seq FROM events WHERE type = 'release.published'")
        assert (bus.version, bus.last_seq) == (1, event["seq"])
        assert not db.query("SELECT id FROM reports")
        assert not db.query("SELECT seq FROM events WHERE type = 'report.created'")
        assert not db.query("SELECT target_id FROM audit_entries WHERE action = 'report.create'")
        (warning,) = records
        assert warning.exc_info is None
        assert warning.getMessage() == f"reports: no report for release {rid} ({why})"

        for _ in range(2):
            with write_tx(db, bus) as tx:
                reports.release_report_after_publish(tx, rid)
        (report,) = db.query("SELECT id, source, source_ref FROM reports")
        assert (report["source"], report["source_ref"]) == ("release", rid)
        (audit,) = db.query("SELECT target_id FROM audit_entries WHERE action = 'report.create'")
        assert audit["target_id"] == report["id"]
        (created,) = db.query("SELECT seq FROM events WHERE type = 'report.created'")
        assert (bus.version, bus.last_seq) == (2, created["seq"])


@pytest.mark.parametrize(
    ("failure", "refuse_after_write"),
    [
        ("BEGIN", False),
        ("ROLLBACK", True),
        ("RELEASE", False),
        ("RELEASE", True),
        ("lost_transaction", False),
    ],
)
def test_savepoint_failure_aborts_the_whole_transaction_before_notification(
    db: Database, monkeypatch: pytest.MonkeyPatch, failure: str, refuse_after_write: bool
):
    release = _published_release(db, 1, "1.2.3", ["First"])
    bus = Bus()
    create = reports.create_report_in_tx
    written: list[str] = []

    def after_write(tx: Tx, *args, **kwargs):
        row = create(tx, *args, **kwargs)
        written.append(row["id"])
        if refuse_after_write:
            raise ApiError("validation_error", detail={"reason": "key_like"})
        if failure == "lost_transaction":
            # A duplicate key with OR ROLLBACK ends the transaction, including its savepoint.
            tx.execute(
                "INSERT OR ROLLBACK INTO reports SELECT * FROM reports WHERE id = ?", (row["id"],)
            )
        return row

    def refuse_step(action, operation, *_):
        if action == sqlite3.SQLITE_SAVEPOINT and operation == failure:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    monkeypatch.setattr(reports, "create_report_in_tx", after_write)
    with pytest.raises(sqlite3.DatabaseError) as error:
        with write_tx(db, bus) as tx:
            emit_publication(tx, release)
            with db.authorizing(refuse_step):
                reports.release_report_after_publish(tx, release)
            pytest.fail("The publisher continued after a savepoint failure")
    if failure == "lost_transaction":
        assert "no such savepoint" in str(error.value)
    else:
        assert error.value.sqlite_errorcode == sqlite3.SQLITE_AUTH
    assert len(written) == (0 if failure == "BEGIN" else 1)
    assert not db.query("SELECT id FROM reports")
    assert not db.query(
        "SELECT seq FROM events WHERE type IN ('release.published', 'report.created')"
    )
    assert not db.query("SELECT target_id FROM audit_entries WHERE action = 'report.create'")
    assert (bus.version, bus.last_seq) == (0, 0)


def test_the_composer_refuses_a_truncated_preview_without_a_matching_count():
    with pytest.raises(ValueError):
        package_entry().compose(
            label="1.2.3", day=STAMP[:10], count=2, members=(("DM-1", "First"),)
        )


@pytest.mark.parametrize("kind", ["full", "keys_only"])
def test_offline_replay_counts_answers_and_keeps_only_the_difference_digest(
    db: Database, monkeypatch: pytest.MonkeyPatch, kind: str
):
    release = _published_release(db, 1, "1.2.3", ["First", "Second"])
    if kind == "keys_only":
        refuse_full_text_once(monkeypatch)
    _report_after(db, release)
    before = db.query_one("SELECT total_changes()")
    dispatched = dispatch_report(db, release)
    copy = dispatched.value
    assert type(copy) is ReleaseReportComposition
    (saved,) = db.query(
        "SELECT title, summary, body_json, body_text FROM reports"
        " WHERE source = 'release' AND source_ref = ?",
        (release,),
    )
    core = tuple(saved)

    def payload(value: object) -> tuple[str, str, str, str]:
        if type(value) is not ReleaseReportComposition:
            raise TypeError("Expected a release report")
        items = value.keys_only if kind == "keys_only" else value.bullets
        body, text = reports.facts_body(list(value.lines), list(items))
        return value.title, value.summary, dumps(body), text

    changed = (
        replace(copy, keys_only=copy.keys_only[::-1])
        if kind == "keys_only"
        else replace(copy, bullets=copy.bullets[::-1])
    )
    answers = (
        (dispatched, "equal"),
        (Targeted("ok", changed), "differ"),
        (Targeted("missing"), "missing"),
        (Targeted("failed"), "error"),
        (Targeted("ok", object()), "error"),
    )
    results = []
    for answer, expected in answers:
        outcome, case = compare(core, answer, payload)
        assert outcome == expected
        results.append(ev.Result("release-report", "offline_replay", kind, outcome, case))

    # Disposable evidence, separate from the source and from any watchdog boot.
    with closing(Database(":memory:")) as ledger:
        migrated(ledger)
        boot = ev.start_boot(ledger, owner="release-report")
        ev.record_batch(ledger, boot, results, owner="release-report", stop=True)
        counters = ledger.query(
            "SELECT feature_id, hook, kind, boot_id, outcome, count FROM builtin_shadow ORDER BY outcome"
        )
        key = ("release-report", "offline_replay", kind, boot)
        assert [tuple(row) for row in counters] == [
            (*key, "differ", 1),
            (*key, "equal", 1),
            (*key, "error", 2),
            (*key, "missing", 1),
        ]
        (case_row,) = ledger.query(
            "SELECT feature_id, hook, kind, boot_id, outcome, slow, digest FROM builtin_shadow_cases"
        )
        assert tuple(case_row) == (*key, "differ", 0, digest(core, payload(changed)))
    assert not db.query("SELECT boot_id FROM builtin_shadow_boots")
    assert db.query_one("SELECT total_changes()") == before
    matches_saved(db, release, copy, copy.keys_only if kind == "keys_only" else copy.bullets)


def test_publication_facts_keep_the_original_redacted_label_and_first_fifty(db: Database):
    release = _published_release(db, 1, "1.2.3", ["First\nline"] * 50 + ["Beyond the preview"])
    repeated = "a1" * 20
    with db.write() as conn:
        conn.execute(
            "UPDATE releases SET published_at = ?, version = NULL, title = ? WHERE id = ?",
            (STAMP, "Original " + repeated, release),
        )
        conn.execute(
            "UPDATE release_tickets SET title = ? WHERE release_id = ? AND position = 1",
            ("A " + repeated + " " + "x" * 120, release),
        )
        conn.execute(
            "INSERT INTO ticket_labels (ticket_id, label_id)"
            " SELECT ticket_id, 'lb_smoke' FROM release_tickets"
            " WHERE release_id = ? AND position <= 50",
            (release,),
        )
    before = db.query_one("SELECT total_changes()")
    with db.reading() as reader:
        facts = reports.publication_facts(reader, release)
    assert db.query_one("SELECT total_changes()") == before
    assert facts is not None
    with db.write() as conn:
        conn.execute("UPDATE releases SET version = '2.0' WHERE id = ?", (release,))
        conn.execute(
            "INSERT INTO ticket_labels (ticket_id, label_id)"
            " SELECT ticket_id, 'lb_smoke' FROM release_tickets"
            " WHERE release_id = ? AND position = 51",
            (release,),
        )
    assert reports.publication_facts(db, release) is None
    assert (facts.release_id, facts.project_slug) == (release, "demo")
    assert (facts.label, facts.day) == ("Original [redacted]", STAMP[:10])
    assert (facts.count, len(facts.members)) == (51, 50)
    assert facts.members[0] == ("DM-11", ("A [redacted] " + "x" * 120)[:120])
    assert facts.members[-1] == ("DM-60", "First line")
    assert type(facts.members) is tuple
    assert "Beyond the preview" not in repr(facts)
    assert repeated not in repr(facts)


@pytest.mark.parametrize("disabled", ["release_report", RELEASES])
def test_disabled_publication_yields_no_facts_even_for_a_real_release(db: Database, disabled: str):
    release = _published_release(db, 1, "1.2", ["Real"])
    with db.write() as conn:
        assert (
            conn.execute(
                "UPDATE project_features SET value = 'false' WHERE key = ?", (disabled,)
            ).rowcount
            == 1
        )
    assert reports.publication_facts(db, release) is None
    _report_after(db, release)
    assert not db.query("SELECT id FROM reports")
