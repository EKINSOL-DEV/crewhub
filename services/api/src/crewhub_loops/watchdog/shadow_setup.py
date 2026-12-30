"""CL-859 W3e-2a: where the shadow of `watchdog-nudge` is made and ended (the lifespan calls these
three, nowhere else).

`make_shadow` reads the kill switch ONCE: `Settings.watchdog_shadow` is `off` by default and then
nothing is built, started or collected (the tick gets no sink). With it on, the built-in is asked
through `Session.run_targeted` on a read-only unit of work (the effective features of the project,
read on the worker's own read), never through a hook that executes."""

from __future__ import annotations

import dataclasses
import logging
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Final

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import plugin_answers, reports, shadow_tap
from crewhub_loops.domain import shadow_evidence as ev
from crewhub_loops.domain.ask_times import AskTimes
from crewhub_loops.domain.beside import NoAnswerError
from crewhub_loops.domain.delivery_text import one_line
from crewhub_loops.domain.feature_enablement import Graph, KnownContext, ReaderContext
from crewhub_loops.domain.in_time import LIMIT_S, InTime
from crewhub_loops.domain.report_input import ReportInput, ReportSample
from crewhub_loops.domain.shadow_evidence import PLANNED_KINDS
from crewhub_loops.domain.shadow_tap import ShadowCompose, ShadowDelivery, ShadowLost
from crewhub_loops.domain.watchdog import (
    KEYS_BUDGET,
    ShadowGrouping,
    ShadowPlanned,
    ShadowRaw,
    WatchdogConfig,
    shadow_observation_kind,
)
from crewhub_loops.domain.watchdog_shadow import (
    BUDGET_S,
    FEATURE,
    SLOW_S,
    Item,
    Shadow,
    StopReport,
    compare,
)
from crewhub_loops.hooks import nudge_views as v
from crewhub_loops.hooks.dispatch import Dispatcher, Session, Targeted
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import parse_iso, to_iso

log = logging.getLogger(__name__)
# what the two wiring modules (the lifespan and the runner) may take from here: nothing that holds
# the dispatcher or its key. `test_watchdog_shadow.py` pins who imports this module and what for.
__all__ = ["end_shadow", "items_of", "make_shadow", "wire_builtins"]

# where the loader keeps the dispatcher (`hook_load.HOOKS_SERVICE_KEY`; a test pins they agree)
SERVICE_KEY = "hooks"
SESSION_MAX_AGE_S = (
    2.0  # one session answers the items of a list; enablement is read again after this
)


def reader_session(
    dispatcher: Dispatcher, state: Any, graph: Any, known: KnownContext | None = None
) -> Session:
    """The shadow's unit of work: a READER (`ReaderContext`: it reads the effective features and
    has no transaction, no savepoint and no write scope), so a session of it refuses every
    command and every write. The guard in `test_hooks_dispatcher.py` pins this. `known`: the same
    without a reader, for a question in another thread."""
    return dispatcher.session(known or ReaderContext(state.db, state.feature_states, graph))


_REPORT = "release-report"
_COMPOSE = "compose_release_report"


def _ask(session: Session, question: Item | ReportSample) -> Targeted:
    """The single read-only call. Neither producer can select a different owner."""
    facts: Mapping[str, Any]
    if isinstance(question, ReportSample):
        if type(question.keys_only) is not bool or (
            question.keys_only and any(title for _, title in question.members)
        ):
            raise ValueError("Invalid report variant")
        hook, owner = _COMPOSE, _REPORT
        facts = {
            "facts": v.ReleaseReportFacts(
                label=question.label,
                day=question.day,
                count=question.count,
                members=question.members,
            )
        }
    else:
        hook, owner, facts = question.hook, FEATURE, question.facts
    return session.run_targeted(hook, owner, project_id=question.project_id, **facts)


def evaluator(
    session: Callable[[], Session], times: AskTimes | None = None
) -> Callable[[Item], Any]:
    """The watchdog worker asks only for watchdog items."""

    def evaluate(item: Item) -> Any:
        if not isinstance(item, Item):
            raise TypeError("Expected a watchdog item")
        start = time.monotonic()  # with the session: the second it gets later covers that too
        try:
            return _ask(session(), item)
        finally:
            if times is not None:
                times.add(ev.today(), time.monotonic() - start)

    return evaluate


def _compare_report(
    state: Any, sample: ReportSample, times: AskTimes, in_its_time: plugin_answers.InItsTime
) -> ev.Result:
    """Ask with the committed preview and compare only the branch the writer saved. The plugin is
    asked in a thread of its own, so what is enabled is read here and no reader goes along.
    `NoAnswerError`: it gave no answer in time."""
    kind = "keys_only" if sample.keys_only else "full"
    day, start = ev.today(), time.monotonic()

    def fields(value: object) -> tuple[str, str, str, str]:
        if type(value) is not v.ReleaseReportComposition:
            raise TypeError("Expected a release report")
        # Targeted checks the exact class. Recheck the fields at the receiving boundary.
        value.__post_init__()
        bullets = value.keys_only if sample.keys_only else value.bullets
        return value.title, value.summary, *reports.rendered_facts(value.lines, bullets)

    outcome: ev.Outcome
    try:
        dispatcher = state.services.get(SERVICE_KEY)
        graph = dispatcher.enablement_graph if isinstance(dispatcher, Dispatcher) else None
        if not isinstance(dispatcher, Dispatcher) or not isinstance(graph, Graph):
            outcome, digest = "missing", ""
        else:
            asked = time.monotonic()
            # Read again per publication, even for the same project in one batch.
            reader = ReaderContext(state.db, state.feature_states, graph)
            unit = KnownContext(sample.project_id, reader.enabled(sample.project_id))

            def put() -> Targeted:
                try:
                    with reader_session(dispatcher, None, None, unit) as session:
                        return _ask(session, sample)
                finally:  # one that is too late counts when it comes back, with its whole time
                    times.add(day, time.monotonic() - asked)

            outcome, digest = compare(sample.saved, in_its_time(put), fields)
    except NoAnswerError:
        raise
    except Exception:  # noqa: BLE001 - a bad view or unavailable reader costs one comparison
        outcome, digest = "error", ""
    slow = time.monotonic() - start > SLOW_S
    return ev.Result(_REPORT, _COMPOSE, kind, outcome, digest, slow, day)


def _is_busy(exc: BaseException) -> bool:
    """Another process is writing, by SQLite's own code and never by the text."""
    return getattr(exc, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_BUSY


def _failure_day() -> str:
    try:
        return ev.today()
    except Exception:  # noqa: BLE001 - a tainted batch falls back to the date of the write
        return ""


class _ReportComparison:
    """An explicit consumer for one source and one boot. No producer or timer is armed.

    Each drain handles at most one bounded batch. If persistence fails, retain only the
    counts and digests for a later flush. A clean stop certifies the drain only.
    It says nothing about agreement, observation coverage or readiness to switch.
    """

    def __init__(self, state: Any, source: ReportInput) -> None:
        self._state = state
        self._db: Database = state.db
        self._source = source
        self.times = AskTimes(_REPORT)
        self._place = InTime(_REPORT)  # one question at a time, also while one hangs
        self._lock = threading.Lock()
        self._tainted = False
        # Only known commits advance the baseline. Once lost, no batch on this boot
        # can be retried or confirmed, even if a later read succeeds.
        self._recorded: int | None = 0
        self._writing = False  # an interruption during reconciliation forbids any replay
        self._timely: bool | None = None  # set once the stop transaction commits
        self._results: list[ev.Result] = []
        self._skips: Counter[tuple[str, str]] = Counter()
        self._taints: set[tuple[ev.TaintReason, str]] = set()
        with source.claim(self._db) as take:
            self._boot = ev.start_boot(self._db, owner=_REPORT)
        self._take = take

    def _compare_batch(self) -> None:
        samples, losses = self._take()
        for (kind, reason, day), n in losses.items():
            self._skips[kind, day] += n
            self._taints.add((reason, day))
            if not day:
                # The write day is a fallback. No window may count this as complete.
                self._taints.add(("worker_failed", ""))
        if not samples:
            return
        cause: ev.TaintReason = "worker_failed"
        batch = plugin_answers.Page(self._db)  # one second for all of them together

        def in_its_time(question: Callable[[], Any]) -> Any:
            left = self._source.deadline - time.monotonic()  # a stop may leave less
            batch.plugins_waited.seconds = max(batch.plugins_waited.seconds, LIMIT_S - left)
            return self._place.ask(batch, question)

        try:
            deadline = time.monotonic() + BUDGET_S
            for sample in samples:
                if time.monotonic() >= min(deadline, self._source.deadline):
                    cause = "budget"
                    break
                result = _compare_report(self._state, sample, self.times, in_its_time)
                if result.outcome in ("missing", "error"):
                    self._taints.add(("worker_failed", result.day))
                self._results.append(result)
        except NoAnswerError as exc:  # it fell away, with the rest of the batch
            cause = "worker_hung" if exc.reason in ("too_late", "closed") else "worker_failed"
        except Exception:  # noqa: BLE001 - a failed clock or comparison costs the suffix
            cause = "worker_failed"
        finally:
            # Only the completed prefix has an outcome. Account for the rest even
            # when the dispatcher propagates SystemExit or KeyboardInterrupt.
            if len(self._results) < len(samples):
                day = _failure_day()
                self._taints.add((cause, day))
                for sample in samples[len(self._results) :]:
                    self._skips["keys_only" if sample.keys_only else "full", day] += 1

    def drain(self) -> int | None:
        """Return the number of committed outcomes including skips, or None on a blocked drain."""
        if self._state.db is not self._db or not self._lock.acquire(blocking=False):
            return None
        try:
            if self._timely is not None:
                return 0 if self._timely else None
            return self._drain()
        finally:
            self._lock.release()

    def _drain(self) -> int | None:
        if self._writing:
            return None
        if not (self._results or self._skips):
            self._compare_batch()
        total = len(self._results) + self._skips.total()
        if (total or self._taints) and not self._flush():
            return None
        return total

    def finish(self, *, deadline: float) -> bool:
        """Seal immediately, then try without waiting. Retry within the original deadline.

        Once the last producer returns, at most one retained batch and one queue remain.
        No boot can stop clean after an earlier taint, even if every flush later succeeds.
        """
        if self._state.db is not self._db or not self._source.seal(deadline):
            return False
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._timely is not None:
                if self._taints:
                    self._flush()  # only a late stop's failed taint write can remain
                return self._timely
            if self._results or self._skips:
                self._in_time()
                if not self._flush():
                    return False
            self._in_time()
            if self._drain() is None or self._tainted:
                return False
            expected = self._source.expected
            if expected != self._recorded:
                # A callback or a dequeued batch disappeared before it could be counted.
                self._blocked("worker_failed")
                self._flush()
                return False
            self._in_time()
            if not self._flush(stopping=True):
                return False
            # The stop itself may have committed too late. Leave it unconfirmed until
            # a separate write attests to that stop after checking the original deadline.
            self._timely = False
            self._in_time()
            if not self._db.lock.acquire(blocking=False):
                self._blocked("write_busy")
                return False
            try:
                ev.confirm_report_drain(self._db, self._boot, expected, self._in_time)
            finally:
                self._db.lock.release()
            self._timely = True
            return True
        except Exception:  # noqa: BLE001 - a failed clock or missed deadline ends the attempt
            self._blocked("stopped_early")
            if self._timely is False:
                self._flush()
            return False
        except BaseException:
            # An interrupt can land after the stop committed, during the final
            # time check. Leave the disqualification for the next finish.
            if not self._taints:
                self._blocked("stopped_early")
            raise
        finally:
            self._lock.release()

    def _in_time(self) -> bool:
        if not time.monotonic() < self._source.deadline:
            raise TimeoutError
        return True

    def _unchanged(self) -> bool:
        """Only retry an unacknowledged write if the prior durable totals still match."""
        if self._recorded is None:
            return False
        try:
            progress = ev.report_progress(self._db, self._boot)
        except Exception:  # noqa: BLE001 - an uncertain outcome cannot be replayed
            return False
        return progress.outcomes + progress.taints == self._recorded and progress.stopped == (
            self._timely is not None
        )

    def _flush(self, *, stopping: bool = False) -> bool:
        if self._writing:
            return False
        receipt = ev.BatchReceipt()
        # Busy loses nothing: the batch is kept for the next round, so it only counts. A stop
        # that cannot write what is left still ends without its confirmation.
        if not self._db.lock.acquire(blocking=False):
            self.times.busy()
            return False
        try:
            self._writing = True
            ev.record_batch(
                self._db,
                self._boot,
                self._results,
                [(_REPORT, reason, day) for reason, day in self._taints],
                [(_REPORT, _COMPOSE, kind, day, n) for (kind, day), n in self._skips.items()],
                owner=_REPORT,
                require_open=self._timely is None,
                stop=self._in_time if stopping else False,
                receipt=receipt,
            )
        except BaseException as exc:
            if receipt.committed or not self._unchanged():
                # COMMIT may have preceded an interrupted receipt. Discard the
                # batch without guessing how much of it reached the database.
                self._retire_batch(committed=receipt.committed)
                self._tainted = True
                if stopping:
                    self._timely = False
                self._blocked("worker_failed")
            elif _is_busy(exc):
                self.times.busy()
            else:
                self._blocked("write_failed")
            self._writing = False
            if not isinstance(exc, Exception):
                raise
            return False
        else:
            self._retire_batch(committed=True)
            self._writing = False
            return True
        finally:
            self._db.lock.release()

    def _retire_batch(self, *, committed: bool) -> None:
        if not committed:
            self._recorded = None
        elif self._recorded is not None:
            self._recorded += len(self._results) + self._skips.total() + len(self._taints)
        self._tainted |= bool(self._taints)
        self._results.clear()
        self._skips.clear()
        self._taints.clear()

    def _blocked(self, reason: ev.TaintReason) -> None:
        # One entry per cause even if the same batch remains blocked for days.
        if not any(previous == reason for previous, _day in self._taints):
            self._taints.add((reason, _failure_day()))


def make_shadow(state: Any, settings: Settings) -> Shadow | None:
    """The started shadow, or None: the switch is off, the dispatcher or its graph is not there."""
    if settings.watchdog_shadow != "on":
        return None
    if settings.builtin_nudges_decide == "on":
        log.warning("watchdog shadow: off, the plugin decides itself: nothing to compare with")
        return None
    dispatcher = state.services.get(SERVICE_KEY)
    graph = getattr(dispatcher, "enablement_graph", None)
    if not isinstance(dispatcher, Dispatcher) or graph is None:
        log.warning("watchdog shadow: off, the hooks are not loaded")
        if isinstance(dispatcher, Dispatcher):  # ON was asked: the line never says `off`
            dispatcher.shadow_report = ("failed", 0, 1)
        return None
    held: dict[str, Any] = {"session": None, "at": 0.0}

    def session() -> Session:
        now = time.monotonic()
        if held["session"] is None or now - held["at"] > SESSION_MAX_AGE_S:
            held["session"] = reader_session(dispatcher, state, graph)
            held["at"] = now
        return held["session"]  # type: ignore[no-any-return]

    times = AskTimes(FEATURE)
    shadow = Shadow(state.db, evaluator(session, times))
    shadow.times = times
    if not shadow.start():  # nothing runs: say so on the shutdown line, arm nothing
        dispatcher.shadow_report = ("failed", 0, 1)
        return None
    cfg = WatchdogConfig.from_settings(settings)
    # the render sites (a stall's line, the notices) hand over what they rendered
    shadow_tap.arm(tap_sink(shadow, cfg), shadow.lost, shadow)
    return shadow


SHUTDOWN_BUDGET_S = 2.0  # the WHOLE of an ON shutdown, producers and shadow: the server's own stop
# allowance is short (3 s for requests, 5 s for the whole exit), so nothing here may spend more


def end_shadow(
    shadow: Shadow | None,
    state: Any,
    stop_producers: Callable[[float], bool] | None = None,
    *,
    cutoff: float = float("inf"),
) -> StopReport | None:
    """Stop the producers, then the shadow, inside ONE deadline, and put the end state where the
    shutdown line reads it. Never raises.

    `stop_producers(deadline)` stops whatever makes what the shadow compares (the watchdog) and says
    whether it did within the deadline; one that did not leaves the boot tainted (fail closed): a
    tick may still be running, so what the shadow saw is not known to be everything. With no
    shadow nothing here runs at all (the lifespan's own order is then the old one)."""
    if shadow is None:
        return None
    deadline = min(cutoff, time.monotonic() + SHUTDOWN_BUDGET_S)
    if stop_producers is not None:
        try:
            stopped = stop_producers(deadline)
        except Exception:  # noqa: BLE001 - the shutdown goes on
            stopped = False
        if not stopped:
            shadow.taint("stopped_early")
    # the tap stays armed through the stop: an offer that comes after it began is counted
    # (`stopped_early`), and it is cleared only when the stop is over
    try:
        now = time.monotonic()
        report = shadow.stop(max(0.0, min(cutoff - now, max(0.05, deadline - now))))
    except Exception:  # noqa: BLE001 - the shutdown goes on
        log.warning("watchdog shadow: the stop failed")
        report = None
    times = getattr(shadow, "times", None)
    if times is not None:
        times.say()
    shadow_tap.disarm(shadow)
    dispatcher = state.services.get(SERVICE_KEY)
    if isinstance(dispatcher, Dispatcher):
        if report is None:  # it was on, and its end is unknown: never "off", never "stopped"
            dispatcher.shadow_report = ("hung", 0, 1)
        elif not report.ran:
            dispatcher.shadow_report = ("failed", 0, 1)
        else:
            dispatcher.shadow_report = (
                "hung" if report.worker_alive else "stopped",
                report.skipped,
                1 if report.tainted else 0,
            )
    return report


HOOK_OBSERVATION = "on_observation"


def _iso(value: datetime | None) -> str | None:
    return None if value is None else to_iso(value)


# THE normaliser's list, and the only one: the fields of an answer that are NOT compared. A field
# is on it ONLY when core does not have
# that field or names it differently: never because the two values differ. Machine-readable
# (class, field, why); the owner's window
# card prints these names literally. Every other difference between the two answers is a `differ`,
# a test pins that.
IGNORED_FIELDS: Final[tuple[tuple[str, str, str], ...]] = (
    (
        "Decline",
        "reason",
        "core's decision table answers a bare no: it has no reason word to compare with",
    ),
    (
        "Deny",
        "reason",
        "core's mode gate answers yes or no: it has no reason word to compare with",
    ),
)


def normalise(answer: object) -> object:
    """The built-in's answer with the fields of `IGNORED_FIELDS` set to their blank, nothing else
    touched."""
    for cls, field, _why in IGNORED_FIELDS:
        if type(answer).__name__ == cls and dataclasses.is_dataclass(answer):
            return dataclasses.replace(answer, **{field: ""})  # type: ignore[type-var]
    return answer


def delivery_item(raw: ShadowDelivery) -> Item:
    """The question `delivery_check` is asked when core revalidates a queued nudge or notice by the
    mode, and core's own answer (it went on, or it did not). A `Deny`'s reason is a word core's
    mode gate does not have (it answers yes or no): it is on `IGNORED_FIELDS`."""
    view = v.DeliveryFacts(
        reason=raw.reason,
        ticket_key=raw.ticket_key,
        now=to_iso(raw.now),
        mode=raw.mode,  # type: ignore[arg-type]
        gate=None,
    )
    return Item(
        hook="delivery_check",
        kind=raw.reason,
        facts={"facts": view},
        core=v.Allow() if raw.core_allowed else v.Deny(reason=""),
        project_id=raw.project_id,
        norm=normalise,
    )


def compose_item(raw: ShadowCompose) -> Item:
    """The question `compose_nudge` is asked for one rendered line, and core's own answer: the one
    message it made (its text, recipient and the keys it carried), or nothing when the function
    returned None. The built-in may group differently: its answer then differs by count."""
    members = tuple(
        v.NoticeMember(
            ticket_key=key, reminder=reminder, quiet_since=quiet, subtasks=kids, recipient=None
        )
        for key, reminder, quiet, kids in raw.members
    )
    view = v.ComposeInput(
        kind=raw.kind,  # type: ignore[arg-type]
        now=to_iso(raw.now),
        prefix=raw.prefix,
        link=raw.link,
        recipient=raw.recipient,
        members=members,
        who=raw.who,
        delivery_id=raw.delivery_id,
        code=raw.code,
        detail=raw.detail,
        minutes=raw.minutes,
        threshold_min=raw.threshold_min,
        holders=raw.holders,
        max_keys_chars=KEYS_BUDGET,
        created_at=raw.created_at,
        blocked_names=raw.blocked_names,
        episode_valid=raw.episode_valid,
        stalled_delivery=raw.stalled_delivery,
    )
    groups = (
        ()
        if raw.core_text is None
        else (
            v.ComposedGroup(
                recipient=raw.recipient,
                ticket_keys=tuple(m.ticket_key for m in members),
                text=raw.core_text,
            ),
        )
    )
    return Item(
        hook="compose_nudge",
        kind=raw.kind,
        facts={"input": view},
        core=v.Composition(groups=groups),
        project_id=None,
    )


def grouping_item(raw: ShadowGrouping) -> Item:
    """Ask once about the entire unpartitioned batch. At this boundary neither side has
    rendered a line. Keep the exact group count, recipients, order and multiplicity."""
    view = v.ComposeInput(
        kind=raw.kind,  # type: ignore[arg-type]
        now=to_iso(raw.now),
        prefix="",
        link="",
        recipient=raw.recipient,
        members=tuple(
            v.NoticeMember(
                ticket_key=key,
                reminder=0,
                quiet_since=None,
                subtasks=None,
                recipient=lead,
                project=project,
                delivery_id=delivery,
            )
            for key, lead, project, delivery in raw.members
        ),
        who="",
        delivery_id=None,
        code=None,
        detail=None,
        minutes=0,
        threshold_min=0,
        holders=(),
        max_keys_chars=KEYS_BUDGET,
        grouping_only=True,
    )
    groups = tuple(
        v.ComposedGroup(recipient=recipient, ticket_keys=keys, text="")
        for recipient, keys in raw.groups
    )
    return Item(
        hook="compose_nudge",
        kind=f"group_{raw.kind}",
        facts={"input": view},
        core=v.Composition(groups=groups),
    )


class UnknownPlannedKindError(ValueError):
    """The pass cannot be compared under a known set of coverage levels."""


def planned_kind(raw: ShadowPlanned) -> str:
    """Keep the pass's own coverage and any observable early levels in one counter."""
    due = raw.agent or raw.coordinator
    base = "planned" if due else "planned_held"
    if not raw.early_kinds:
        return base if due or raw.early_agent or raw.early_coordinator else "planned_idle"
    try:
        return PLANNED_KINDS[(base, *raw.early_kinds)]
    except KeyError:
        raise UnknownPlannedKindError from None


def planned_item(raw: ShadowPlanned) -> Item:
    """The question `on_planned_scan` is asked for one Planned pass, installation wide, and core's
    own answer: the (ticket, notice) pairs it made a notice for. The candidates are the tickets
    core found due and tellable (its SQL and the `told` records are core's, not the built-in's);
    the built-in decides the threshold, the window and the one-per-recipient reservation."""
    cands: list[v.PlannedCandidate] = []
    for level, rows, threshold in (
        ("agent", (*raw.agent, *raw.early_agent), raw.agent_min),
        ("coordinator", (*raw.coordinator, *raw.early_coordinator), raw.coordinator_min),
    ):
        for key, since, recipient in rows:
            at, waiting = raw.windows.get(recipient, (None, False))
            cands.append(
                v.PlannedCandidate(
                    ticket_key=key,
                    level=level,  # type: ignore[arg-type]
                    recipient=recipient,
                    waiting_min=int((raw.now - parse_iso(since)).total_seconds() // 60),
                    threshold_min=threshold,
                    window_min=raw.window_min,
                    last_notice_at=at,
                    notice_waiting=waiting,
                )
            )
    made = [
        v.EligibleItem(ticket_key=c.ticket_key, level=c.level)
        for c in cands
        if (c.ticket_key, c.level) in raw.made
    ]
    return Item(
        hook="on_planned_scan",
        kind=planned_kind(raw),
        facts={"batch": v.PlannedBatch(now=to_iso(raw.now), candidates=tuple(cands))},
        core=v.Eligibility(items=tuple(made)),
    )


def to_item(
    raw: ShadowRaw | ShadowPlanned | ShadowCompose | ShadowGrouping | ShadowDelivery,
    cfg: WatchdogConfig,
) -> Item:
    """The question `on_observation` is asked for one ticket, and core's own answer.

    An open stall has the same question whether core held, nudged or escalated. Only the
    comparison sees core's answer. `onset_attention` is its own case: core opens the attention
    state and, in mode nudge, tells the coordinator whatever `may_nudge` says, so the answer to
    compare is a decline; the notice's words are `compose_nudge`'s case (W3e-2c)."""
    if isinstance(raw, ShadowPlanned):
        return planned_item(raw)
    if isinstance(raw, ShadowCompose):
        return compose_item(raw)
    if isinstance(raw, ShadowGrouping):
        return grouping_item(raw)
    if isinstance(raw, ShadowDelivery):
        return delivery_item(raw)
    f, g, action = raw.facts, raw.gate, raw.decision.action
    last = g["last_stall_nudge_at"]
    gate = v.SendGate(
        open_delivery=g["open_delivery"],
        last_stall_nudge_at=None if last is None else to_iso(last),
        agent_nudges_last_hour=g["agent_nudges_last_hour"],
        tick_nudges=g["tick_nudges"],
        agent_cap_per_hour=f.cfg.agent_cap_per_hour,
        tick_cap=f.cfg.tick_cap,
        joins_group=g["joins_group"],
        group_full=g["group_full"],
    )
    view = v.ObservationFacts(
        ticket_key=raw.ticket_key,
        now=to_iso(f.now),
        observed="none" if action in ("nudge", "escalate") else action,
        mode=f.cfg.mode,
        state=f.state,
        verdict=f.verdict.kind,
        last_activity=to_iso(f.last_activity),
        unattended_since=_iso(f.unattended_since),
        detected_at=_iso(f.detected_at),
        nudges=f.nudges,
        last_nudge_at=_iso(f.last_nudge_at),
        nudge_delivery_state=f.nudge_delivery_state,
        nudge_delivery_updated_at=_iso(f.nudge_delivery_updated_at),
        escalated=f.escalated,
        gate=gate,
        max_nudges=f.cfg.max_nudges,
        renudge_min=f.cfg.renudge_min,
        escalate_after_nudge_min=f.cfg.escalate_after_nudge_min,
    )
    core: object
    if action == "onset_stalled":
        core = v.Intervene(kind="nudge") if raw.decision.nudge else v.Decline(reason="")
    elif action in ("nudge", "escalate"):
        core = v.Intervene(kind=action)
    else:
        core = v.Decline(reason="")
    return Item(
        hook=HOOK_OBSERVATION,
        kind=shadow_observation_kind(f, action),
        facts={"facts": view},
        core=core,
        project_id=raw.project_id,
        norm=normalise,
    )


def _what_of(raw: object) -> tuple[str, str]:
    """(hook, kind) of a raw record, for counting one that could not be built."""
    if isinstance(raw, ShadowRaw):
        return HOOK_OBSERVATION, shadow_observation_kind(raw.facts, raw.decision.action)
    if isinstance(raw, ShadowPlanned):
        try:
            return "on_planned_scan", planned_kind(raw)
        except UnknownPlannedKindError:
            return "on_planned_scan", "planned_unknown"
    if isinstance(raw, ShadowCompose):
        return "compose_nudge", str(raw.kind)
    if isinstance(raw, ShadowGrouping):
        return "compose_nudge", f"group_{raw.kind}"
    if isinstance(raw, ShadowDelivery):
        return "delivery_check", str(raw.reason)
    action = getattr(getattr(raw, "decision", None), "action", "other")
    return "on_observation", str(action)


def items_of(
    sink: list[Any], cfg: WatchdogConfig, lost: Callable[[str, str], None] | None = None
) -> list[Item]:
    """The tick's raw list as the shadow's items. What could not be built (or was already lost on
    the producer's side) is never silent: `lost(hook, kind)` counts it and taints the boot."""
    out: list[Item] = []
    for raw in sink:
        try:
            if isinstance(raw, ShadowLost):
                if lost is not None:
                    lost(raw.hook, raw.kind)
                continue
            out.append(to_item(raw, cfg))
        except Exception:  # noqa: BLE001 - the shadow is never worth a tick
            if lost is not None:
                lost(*_what_of(raw))
    return out


def tap_sink(shadow: Shadow, cfg: WatchdogConfig) -> Callable[[object], None]:
    """What the render taps hand to: one record at a time to the shadow, a loss counted."""

    def hand(raw: object) -> None:
        for one in items_of([raw], cfg, shadow.lost):
            shadow.submit([one])

    return hand


# ---- CL-859: a built-in plugin that decides, and the start of the report comparison -------------

_LINE_LIMIT = 4_000  # characters of one line core types or shows, whoever made it


def _one_message(answer: v.Composition, raw: ShadowCompose) -> str | None:
    """The one line of a composition: exactly one message, to the recipient core named, in one
    plain line. Anything else is no answer."""
    if len(answer.groups) != 1:
        return None
    (group,) = answer.groups
    text = group.text
    usable = (
        type(group) is v.ComposedGroup
        and group.recipient == raw.recipient
        and type(text) is str
        and 0 < len(text) <= _LINE_LIMIT
        and one_line(text) == text
    )
    return text if usable else None


def _in_cores_words(question: object, answer: object) -> object | None:
    """The answer as the plain value the caller in `domain/` waits for. The dispatcher checked its
    class; None: core cannot use it."""
    if isinstance(question, reports.Publication) and type(answer) is v.ReleaseReportComposition:
        answer.__post_init__()
        return plugin_answers.ReportText(
            title=answer.title,
            summary=answer.summary,
            lines=answer.lines,
            bullets=answer.bullets,
            keys_only=answer.keys_only,
        )
    if isinstance(question, ShadowDelivery):
        return {v.Allow: True, v.Deny: False}.get(type(answer))
    if isinstance(question, ShadowCompose) and type(answer) is v.Composition:
        return _one_message(answer, question)
    if isinstance(question, ShadowPlanned) and type(answer) is v.Eligibility:
        return frozenset((i.ticket_key, i.level) for i in answer.items)
    if isinstance(question, ShadowRaw) and type(answer) is v.Intervene:
        return answer.kind if answer.kind in ("nudge", "escalate") else None
    return None


def _decider(state: Any, cfg: WatchdogConfig) -> plugin_answers.Ask:
    """Ask the plugin a question of `domain/`. It is asked in a thread of its own, so what is
    enabled is read here and no reader goes along: the answer is a value and nothing it can do
    writes."""

    def ask(raw: object, in_its_time: plugin_answers.InItsTime) -> object | None:
        question: Item | ReportSample
        if isinstance(raw, reports.Publication):
            question = ReportSample(
                project_id=raw.project_id,
                label=raw.label,
                day=raw.day,
                count=raw.count,
                members=raw.members,
                keys_only=False,
                saved=("", "", "", ""),
            )
        elif isinstance(raw, ShadowRaw | ShadowPlanned | ShadowCompose | ShadowDelivery):
            question = to_item(raw, cfg)
        else:
            return None
        dispatcher = state.services.get(SERVICE_KEY)
        if not isinstance(dispatcher, Dispatcher):
            return None
        graph = dispatcher.enablement_graph
        if not isinstance(graph, Graph):
            return None
        project_id = question.project_id
        reader = ReaderContext(state.db, state.feature_states, graph)
        enabled = () if project_id is None else reader.enabled(project_id)
        unit = KnownContext(project_id or "", enabled)

        def put() -> Targeted:
            with reader_session(dispatcher, None, None, unit) as session:
                return _ask(session, question)

        answer: Targeted = in_its_time(put)
        return _in_cores_words(raw, answer.value) if answer.status == "ok" else None

    return ask


class Builtins:
    """What the lifespan holds of this: the input of the report comparison (None: not compared),
    a `tick` for the watchdog's round, and `close`. It holds no way to reach a plugin."""

    def __init__(self, state: Any, settings: Settings) -> None:
        self.report_input: ReportInput | None = None
        self._comparison: _ReportComparison | None = None
        self._closed = self._finished = False
        by_plugin = {
            plugin_answers.NUDGES: settings.builtin_nudges_decide,
            plugin_answers.REPORTS: settings.builtin_report_decides,
        }
        self.decide = frozenset(feature for feature, how in by_plugin.items() if how == "on")
        if self.decide:
            ask = _decider(state, WatchdogConfig.from_settings(settings))
            plugin_answers.arm(
                self.decide,
                lambda raw, in_its_time: None if self._closed else ask(raw, in_its_time),
                self,
            )
            log.info("built-in plugins that decide: %s", ", ".join(sorted(self.decide)))
        if settings.builtin_report_shadow == "on":
            self._compare_reports(state)

    def _compare_reports(self, state: Any) -> None:
        if _REPORT in self.decide:
            log.warning("report comparison: off, the plugin decides itself: nothing to compare")
            return
        try:
            source = ReportInput(state.db)
            self._comparison = _ReportComparison(state, source)
            self.report_input = source
        except Exception as exc:  # noqa: BLE001 - a comparison never stops a start
            log.warning("report comparison: off, it could not start (%s)", type(exc).__name__)

    def tick(self) -> None:
        """Compare the reports saved since the last round. Never raises."""
        if self._comparison is None:
            return
        try:
            self._comparison.drain()
        except Exception as exc:  # noqa: BLE001 - never worth a tick
            log.warning("report comparison: a round failed (%s)", type(exc).__name__)

    def close(self, *, stopped: bool, deadline: float) -> None:
        """With the watchdog's own stop, once or more. `stopped`: its threads have ended. If one
        still runs, the features stay handed over with no answer, so that core's own rules cannot
        take a last turn."""
        self._closed = True
        if stopped:
            plugin_answers.disarm(self)
        if self._comparison is None or self._finished:
            return
        self._comparison.times.say()
        self._finished = stopped  # a later call can still finish what a running thread held up
        try:
            clean = stopped and self._comparison.finish(deadline=deadline)
        except Exception:  # noqa: BLE001 - the shutdown goes on
            clean = False
        log.info("report comparison: stopped%s", "" if clean else ", this run does not count")


def wire_builtins(state: Any, settings: Settings) -> Builtins | None:
    """What the settings switch on, or None: all of them are off by default and then nothing is
    made, armed or collected."""
    switches = (
        settings.builtin_nudges_decide,
        settings.builtin_report_decides,
        settings.builtin_report_shadow,
    )
    return Builtins(state, settings) if "on" in switches else None
