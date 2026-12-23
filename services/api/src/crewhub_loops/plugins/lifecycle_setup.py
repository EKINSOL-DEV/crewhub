"""CL-862: the built-in packages `deploy`, `releases` and `milestones` as judges of their own
feature (`domain/lifecycle.py`). The one place that asks them, through a reader that cannot
write."""

import logging
from collections.abc import Collection, Mapping
from typing import Any

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import lifecycle
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.feature_enablement import Graph, ReaderContext
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.lifecycle import AnswerError, Ask, Decider, Feature
from crewhub_loops.hooks import Dispatcher
from crewhub_loops.hooks.nudge_views import DeployFacts, MilestoneFacts, ReleaseFacts
from crewhub_loops.settings import Settings

log = logging.getLogger(__name__)

# feature -> its hook and the class of its facts
_QUESTIONS: dict[Feature, tuple[str, type[Any]]] = {
    "deploy": ("plan_deploy", DeployFacts),
    "releases": ("plan_release", ReleaseFacts),
    "milestones": ("plan_milestone", MilestoneFacts),
}


def modes(settings: Settings) -> dict[Feature, str]:
    return {
        "deploy": settings.deploy_decider,
        "releases": settings.releases_decider,
        "milestones": settings.milestones_decider,
    }


def deciding(settings: Settings) -> frozenset[str]:
    """The features whose package decides here: only these are missed when it is gone."""
    return frozenset(feature for feature, mode in modes(settings).items() if mode == "plugin")


def asker(dispatcher: Dispatcher, states: FeatureStateStore, graph: Graph, feature: Feature) -> Ask:
    hook, facts_of = _QUESTIONS[feature]

    def ask(
        reader: Reader, project_id: str, facts: Mapping[str, object]
    ) -> tuple[str | None, str | None]:
        # A reader over the caller's own transaction: it can write nothing and start no command.
        with dispatcher.session(ReaderContext(reader, states, graph)) as session:
            answer = session.run_targeted(
                hook, feature, project_id=project_id, facts=facts_of(**facts)
            )
        if answer.status != "ok":
            raise AnswerError(answer.reason or answer.status)
        value: Any = answer.value
        return (value.state if feature == "deploy" else value.action), value.refusal

    return ask


def install(
    db: Database,
    dispatcher: object,
    states: FeatureStateStore,
    settings: Settings,
    unavailable: Collection[str],
) -> None:
    """At every start. `unavailable`: the deciding packages that are missing or did not start."""
    deciders: dict[Feature, Decider] = {}
    for feature, mode in modes(settings).items():
        if mode == "core":
            continue
        decides = mode == "plugin"
        ask = None
        if isinstance(dispatcher, Dispatcher) and isinstance(dispatcher.enablement_graph, Graph):
            impls = dispatcher.registry.table.impls.get(_QUESTIONS[feature][0], ())
            if any(i.feature_id == feature for i in impls):
                ask = asker(dispatcher, states, dispatcher.enablement_graph, feature)
        if ask is not None:
            log.info("%s: the built-in package is asked (%s)", feature, mode)
        elif decides and feature in unavailable:
            log.error("%s: the built-in package is not available, new work is refused", feature)
        else:  # nothing to compare with, or a plugins folder of its own that never had it
            log.warning("%s: this plugins folder has no such package, core decides", feature)
            continue
        deciders[feature] = Decider(feature, ask, decides=decides)
    lifecycle.use(db, deciders)
