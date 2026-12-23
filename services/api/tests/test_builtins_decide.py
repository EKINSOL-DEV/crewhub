"""CL-859: a built-in plugin that decides, and the start of the report comparison.

All of it is off by default. In memory; the plugins are the ones that ship."""

from collections.abc import Iterator
from contextlib import closing
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import deliveries, notification_lines, plugin_answers, reports, watchdog
from crewhub_loops.domain.report_input import ReportInput
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks.dispatch import Targeted
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import to_iso
from crewhub_loops.watchdog import shadow_setup
from test_release_report_recovery import _at, _draft, _publish
from test_release_report_shadow import state as state  # noqa: PLC0414 - the fixture
from test_watchdog_nudge_package import NOW as PLANNED_NOW
from test_watchdog_nudge_package import migrated, planned_world
from test_watchdog_nudge_package import pkg as pkg  # noqa: PLC0414 - the fixture
from test_watchdog_shadow import NOW, rows, seeded


@pytest.fixture(autouse=True)
def _nobody_armed() -> Iterator[None]:
    assert not plugin_answers.decides(plugin_answers.NUDGES)
    yield
    plugin_answers._armed = None  # noqa: SLF001


def wired(app: Any, **on: str) -> shadow_setup.Builtins:
    made = shadow_setup.wire_builtins(app, Settings.model_construct(**on))
    assert made is not None
    return made


def test_everything_is_off_by_default() -> None:
    assert shadow_setup.wire_builtins(SimpleNamespace(), Settings.model_construct()) is None


# ---- release reports ----------------------------------------------------------------------------


def saved(db: Database) -> list[tuple[Any, ...]]:
    return rows(db, "SELECT title, summary, body_json, body_text FROM reports")


def test_a_report_by_the_plugin_reads_the_same_and_waits_when_the_plugin_says_nothing(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = state.db
    asked: list[Any] = []
    real = shadow_setup._ask
    monkeypatch.setattr(shadow_setup, "_ask", lambda s, q: asked.append(q) or real(s, q))
    made = wired(state, builtin_report_decides="on")
    services, state.services = state.services, {}
    draft = _draft(db, monkeypatch)
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
    _publish(db, None, draft)
    assert saved(db) == []  # core's own words are not used: the report is due
    assert rows(db, "SELECT count(*) FROM releases WHERE report_retry_at IS NOT NULL") == [(1,)]
    state.services = services
    _at(monkeypatch, 60)
    assert reports.retry_due_release_report(db, None)
    (q,) = asked
    facts = reports.Publication(
        q.project_id, "demo", "rl", q.label, q.day, q.count, q.members, None
    )
    own = reports._own_text(facts)
    assert saved(db) == [(own.title, own.summary, *reports.rendered_facts(own.lines, own.bullets))]
    made.close(stopped=True, deadline=float("inf"))
    assert not plugin_answers.decides(plugin_answers.REPORTS)


def test_the_report_comparison_counts_what_was_published_and_ends_clean(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = state.db
    made = wired(state, builtin_report_shadow="on")
    assert isinstance(made.report_input, ReportInput) and not made.decide
    draft = _draft(db, monkeypatch)
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
    _publish(db, None, draft, target=made.report_input)
    made.tick()
    counted = "SELECT feature_id, kind, outcome, count FROM builtin_shadow"
    assert rows(db, counted) == [("release-report", "full", "equal", 1)]
    made.close(stopped=True, deadline=float("inf"))
    assert rows(db, "SELECT stopped_at IS NOT NULL FROM builtin_shadow_boots") == [(1,)]
    assert rows(db, "SELECT count(*) FROM builtin_shadow_taints") == [(0,)]
    both = wired(state, builtin_report_shadow="on", builtin_report_decides="on")
    assert both.report_input is None  # its own words are never evidence about itself


# ---- nudges ---------------------------------------------------------------------------------------


@pytest.fixture
def nudges(pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The plugin that ships answers; `say["silent"]` makes it answer nothing."""
    say: dict[str, Any] = {"silent": False, "asked": []}

    def ask(session: object, item: Any) -> Targeted:
        say["asked"].append(item.kind)
        if say["silent"]:
            return Targeted("missing", None, "absent")
        return Targeted("ok", pkg.hooks[item.hook](*item.facts.values()))

    def decider(app: Any, cfg: Any) -> Any:
        def one(raw: Any) -> object | None:
            answer = ask(None, shadow_setup.to_item(raw, cfg))
            return shadow_setup._in_cores_words(raw, answer.value) if answer.value else None

        return one

    monkeypatch.setattr(shadow_setup, "_decider", decider)
    return say


def stalled_world(monkeypatch: pytest.MonkeyPatch) -> Database:
    db = seeded()
    with write_tx(db) as tx:
        tx.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lead', 's', 'lead')"
        )
        tx.execute("UPDATE ticket_watch SET episode = 1, quiet_since = detected_at")
    monkeypatch.setattr(watchdog, "exclusions", lambda *a, **k: {})
    lead = watchdog.Group("lead")
    monkeypatch.setattr(watchdog, "observe_groups", lambda *a, **k: {"lead": lead})
    return db


def test_a_stall_is_nudged_as_core_does_it_and_not_at_all_without_an_answer(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = watchdog.WatchdogConfig(mode="nudge")
    told = "SELECT count(*) FROM deliveries WHERE reason = 'stalled'"
    seen = []
    for how in ("core", "plugin", "silent"):
        with closing(stalled_world(monkeypatch)) as db:
            if how != "core":
                wired(SimpleNamespace(), builtin_nudges_decide="on")
            nudges["silent"] = how == "silent"
            result = watchdog.tick(db, None, now=NOW, cfg=cfg)
            seen.append((result.nudged, rows(db, told), rows(db, "SELECT state FROM ticket_watch")))
    assert nudges["asked"][:1] and seen[0] == seen[1] == (1, [(1,)], [("stalled",)])
    assert seen[2] == (0, [(0,)], [("stalled",)])  # the stall stays visible, nobody is told


def test_when_the_package_is_back_a_ticket_gets_one_nudge_and_never_a_wave(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One nudge waits in the queue when the package goes. For a day nothing goes out."""
    cfg = watchdog.WatchdogConfig(mode="nudge")
    states = "SELECT state FROM deliveries WHERE reason = 'stalled' ORDER BY created_at, id"
    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        watchdog.tick(db, None, now=NOW, cfg=cfg)
        assert rows(db, states) == [("pending",)]

        def claim(at: Any) -> Any:
            return deliveries.claim(
                db, None, public_url="http://x", actor_id="lead", now=at, watchdog_cfg=cfg
            )

        nudges["silent"] = True
        for hour in range(1, 25):
            at = NOW + watchdog.timedelta(hours=hour)
            assert claim(at) is None
            assert watchdog.tick(db, None, now=at, cfg=cfg).nudged == 0
        assert rows(db, states) == [("obsolete",)]
        nudges["silent"] = False
        made = [
            watchdog.tick(db, None, now=at + watchdog.timedelta(minutes=m), cfg=cfg).nudged
            for m in range(1, 6)
        ]
        assert made == [1, 0, 0, 0, 0]
        assert rows(db, states) == [("obsolete",), ("pending",)]


def test_the_planned_notices_are_the_plugins_choice(nudges: dict[str, Any]) -> None:
    cfg = watchdog.WatchdogConfig(mode="nudge")
    late = to_iso(PLANNED_NOW - watchdog.timedelta(minutes=200))
    seen = []
    for how in ("core", "plugin", "silent"):
        with closing(Database(":memory:")) as db:
            migrated(db)
            planned_world(db, ("CL-1", late), ("CL-2", late, "other"))
            if how != "core":
                wired(SimpleNamespace(), builtin_nudges_decide="on")
            nudges["silent"] = how == "silent"
            with write_tx(db) as tx:
                made = watchdog.planned_pass(tx, now=PLANNED_NOW, cfg=cfg, nudging={"pr_1"})
            told = "SELECT ticket_id, level, recipient_id FROM planned_notice ORDER BY 1, 2"
            seen.append((made, rows(db, told)))
    assert seen[0] == seen[1] and seen[0][0] == (2, 1)
    assert seen[2] == ((0, 0), [])


def test_a_queued_nudge_and_its_line_need_a_yes_and_a_text(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = watchdog.WatchdogConfig(mode="nudge")
    with closing(stalled_world(monkeypatch)) as db:
        assert deliveries.nudging_allowed(db, "t_1", cfg)
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        assert deliveries.nudging_allowed(db, "t_1", cfg)
        row = {"id": "n", "code": "attention", "ticket_key": "CL-1", "dedupe_key": "t:t_1:1:attention",
               "created_at": to_iso(NOW), "recipient_id": "lead", "last_error": None,
               "delivery_recipient_id": None, "delivery_reason": None, "delivery_id": None}  # fmt: skip
        line = notification_lines._attention(db, row, NOW)
        assert line is not None and "CL-1" in line
        nudges["silent"] = True
        assert not deliveries.nudging_allowed(db, "t_1", cfg)
        assert notification_lines._attention(db, row, NOW) is None


def test_a_stop_with_a_running_thread_leaves_the_feature_with_the_plugin(
    nudges: dict[str, Any],
) -> None:
    made = wired(SimpleNamespace(), builtin_nudges_decide="on")
    made.close(stopped=False, deadline=0.0)
    assert plugin_answers.decides(plugin_answers.NUDGES)
    assert plugin_answers.ask(plugin_answers.NUDGES, lambda: 1) is None
    made.close(stopped=True, deadline=0.0)
    assert not plugin_answers.decides(plugin_answers.NUDGES)
