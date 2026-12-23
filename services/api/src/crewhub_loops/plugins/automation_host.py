"""The bundled `automations` plugin as the decider of the rules (`CHL_AUTOMATIONS_PLUGIN`).

- `off` (the default): core plans, the plugin is not asked.
- `compare`: core plans and acts. When the write is over the plugin is asked the same question
  (`domain/beside.py`), and the outcomes are counted in the log.
- `on`: the plugin plans. Core compares the whole answer with the stored rules before it acts."""

import logging
import threading
import time
from collections import Counter

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automation_decider as decider
from crewhub_loops.domain import automations as rules
from crewhub_loops.domain.beside import Beside, NoAnswerError, Question
from crewhub_loops.domain.feature_enablement import Graph, KnownContext, ReaderContext
from crewhub_loops.domain.feature_inventory import AUTOMATIONS_ID
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.in_time import InTime
from crewhub_loops.domain.tx import Tx
from crewhub_loops.hooks import Dispatcher
from crewhub_loops.hooks.nudge_views import AutomationFacts
from crewhub_loops.plugins import automation_compare as compared

log = logging.getLogger(__name__)
HOOK = "plan_automations"
REPORT_EVERY_S = 3600.0
_NOTHING = rules.EventView("created", 0, "")
_NOBODY = rules.ProjectView(None, frozenset(), {}, frozenset())


class AutomationHost:
    def __init__(self, dispatcher: Dispatcher, states: FeatureStateStore, *, decides: bool) -> None:
        self._dispatcher = dispatcher
        self._states = states
        self.decides = decides
        self._lock = threading.Lock()
        self._counts: Counter[str] = Counter()
        self._reported = time.monotonic()
        self.beside = Beside(AUTOMATIONS_ID)
        self.in_time = InTime(AUTOMATIONS_ID)

    @property
    def available(self) -> bool:
        found = self._dispatcher.registry.table.impls.get(HOOK, ())
        return not self.in_time.shut and any(impl.feature_id == AUTOMATIONS_ID for impl in found)

    @property
    def resting(self) -> bool:
        return self.decides and self.in_time.closed

    def _known(self, tx: Tx, project_id: str) -> KnownContext | None:
        """What is enabled now. The transaction itself never goes along to another thread."""
        graph = self._dispatcher.enablement_graph
        if not isinstance(graph, Graph):
            return None
        effective = ReaderContext(tx, self._states, graph).enabled(project_id)
        return KnownContext(project_id, effective)

    def _put(
        self, unit: KnownContext, project_id: str, asked: compared.Question
    ) -> tuple[str, str]:
        with self._dispatcher.session(unit) as session:

            def ask(facts: AutomationFacts) -> object:
                found = session.run_targeted(
                    HOOK, AUTOMATIONS_ID, project_id=project_id, facts=facts
                )
                return found.value if found.status == "ok" else None

            return compared.judged(asked, ask)

    def accepts(self, rule: rules.RuleView) -> bool:
        """Every rule the validator stored is one the plugin can be asked about."""
        ticket = rules.TicketView("", "", "", "", "", frozenset(), "", "user")
        return compared.question([rule], _NOTHING, ticket, _NOBODY) is not None

    def check(
        self,
        tx: Tx,
        project_id: str,
        enabled: list[rules.RuleView],
        event: rules.EventView,
        ticket: rules.TicketView,
        project: rules.ProjectView,
    ) -> None:
        asked = compared.question(enabled, event, ticket, project)
        outcome = "refused" if asked is None else self._in_time(tx, project_id, asked)
        self._count(outcome)
        if outcome != "match":
            raise decider.UndecidedError(outcome)

    def _in_time(self, tx: Tx, project_id: str, asked: compared.Question) -> str:
        try:
            unit = self._known(tx, project_id)
            if unit is None:
                return "unavailable"
            return self.in_time.ask(tx, lambda: self._put(unit, project_id, asked))[0]
        except NoAnswerError as exc:
            return exc.reason
        except Exception:  # noqa: BLE001 - what is enabled could not be read: no answer
            return "unavailable"

    def compare(
        self,
        tx: Tx,
        project_id: str,
        enabled: list[rules.RuleView],
        event: rules.EventView,
        ticket: rules.TicketView,
        project: rules.ProjectView,
    ) -> None:
        """Core has already decided. Only noted here; asked when the write is over."""

        def make() -> Question:
            asked = compared.question(enabled, event, ticket, project)
            unit = self._known(tx, project_id)

            def ask() -> str:
                outcome, words = "refused" if asked is None else "unavailable", ""
                if asked is not None and unit is not None:
                    outcome, words = self._put(unit, project_id, asked)
                self._count(outcome)
                if not words:
                    raise NoAnswerError(outcome)
                return words

            core = "not_asked" if asked is None else compared.words(asked.expected)
            return Question(event.type, core, ask)

        self.beside.note(tx.beside, make)

    def _count(self, outcome: str) -> None:
        with self._lock:
            self._counts[outcome] += 1
            first = self._counts[outcome] == 1
        if first and outcome != "match":  # one line per word until the next report
            log.warning("automations plugin: the first %s since the last report", outcome)

    def report(self) -> None:
        """At most once an hour, and only when there was something to ask."""
        with self._lock:
            if not self._counts or time.monotonic() - self._reported < REPORT_EVERY_S:
                return
            counts, self._counts = self._counts, Counter()
            self._reported = time.monotonic()
        log.info(
            "automations plugin (%s): %s",
            "on" if self.decides else "compare",
            ", ".join(f"{word} {n}" for word, n in sorted(counts.items())),
        )


def install(db: Database, dispatcher: object, states: FeatureStateStore, mode: str) -> None:
    """At every start, so an earlier app of the same database never leaves its own behind."""
    host = None
    if mode != "off" and isinstance(dispatcher, Dispatcher):
        host = AutomationHost(dispatcher, states, decides=mode == "on")
    decider.use(db, host)
