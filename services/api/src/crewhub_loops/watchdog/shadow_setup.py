"""CL-859 W3e-2a: where the shadow of `watchdog-nudge` is made and ended (the lifespan calls these
two, nowhere else).

`make_shadow` reads the kill switch ONCE: `Settings.watchdog_shadow` is `off` by default and then
nothing is built, started or collected (the tick gets no sink). With it on, the built-in is asked
through `Session.run_targeted` on a read-only unit of work (the effective features of the project,
read on the worker's own read), never through a hook that executes."""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any, Final

from crewhub_loops.domain import shadow_tap
from crewhub_loops.domain.feature_enablement import ReaderContext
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
from crewhub_loops.domain.watchdog_shadow import FEATURE, Item, Shadow, StopReport
from crewhub_loops.hooks import nudge_views as v
from crewhub_loops.hooks.dispatch import Dispatcher, Session
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import parse_iso, to_iso

log = logging.getLogger(__name__)
# what the two wiring modules (the lifespan and the runner) may take from here: nothing that holds
# the dispatcher or its key. `test_watchdog_shadow.py` pins who imports this module and what for.
__all__ = ["end_shadow", "items_of", "make_shadow"]

# where the loader keeps the dispatcher (`hook_load.HOOKS_SERVICE_KEY`; a test pins they agree)
SERVICE_KEY = "hooks"
SESSION_MAX_AGE_S = (
    2.0  # one session answers the items of a list; enablement is read again after this
)


def reader_session(dispatcher: Dispatcher, state: Any, graph: Any) -> Session:
    """The shadow's unit of work: a READER (`ReaderContext`: it reads the effective features and
    has no transaction, no savepoint and no write scope), so a session of it refuses every
    command and every write. The guard in `test_hooks_dispatcher.py` pins this."""
    return dispatcher.session(ReaderContext(state.db, state.feature_states, graph))


def evaluator(session: Callable[[], Session]) -> Callable[[Item], Any]:
    """What the worker calls for one item: the ONE dispatch call of the shadow, on the item's own
    hook, project and facts (a test runs a real dispatcher through exactly this)."""

    def evaluate(item: Item) -> Any:
        return session().run_targeted(item.hook, FEATURE, project_id=item.project_id, **item.facts)

    return evaluate


def make_shadow(state: Any, settings: Settings) -> Shadow | None:
    """The started shadow, or None: the switch is off, the dispatcher or its graph is not there."""
    if settings.watchdog_shadow != "on":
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

    shadow = Shadow(state.db, evaluator(session))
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
