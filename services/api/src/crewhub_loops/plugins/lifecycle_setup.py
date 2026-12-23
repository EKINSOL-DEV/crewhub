"""CL-862: the built-in packages `deploy`, `releases` and `milestones` as judges of their own
feature (`domain/lifecycle.py`). The one place that asks them, through a reader that cannot
write.

They decide all three or none. The row `SINCE` in `meta` says that a start has handed them over; no
start without it hands over one or two:
- the first start with `CHL_LIFECYCLE_DECIDER=plugin` hands them over when all three packages can be
  asked. If one cannot, no row is written and core decides all three;
- a later start finds the row: a package that is gone then stops the new work of its own feature;
- `core` takes the row away, and core decides all three."""

import logging
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import lifecycle
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_enablement import Graph, KnownContext, ReaderContext
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.lifecycle import AnswerError, Ask, Decider, Feature, Later
from crewhub_loops.hooks import Dispatcher
from crewhub_loops.hooks.nudge_views import DeployFacts, MilestoneFacts, ReleaseFacts
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)

# feature -> its hook and the class of its facts
_QUESTIONS: dict[Feature, tuple[str, type[Any]]] = {
    "deploy": ("plan_deploy", DeployFacts),
    "releases": ("plan_release", ReleaseFacts),
    "milestones": ("plan_milestone", MilestoneFacts),
}


SINCE = "lifecycle_packages_decide_since"


@dataclass(frozen=True)
class HandOver:
    """What this start made of `CHL_LIFECYCLE_DECIDER=plugin`."""

    since: str | None  # the three were handed over at this moment; None: they were not
    not_ready: tuple[Feature, ...] = ()  # these cannot be asked now
    paused: tuple[Feature, ...] = ()  # of those: new work waits. For the others core decides


def modes(settings: Settings, *, handed_over: bool) -> dict[Feature, str]:
    if handed_over:
        return dict.fromkeys(lifecycle.FEATURES, "plugin")
    return {
        "deploy": settings.deploy_decider,
        "releases": settings.releases_decider,
        "milestones": settings.milestones_decider,
    }


def handed_over_since(db: Database, settings: Settings) -> str | None:
    """Since when the packages decide, by an earlier start. Asked before any package is loaded."""
    if settings.lifecycle_decider != "plugin":
        return None
    row = db.query_one("SELECT value FROM meta WHERE key = ?", (SINCE,))
    return None if row is None else str(row["value"])


def hand_over(
    db: Database,
    dispatcher: object,
    settings: Settings,
    since: str | None,
    unavailable: Collection[str],
) -> HandOver | None:
    """The one act for the three, once at every start, after the packages were loaded. `since`: what
    `handed_over_since` said. `unavailable`: as for `install`. None: core decides, as the setting
    says."""
    if settings.lifecycle_decider != "plugin":
        if db.query_one("SELECT 1 FROM meta WHERE key = ?", (SINCE,)) is not None:
            with db.write() as conn:
                conn.execute("DELETE FROM meta WHERE key = ?", (SINCE,))
            log.info("Deploy, Releases and Milestones: the server decides all three again")
        return None
    not_ready = tuple(f for f in lifecycle.FEATURES if _graph_of(dispatcher, f) is None)
    if since is not None:
        return HandOver(since, not_ready, tuple(f for f in not_ready if f in unavailable))
    if not_ready:
        log.error(
            "Deploy, Releases and Milestones were NOT handed to their packages: %s cannot be asked."
            " The server decides all three itself, as before. Set CHL_LIFECYCLE_DECIDER back to"
            " core NOW: otherwise a later restart can hand them over when nobody is there",
            ", ".join(not_ready),
        )
        return HandOver(None, not_ready)
    with db.write() as conn:
        now = now_iso()
        conn.execute(  # the first moment stays, whatever was written meanwhile
            "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO NOTHING",
            (SINCE, now, now),
        )
    log.info("Deploy, Releases and Milestones: their packages decide all three from now on")
    return HandOver(handed_over_since(db, settings))


def _graph_of(dispatcher: object, feature: Feature) -> Graph | None:
    """The graph to ask this package with; None: it is not there or did not start."""
    if not isinstance(dispatcher, Dispatcher) or not isinstance(dispatcher.enablement_graph, Graph):
        return None
    impls = dispatcher.registry.table.impls.get(_QUESTIONS[feature][0], ())
    return dispatcher.enablement_graph if any(i.feature_id == feature for i in impls) else None


def asker(
    dispatcher: Dispatcher, states: FeatureStateStore, graph: Graph, feature: Feature
) -> tuple[Ask, Later]:
    hook, facts_of = _QUESTIONS[feature]

    def put(
        unit: ReaderContext | KnownContext, project_id: str, facts: Any
    ) -> tuple[str | None, str | None]:
        with dispatcher.session(unit) as session:
            answer = session.run_targeted(hook, feature, project_id=project_id, facts=facts)
        if answer.status != "ok":
            raise AnswerError(answer.reason or answer.status)
        value: Any = answer.value
        try:
            value.__post_init__()  # its words are core's own: they may go to the log
        except ValueError as exc:
            raise AnswerError("malformed") from exc
        return (value.state if feature == "deploy" else value.action), value.refusal

    def ask(
        reader: Reader, project_id: str, facts: Mapping[str, object]
    ) -> tuple[str | None, str | None]:
        # A reader over the caller's own transaction: it can write nothing and start no command.
        return put(ReaderContext(reader, states, graph), project_id, facts_of(**facts))

    def later(
        reader: Reader, project_id: str, facts: Mapping[str, object]
    ) -> Callable[[], tuple[str | None, str | None]]:
        # The reader is not kept: by the time of the question it is somebody else's transaction.
        unit = KnownContext(project_id, ReaderContext(reader, states, graph).enabled(project_id))
        made = facts_of(**facts)
        return lambda: put(unit, project_id, made)

    return ask, later


def install(
    db: Database,
    dispatcher: object,
    states: FeatureStateStore,
    modes: Mapping[Feature, str],
    unavailable: Collection[str],
) -> None:
    """At every start. `unavailable`: the deciding packages that are missing or did not start."""
    deciders: dict[Feature, Decider] = {}
    for feature, mode in modes.items():
        if mode == "core":
            continue
        decides = mode == "plugin"
        ask = later = None
        graph = _graph_of(dispatcher, feature)
        if graph is not None and isinstance(dispatcher, Dispatcher):
            ask, later = asker(dispatcher, states, graph, feature)
        if ask is not None:
            log.info("%s: the built-in package is asked (%s)", feature, mode)
        elif decides and feature in unavailable:
            log.error("%s: the built-in package is not available, new work is refused", feature)
        else:  # nothing to compare with, or a plugins folder of its own that never had it
            log.warning("%s: this plugins folder has no such package, core decides", feature)
            continue
        deciders[feature] = Decider(feature, ask, decides=decides, later=later)
    lifecycle.use(db, deciders)
