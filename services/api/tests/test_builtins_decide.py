"""CL-859: a built-in plugin that decides, and the start of the report comparison.

All of it is off by default. In memory; the plugins are the ones that ship."""

import re
import threading
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers import deliveries as routes
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    deliveries,
    notification_lines,
    plugin_answers,
    reports,
    watchdog,
    watchdog_read,
)
from crewhub_loops.domain.builtin_plugins import Builtin
from crewhub_loops.domain.in_time import InTime
from crewhub_loops.domain.report_input import ReportInput
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks.dispatch import Targeted
from crewhub_loops.hooks.nudge_views import Deny
from crewhub_loops.plugins import who_decides as who
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import to_iso
from crewhub_loops.watchdog import shadow_setup
from test_release_report_recovery import _at, _draft, _publish
from test_release_report_shadow import state as state  # noqa: PLC0414 - the fixture
from test_watchdog_nudge_package import NOW as PLANNED_NOW
from test_watchdog_nudge_package import migrated, planned_world
from test_watchdog_nudge_package import pkg as pkg  # noqa: PLC0414 - the fixture
from test_watchdog_shadow import NOW, rows, seeded

EXCLUSIONS = watchdog.exclusions  # the real one: some tests replace it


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


class NoRealSecond(threading.Condition):
    """The wait of a write for a plugin, on the clock of the test: it lets the plugin begin, notes
    how long the write would have waited for it, and lets that time pass at once."""

    def __init__(self, never: SimpleNamespace) -> None:
        super().__init__()
        self.never = never

    def wait_for(self, predicate: Any, timeout: float | None = None) -> bool:
        never = self.never
        if never.go.is_set():
            return super().wait_for(predicate, 5)
        while not predicate() and not never.began.is_set():
            self.wait(0.001)
        if not predicate():
            never.waited.append(float("inf") if timeout is None else timeout)
            never.now += never.waited[-1]
        return bool(predicate())


@pytest.fixture
def never() -> Iterator[Any]:
    """A plugin that begins and never answers, until `answers`."""
    it = SimpleNamespace(now=0.0, waited=[], go=threading.Event(), began=threading.Event())

    def hang(*_: Any) -> None:
        it.began.set()
        it.go.wait(5)

    def asked_at(feature: str) -> InTime:
        """Its real place, with the limit it has on a server, on the clock of the test."""
        both = tuple(InTime(name, clock=lambda: it.now) for name in (feature, f"{feature} (page)"))
        both[0]._cond = NoRealSecond(it)
        plugin_answers._armed[0][feature] = both  # type: ignore[index]
        return both[0]

    def answers() -> None:
        it.go.set()
        for thread in threading.enumerate():
            if thread.name.startswith("asks-"):
                thread.join(5)

    it.hang, it.asked_at, it.answers = hang, asked_at, answers
    yield it
    it.go.set()


def test_a_report_plugin_that_never_answers_holds_one_second_and_the_report_comes_later(
    state: Any, never: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, real = state.db, shadow_setup._ask
    made = wired(state, builtin_report_decides="on")
    plugin = never.asked_at(plugin_answers.REPORTS)
    monkeypatch.setattr(shadow_setup, "_ask", never.hang)
    draft = _draft(db, monkeypatch)
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
    due = "SELECT state, report_retry_at IS NOT NULL FROM releases"
    services, found = {**state.services, "report_input": None}, {}
    found["release-report"] = Builtin("release-report", "ok")

    def shown() -> str:
        return who.who_decides(services, db, found)["release-report"]

    def tried(at: int) -> bool:
        _at(monkeypatch, at)
        never.now = float(at)
        return reports.retry_due_release_report(db, None)

    _publish(db, None, draft)  # the publication itself goes through
    assert never.waited == [1.0] and (saved(db), rows(db, due)) == ([], [("published", 1)])
    assert plugin.closed and shown() == "plugin"
    for at, says in ((61, "plugin"), (181, "too_late")):  # it still hangs: nobody waits again
        assert tried(at) and never.waited == [1.0]
        assert (shown(), saved(db), rows(db, due)) == (says, [], [("published", 1)])
    never.answers()
    monkeypatch.setattr(shadow_setup, "_ask", real)
    assert tried(421)  # it is back, and stays closed until an admin says "Try again"
    assert (shown(), saved(db), rows(db, due)) == ("too_late", [], [("published", 1)])
    assert plugin.reopen() and shown() == "plugin"
    assert tried(901) and not tried(9000)
    assert [title for title, *_ in saved(db)] == ["Release 1.2.3"]
    assert rows(db, due) == [("published", 0)]
    made.close(stopped=True, deadline=float("inf"))


@pytest.mark.parametrize("feature", sorted(plugin_answers.FEATURES))
def test_an_admin_sees_that_a_plugin_was_closed_after_three_times_in_an_hour(
    state: Any, never: Any, feature: str
) -> None:
    plugin_answers.arm(frozenset({feature}), lambda _, in_time: in_time(never.hang), never)
    plugin, found = never.asked_at(feature), {feature: Builtin(feature, "ok")}
    says = []
    for at in (0, 100, 200):
        never.now = float(at)
        with write_tx(state.db, None) as tx:
            assert plugin_answers.ask(feature, object, tx) is None
        says.append(who.who_decides({}, state.db, found)[feature])
    assert says == ["plugin", "plugin", "too_late"] and never.waited == [1.0]
    assert plugin.shut


def test_the_report_comparison_counts_what_was_published_and_ends_clean(
    state: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    db = state.db
    made = wired(state, builtin_report_shadow="on")
    now, real = [0.0], shadow_setup.reader_session

    def opens(*args: Any) -> Any:
        now[0] += 0.75  # opening the session counts: it does when the plugin decides
        return real(*args)

    monkeypatch.setattr(shadow_setup, "reader_session", opens)
    monkeypatch.setattr(shadow_setup, "time", SimpleNamespace(monotonic=lambda: now[0]))
    assert isinstance(made.report_input, ReportInput) and not made.decide
    draft = _draft(db, monkeypatch)
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
    _publish(db, None, draft, target=made.report_input)
    made.tick()
    counted = "SELECT feature_id, kind, outcome, count FROM builtin_shadow"
    assert rows(db, counted) == [("release-report", "full", "equal", 1)]
    made.close(stopped=True, deadline=float("inf"))
    assert re.search(
        r"release-report: times of running along, \S+ so far: 1 asked, middle 750.0", caplog.text
    )
    assert rows(db, "SELECT stopped_at IS NOT NULL FROM builtin_shadow_boots") == [(1,)]
    assert rows(db, "SELECT count(*) FROM builtin_shadow_taints") == [(0,)]
    both = wired(state, builtin_report_shadow="on", builtin_report_decides="on")
    assert both.report_input is None  # its own words are never evidence about itself


def test_a_report_comparison_that_hangs_holds_up_neither_the_round_nor_the_stop(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, go, asked = state.db, threading.Event(), []
    short = partial(InTime, limit=0.01)
    monkeypatch.setattr(shadow_setup, "InTime", short, raising=False)
    monkeypatch.setattr(shadow_setup, "_ask", lambda *_: asked.append(1) or go.wait(5))
    made = wired(state, builtin_nudges_decide="on", builtin_report_shadow="on")
    draft = _draft(db, monkeypatch)
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
    _publish(db, None, draft, target=made.report_input)
    (sample,) = made.report_input._items.queue  # type: ignore[union-attr]

    def rounds() -> None:
        made.tick()
        made.report_input._items.put_nowait(sample)  # type: ignore[union-attr]
        made.tick()  # the first question still hangs: this one is not asked, and nobody waits
        made.report_input._items.put_nowait(sample)  # type: ignore[union-attr]
        made.close(stopped=True, deadline=float("inf"))

    watchdogs = threading.Thread(target=rounds)
    watchdogs.start()
    watchdogs.join(1)
    held_up = watchdogs.is_alive()
    go.set()
    watchdogs.join(5)
    assert not held_up and asked == [1]
    assert rows(db, "SELECT outcome, count FROM builtin_shadow") == [("skipped", 3)]
    assert set(rows(db, "SELECT reason FROM builtin_shadow_taints")) == {("worker_hung",)}
    assert rows(db, "SELECT stopped_at FROM builtin_shadow_boots") == [(None,)]  # does not count


# ---- nudges ---------------------------------------------------------------------------------------


@pytest.fixture
def nudges(pkg: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The plugin that ships answers; `say["silent"]` makes it answer nothing."""
    say: dict[str, Any] = {"silent": False, "asked": []}

    def ask(session: object, item: Any) -> Targeted:
        say["asked"].append(item.kind)
        if say.get("deny") and item.hook == "delivery_check":
            return Targeted("ok", Deny(reason=""))
        if say["silent"] or (say.get("no_words") and item.hook == "compose_nudge"):
            return Targeted("missing", None, "absent")
        return Targeted("ok", pkg.hooks[item.hook](*item.facts.values()))

    def decider(app: Any, cfg: Any) -> Any:
        def one(raw: Any, in_its_time: Any) -> object | None:
            item = shadow_setup.to_item(raw, cfg)
            answer = in_its_time(lambda: say.get("first", int)() and None or ask(None, item))
            return shadow_setup._in_cores_words(raw, answer.value) if answer.value else None

        return one

    monkeypatch.setattr(shadow_setup, "_decider", decider)
    monkeypatch.setattr(routes, "utcnow", lambda: NOW)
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
    """One nudge waits in the queue when the package goes. For a day nothing goes out; then it is
    that nudge that goes, looked at again, and no second one is made."""
    cfg = watchdog.WatchdogConfig(mode="nudge")
    states = "SELECT state FROM deliveries WHERE reason = 'stalled' ORDER BY created_at, id"
    with closing(stalled_world(monkeypatch)) as db:
        monkeypatch.setattr(watchdog, "exclusions", EXCLUSIONS)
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
        assert rows(db, states) == [("pending",)]
        nudges["silent"] = False
        assert claim(at + watchdog.timedelta(minutes=2)) is not None  # its next try
        made = [
            watchdog.tick(db, None, now=at + watchdog.timedelta(minutes=m), cfg=cfg).nudged
            for m in range(1, 6)
        ]
        assert made == [0, 0, 0, 0, 0]
        assert rows(db, states) == [("claimed",)]


def test_a_new_stall_without_an_answer_is_seen_and_nobody_is_told(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = watchdog.WatchdogConfig(mode="nudge")
    wired(SimpleNamespace(), builtin_nudges_decide="on")
    monkeypatch.setattr(watchdog, "snapshot_problem", lambda *a: None)  # the team can be seen
    seen = []
    for silent in (False, True):
        nudges["silent"] = silent
        with closing(stalled_world(monkeypatch)) as db:
            with write_tx(db) as tx:
                tx.execute("DELETE FROM ticket_watch")
            for left in range(cfg.unattended_min, 0, -1):  # a round a minute: a gap starts it anew
                watchdog.tick(db, None, now=NOW - timedelta(minutes=left), cfg=cfg)
            assert rows(db, "SELECT state FROM ticket_watch") == [(None,)]  # only watched so far
            result = watchdog.tick(db, None, now=NOW, cfg=cfg)
            seen.append((result.opened, result.nudged, rows(db, "SELECT state FROM ticket_watch")))
    assert seen == [(1, 1, [("stalled",)]), (1, 0, [("stalled",)])]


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
        with pytest.raises(plugin_answers.NotYetError):
            notification_lines._attention(db, row, NOW)
        nothing = {**row, "dedupe_key": "t"}  # core has nothing to say: no plugin makes that wait
        assert notification_lines._attention(db, nothing, NOW) is None


class ReadsNothing:
    query = query_one = None


def test_a_stop_with_a_running_thread_leaves_the_feature_with_the_plugin(
    nudges: dict[str, Any],
) -> None:
    made = wired(SimpleNamespace(), builtin_nudges_decide="on")
    made.close(stopped=False, deadline=0.0)
    assert plugin_answers.decides(plugin_answers.NUDGES)
    assert plugin_answers.ask(plugin_answers.NUDGES, lambda: 1, ReadsNothing()) is None
    made.close(stopped=True, deadline=0.0)
    assert not plugin_answers.decides(plugin_answers.NUDGES)


@pytest.fixture
def hangs(nudges: dict[str, Any]) -> Iterator[Any]:
    """The nudge plugin decides, and hangs until the end of the test or `free`."""
    go = threading.Event()

    def places(**how: Any) -> None:
        both = (InTime("nudges", **how), InTime("nudges (page)", **how))
        plugin_answers._armed[0][plugin_answers.NUDGES] = both  # type: ignore[index]

    def free() -> None:
        go.set()
        nudges["first"] = int
        places()

    def hang() -> None:
        nudges["first"] = lambda: go.wait(5) and None
        places(limit=0.01)

    yield SimpleNamespace(hang=hang, free=free)
    go.set()


def test_a_queued_nudge_and_notice_wait_for_a_plugin_that_is_too_late(
    nudges: dict[str, Any], hangs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = watchdog.WatchdogConfig(mode="nudge")
    with closing(stalled_world(monkeypatch)) as db:
        monkeypatch.setattr(deliveries, "stall_live_members", lambda *_: [{"id": "t_1"}])
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        notice(db, 0)
        row = {"recipient_id": "lead"}
        hangs.hang()
        assert deliveries.stall_send_check(db, row, NOW, cfg) == "defer"  # type: ignore[arg-type]
        with pytest.raises(ApiError, match="has no text now"):
            deliveries.claim_notification(db, "nt_0", cfg)
        assert rows(db, "SELECT claimed_at FROM notifications") == [(None,)]
        hangs.free()
        assert deliveries.claim_notification(db, "nt_0", cfg)


def test_what_is_queued_stays_due_while_the_plugin_that_decides_is_missing(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = watchdog.WatchdogConfig(mode="nudge")
    with closing(stalled_world(monkeypatch)) as db:
        monkeypatch.setattr(deliveries, "stall_live_members", lambda *_: [{"id": "t_1"}])
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        notice(db, 0)
        nudges["silent"] = True
        row = {"recipient_id": "lead"}
        assert deliveries.stall_send_check(db, row, NOW, cfg) == "defer"  # type: ignore[arg-type]
        assert page(db) == []
        with pytest.raises(ApiError, match="has no text now"):
            deliveries.claim_notification(db, "nt_0", cfg)
        assert rows(db, "SELECT claimed_at FROM notifications") == [(None,)]
        nudges["silent"] = False
        assert page(db) == [("nt_0", True)]
        nudges["deny"] = True  # a real no is still a no
        with pytest.raises(ApiError, match="withdrawn"):
            deliveries.claim_notification(db, "nt_0", cfg)
        notice(db, 1)
        nudges["silent"] = True
        with write_tx(db) as tx:  # a person switched nudges off: what waits goes
            tx.execute("UPDATE project_features SET value = 'false'")
        assert page(db) == [("nt_1", False)]
        with pytest.raises(ApiError, match="withdrawn"):
            deliveries.claim_notification(db, "nt_1", cfg)
        assert rows(db, "SELECT count(*) FROM notifications") == [(0,)]


def queued(db: Database, monkeypatch: pytest.MonkeyPatch) -> watchdog.WatchdogConfig:
    """One nudge of ticket t_1, waiting to be claimed."""
    cfg = watchdog.WatchdogConfig(mode="nudge")
    monkeypatch.setattr(watchdog, "exclusions", EXCLUSIONS)
    assert watchdog.tick(db, None, now=NOW, cfg=cfg).nudged == 1
    return cfg


def claimed(db: Database, cfg: watchdog.WatchdogConfig, minutes: float) -> Any:
    now = NOW + watchdog.timedelta(minutes=minutes)
    return deliveries.claim(
        db, None, public_url="http://x", actor_id="lead", now=now, watchdog_cfg=cfg
    )


def test_a_claim_asks_for_the_words_once_and_without_them_only_that_nudge_waits(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        cfg = queued(db, monkeypatch)
        nudges["asked"].clear()
        nudges["no_words"] = True
        assert claimed(db, cfg, 1) is None
        assert nudges["asked"] == ["stalled", "stall"]
        state = "SELECT state, attempt_id, next_attempt_at > updated_at FROM deliveries"
        assert rows(db, state) == [("pending", None, 1)]
        assert rows(db, "SELECT count(*) FROM events WHERE type = 'delivery.updated'") == [(0,)]
        nudges["no_words"] = False
        assert "CL-1" in claimed(db, cfg, 4)["route"]["message"]


@pytest.mark.parametrize("change", ["done", "switched off"])
def test_a_nudge_that_waits_for_the_plugin_goes_away_when_there_is_no_reason_left(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        cfg = queued(db, monkeypatch)
        notice(db, 0)
        nudges["silent"] = True
        assert claimed(db, cfg, 1) is None
        with write_tx(db) as tx:
            if change == "done":
                tx.execute("UPDATE tickets SET status = 'done'")
                nudges["silent"] = False
            else:  # by a person, while the plugin stands still
                tx.execute("UPDATE project_features SET value = 'false'")
        assert claimed(db, cfg, 60) is None
        assert rows(db, "SELECT state FROM deliveries") == [("obsolete",)]
        with pytest.raises(
            ApiError, match="no longer in progress" if change == "done" else "withdrawn"
        ):
            deliveries.claim_notification(db, "nt_0", cfg)
        assert rows(db, "SELECT count(*) FROM notifications") == [(0,)]


def test_after_a_long_wait_a_ticket_gets_one_nudge_and_no_two_go_in_one_minute(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        cfg = queued(db, monkeypatch)
        later = NOW + watchdog.timedelta(minutes=121)
        monkeypatch.setattr(deliveries, "utcnow", lambda: later)
        monkeypatch.setattr(deliveries, "now_iso", lambda: to_iso(later))

        def again(minute: float) -> int:
            at = NOW + watchdog.timedelta(minutes=minute)
            return watchdog.tick(db, None, now=at, cfg=cfg).nudged

        nudges["silent"] = True
        for minute in range(0, 121, 20):
            assert claimed(db, cfg, minute) is None
            assert again(minute) == 0
        nudges["silent"] = False
        notice(db, 0)
        notice(db, 1)
        deliveries.claim_notification(db, "nt_0", cfg)
        with pytest.raises(ApiError, match="this one follows"):
            deliveries.claim_notification(db, "nt_1", cfg)
        assert claimed(db, cfg, 121.5) is None  # also not beside a notice
        assert claimed(db, cfg, 124) is not None
        with write_tx(db) as tx:
            at = NOW + watchdog.timedelta(minutes=124)
            tx.execute("UPDATE deliveries SET state = 'forwarded', updated_at = ?", (to_iso(at),))
        # its half hour starts when it went, not when it was made
        assert [again(minute) for minute in range(125, 156, 5)] == [0, 0, 0, 0, 0, 0, 1]


@pytest.mark.parametrize("change", ["switched off, crewhub decides", "switched off", "done"])
def test_an_alert_that_the_watch_points_at_is_closed_and_waits_nowhere(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    with closing(stalled_world(monkeypatch)) as db:
        if "crewhub" not in change:
            wired(SimpleNamespace(), builtin_nudges_decide="on")
        cfg = watchdog.WatchdogConfig(mode="nudge")
        notice(db, 0)
        with write_tx(db) as tx:
            tx.execute(
                "UPDATE ticket_watch SET escalated_at = 't', escalation_notification_id = 'nt_0'"
            )
            if change == "done":
                tx.execute("UPDATE tickets SET status = 'done'")
            else:
                tx.execute("UPDATE project_features SET value = 'false'")
        with pytest.raises(
            ApiError, match="no longer in progress" if change == "done" else "Nudging is off"
        ):
            deliveries.claim_notification(db, "nt_0", cfg)
        assert rows(db, "SELECT sent_at IS NOT NULL, outcome FROM notifications") == [(1, None)]
        assert page(db) == []
        health = watchdog.health(db, mode="nudge", cfg=cfg, now=NOW, started_at=NOW)["transport"]
        assert health["unsentNotifications"] == 0
        shown = watchdog_read.stall_detail(watchdog_read.watch_rows(db, ["t_1"])["t_1"])
        assert shown.escalation_outcome is None  # neither pending nor sent
        with pytest.raises(ApiError):
            deliveries.claim_notification(db, "nt_0", cfg)


def test_a_hundred_nudges_that_wait_stand_behind_everything_new(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        cfg = queued(db, monkeypatch)
        member = db.query("SELECT 't_1' AS id, 'CL-1' AS key, NULL AS quiet_since, 1 AS nudges")
        monkeypatch.setattr(deliveries, "stall_live_members", lambda *_: member)
        at = NOW + watchdog.timedelta(minutes=60)

        def add(tx: Any, name: str, reason: str, when: Any, comment: str | None = None) -> None:
            seq = tx.emit("ticket.commented", actor_id="lead", ticket_id="t_1", payload={})
            tx.execute(
                "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, reason, state,"
                " comment_id, created_at, updated_at)"
                " VALUES (?, ?, 'lead', 't_1', ?, 'pending', ?, ?, ?)",
                (name, seq, reason, comment, to_iso(when), to_iso(when)),
            )

        with write_tx(db) as tx:
            for n in range(100):
                add(tx, f"old_{n}", "stalled", NOW)
            tx.execute(
                "INSERT INTO comments (id, ticket_id, root_id, author_id, kind, body_json,"
                " body_text, created_at) VALUES ('c', 't_1', 'c', 'lead', 'normal', '{}', 'x', ?)",
                (to_iso(at),),
            )
            add(tx, "comment", "comment", at, "c")
            add(tx, "nudge", "stalled", at)
        nudges["asked"].clear()
        went = []
        for minute in range(60, 70):
            got = claimed(db, cfg, minute)
            if got is not None:
                went.append((minute, got["delivery"]["id"]))
                with write_tx(db) as tx:
                    tx.execute("UPDATE deliveries SET state = 'forwarded' WHERE state = 'claimed'")
        assert went[:2] == [(60, "comment"), (61, "nudge")] and len(went) > 2
        assert len(nudges["asked"]) < 20  # who waits for its turn asks nothing
        # and the alerts: what is new first, then one of the old
        monkeypatch.setattr(routes, "utcnow", lambda: at)
        for n in range(100):
            notice(db, n)
        notice(db, 100, at)
        assert page(db) == [("nt_100", True), ("nt_0", True)]


def test_every_notice_comes_exactly_once_and_none_hides_another(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sender that reads a page, sends it and reads the next one, until nothing is left."""
    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        new = NOW + watchdog.timedelta(minutes=60)
        monkeypatch.setattr(routes, "utcnow", lambda: new)
        monkeypatch.setattr(routes, "_late_notice", lambda _: None)  # the alarm of this test only

        def add(name: str, to: str, at: Any, alarm: bool = False) -> None:
            key = f"late:{name}" if alarm else f"t:t_1:{name}:attention"
            code, about = ("deliveries_late", None) if alarm else ("attention", "t_1")
            with write_tx(db) as tx:
                tx.execute(
                    "INSERT INTO notifications (id, code, ticket_id, subject, recipient_id,"
                    " dedupe_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (name, code, about, "late" if alarm else None, to, key, to_iso(at)),
                )

        with write_tx(db) as tx:
            for who in ("ann", "bob"):
                tx.execute(
                    "INSERT INTO principals (id, kind, display_name, created_at)"
                    " VALUES (?, 'agent', ?, 'x')",
                    (who, who),
                )
                tx.execute(
                    "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                    (who,),
                )
        for n in range(100):
            add(f"old_{n}", ("lead", "ann", "bob")[n % 3], NOW)
        for n in range(6):
            add(f"new_{n}", ("lead", "bob")[n % 2], new)
        add("alarm", "lead", new, True)
        for n in range(12):
            add(f"held_{n}", ("lead", "ann", "bob")[n % 3], new)  # no words yet
        came = iter(range(1000))
        pages: list[list[str]] = []

        def line_for(_: Any, row: Any, __: Any) -> str:
            n = next(came)
            if n in (3, 40):  # while a page is being read
                add(f"between_{n}", "ann", new)
                add(f"alarm_{n}", "bob", new, True)
            if row["id"].startswith("held") and len(pages) < 2:
                raise plugin_answers.NotYetError
            return "a line"

        monkeypatch.setattr(notification_lines, "line_for", line_for)
        app: Any = SimpleNamespace(db=db, bus=None, settings=Settings.model_construct())
        while not pages or pages[-1]:
            size = 10 if len(pages) < 4 else 200
            found = routes.list_notifications(None, app, 1, size, "all")  # type: ignore[arg-type]
            pages.append([n.id for n in found.notifications])
            assert len(pages[-1]) <= 10 and all(n.line for n in found.notifications)
            with write_tx(db) as tx:
                for name in pages[-1]:
                    tx.execute("UPDATE notifications SET sent_at = 'x' WHERE id = ?", (name,))
        everything = [r[0] for r in rows(db, "SELECT id FROM notifications")]
        sent = [name for page in pages for name in page]
        assert sorted(sent) == sorted(everything) and len(sent) == 123
        # the alarm, then everything that is new, then one old one for each
        assert pages[0][0] == "alarm" and {f"new_{n}" for n in range(6)} == set(pages[0][1:7])
        assert pages[0][7:] == ["old_0", "old_1", "old_2"]
        assert pages[1] == ["alarm_3", "between_3", "old_3", "old_4", "old_5"]


def notice(db: Database, n: int, at: Any = NOW) -> None:
    with write_tx(db) as tx:
        tx.execute(
            "INSERT INTO notifications (id, code, ticket_id, recipient_id, dedupe_key, created_at)"
            " VALUES (?, 'attention', 't_1', 'lead', ?, ?)",
            (f"nt_{n}", f"t:t_1:{n}:attention", to_iso(at)),
        )


def page(db: Database) -> list[tuple[str, bool]]:
    app: Any = SimpleNamespace(db=db, bus=None, settings=Settings.model_construct())
    found = routes.list_notifications(None, app, 1, 200, "all")  # type: ignore[arg-type]
    return [(n.id, bool(n.line)) for n in found.notifications if n.code == "attention"]


def test_a_page_leaves_out_what_is_too_late_and_no_write_waits_for_it(
    nudges: dict[str, Any], hangs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        for n in range(3):
            notice(db, n)
        due = [(f"nt_{n}", True) for n in range(3)]
        assert page(db) == due
        hangs.hang()
        asked = len(nudges["asked"])
        assert page(db) == []  # the sender would close a notice without a line
        assert len(nudges["asked"]) == asked
        assert rows(db, "SELECT count(*) FROM notifications WHERE claimed_at IS NULL") == [(3,)]
        nudges["first"] = int  # the page's question still hangs: a write has a place of its own
        with write_tx(db) as tx:
            assert deliveries.may_nudge(tx, "t_1", watchdog.WatchdogConfig(mode="nudge")) == "yes"
        hangs.free()
        assert page(db) == due
        plugin_answers._armed[0][plugin_answers.NUDGES][0]._box = object()  # type: ignore[index]
        assert page(db) == []  # a write asks now: the page leaves them for the next round


def test_a_planned_notice_is_not_claimed_before_its_words_are_there(
    nudges: dict[str, Any], hangs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = {"id": "t_CL-1", "key": "CL-1", "assignee_id": "lead"}
    monkeypatch.setattr(watchdog, "planned_members", lambda *_: [member])
    cfg = watchdog.WatchdogConfig(mode="nudge")
    late = to_iso(PLANNED_NOW - watchdog.timedelta(minutes=200))
    with closing(Database(":memory:")) as db:
        migrated(db)
        planned_world(db, ("CL-1", late))
        with write_tx(db) as tx:
            watchdog.planned_pass(tx, now=PLANNED_NOW, cfg=cfg, nudging={"pr_1"})
        ((note,),) = rows(db, "SELECT id FROM notifications LIMIT 1")
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        app: Any = SimpleNamespace(db=db, bus=None, settings=Settings.model_construct())
        hangs.hang()
        with pytest.raises(ApiError, match="has no text now"):
            routes.notification_claim(note, None, app)  # type: ignore[arg-type]
        assert rows(db, "SELECT DISTINCT claimed_at FROM notifications") == [(None,)]


def test_notices_that_wait_for_a_plugin_never_hide_the_others(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        for n in range(5):
            notice(db, n)
        with write_tx(db) as tx:
            tx.execute(
                "INSERT INTO notifications (id, code, ticket_id, recipient_id, dedupe_key, created_at)"
                " VALUES ('nt_x', 'agent_limit_exceeded', 't_1', 'lead', 'x', ?)",
                (to_iso(NOW),),
            )
        nudges["silent"] = True
        app: Any = SimpleNamespace(db=db, bus=None, settings=Settings.model_construct())
        found = routes.list_notifications(None, app, 1, 2, "all")  # type: ignore[arg-type]
        assert [n.id for n in found.notifications] == ["nt_x"]
        every = routes.list_notifications(None, app, 0, 9, "all")  # type: ignore[arg-type]
        assert [n.line for n in every.notifications][:5] == [None] * 5  # who asks for all sees them
        nudges["silent"] = False
        found = routes.list_notifications(None, app, 1, 2, "all")  # type: ignore[arg-type]
        assert [n.id for n in found.notifications] == ["nt_0", "nt_1"]


def test_a_page_has_one_second_for_all_its_notices(
    nudges: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = SimpleNamespace(now=0.0)

    def slow() -> None:
        clock.now += 0.4

    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        both = (InTime("n"), InTime("p", clock=lambda: clock.now))
        plugin_answers._armed[0][plugin_answers.NUDGES] = both  # type: ignore[index]
        for n in range(6):
            notice(db, n)
        nudges["first"] = slow
        for _ in range(4):  # no answer was slow by itself: the plugin is not blamed, ever
            assert page(db) == [("nt_0", True), ("nt_1", True)]
        assert not both[1].closed


def test_the_round_of_the_watchdog_waits_once_for_a_plugin_that_hangs_and_keeps_the_stall(
    nudges: dict[str, Any], hangs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = watchdog.WatchdogConfig(mode="nudge")
    with closing(stalled_world(monkeypatch)) as db:
        wired(SimpleNamespace(), builtin_nudges_decide="on")
        hangs.hang()
        assert watchdog.tick(db, None, now=NOW, cfg=cfg).nudged == 0
        assert rows(db, "SELECT state FROM ticket_watch") == [("stalled",)]
        assert rows(db, "SELECT count(*) FROM deliveries WHERE reason = 'stalled'") == [(0,)]


def test_a_plugin_that_decides_gets_no_reader_and_a_closed_one_is_shown(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, seen = state.db, []
    real = shadow_setup._ask

    def ask(session: Any, question: Any) -> Targeted:
        seen.append((type(session._ctx).__name__, threading.current_thread().name))
        return real(session, question)

    monkeypatch.setattr(shadow_setup, "_ask", ask)
    made = wired(state, builtin_report_decides="on")
    draft = _draft(db, monkeypatch)
    monkeypatch.setattr(reports, "SYSTEM_REPORTS_PER_DAY", 1)
    _publish(db, None, draft)
    assert len(saved(db)) == 1 and seen == [("KnownContext", "asks-release-report")]
    services = {**state.services, "report_input": None}
    found = {"release-report": Builtin("release-report", "ok")}
    assert who.who_decides(services, db, found)["release-report"] == "plugin"
    plugin_answers._armed[0]["release-report"][0].shut = True  # type: ignore[index]
    assert who.who_decides(services, db, found)["release-report"] == "too_late"
    places = plugin_answers._armed[0]["release-report"]  # type: ignore[index]
    places[0].shut, places[1].shut = False, True  # only the lists: it is not called paused
    assert who.who_decides(services, db, found)["release-report"] == "slow"
    made.close(stopped=True, deadline=0.0)
