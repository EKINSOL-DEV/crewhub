"""Who decides what the automations of a project do with one event: core, or the bundled plugin.

With no decider core plans, as always. A decider that compares notes the question for when the write
is over (`beside.py`) and changes nothing. A decider that decides asks inside the transaction, and
core applies the answer only when it is right for the STORED rules. Without a right answer nothing
of the event is applied: the ticket change goes on and the event waits (`automation_recovery`)."""

from typing import TYPE_CHECKING, Protocol
from weakref import WeakKeyDictionary

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automations as rules

if TYPE_CHECKING:
    from crewhub_loops.domain.tx import Tx


class UndecidedError(Exception):
    """No right answer for this event. It carries a fixed word, never a text of the plugin."""


class Decider(Protocol):
    @property
    def decides(self) -> bool: ...

    @property
    def available(self) -> bool: ...

    @property
    def resting(self) -> bool:
        """It decides and gives no answer now (`in_time.py`): what waits goes on waiting."""
        ...

    def accepts(self, rule: rules.RuleView) -> bool: ...

    def check(
        self,
        tx: "Tx",
        project_id: str,
        enabled: list[rules.RuleView],
        event: rules.EventView,
        ticket: rules.TicketView,
        project: rules.ProjectView,
    ) -> None: ...

    def compare(
        self,
        tx: "Tx",
        project_id: str,
        enabled: list[rules.RuleView],
        event: rules.EventView,
        ticket: rules.TicketView,
        project: rules.ProjectView,
    ) -> None: ...

    def report(self) -> None: ...


_deciders: WeakKeyDictionary[Database, Decider] = WeakKeyDictionary()


def use(db: Database, decider: Decider | None) -> None:
    """The loader's, once at every start."""
    if decider is None:
        _deciders.pop(db, None)
    else:
        _deciders[db] = decider


def of(db: Database) -> Decider | None:
    return _deciders.get(db)


def paused(db: Database) -> bool:
    """The plugin decides and is not there: no rule runs until it is back."""
    decider = of(db)
    return decider is not None and decider.decides and not decider.available
