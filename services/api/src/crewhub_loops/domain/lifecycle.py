"""CL-862: who decides the steps of Deploy, Releases and Milestones, and whether new work can start.

`CHL_LIFECYCLE_DECIDER`, read ONCE at the start, is for all three together:
- `core` (the default): the rules in the feature's own module. `CHL_<FEATURE>_DECIDER=compare` then
  asks that one package the same question when the write is over (`beside.py`), and a difference is
  logged;
- `plugin`: the packages decide, all three or none (`plugins/lifecycle_setup.py`). Core still owns
  the clock, the rights, the revisions, the limits and every write, and it refuses an answer that
  the facts do not support.

Once they decide, and a package that is missing, removed or did not start, NEW work of that feature
alone is refused with a 503. Work under way, the ways back (cancel, withdraw, detach, delete),
clearing up (archive, order, the text of what is published) and history go on, with core's own
rules. With `core` and `compare` nothing is refused."""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, get_args
from weakref import WeakKeyDictionary

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.beside import Beside, NoAnswerError, Question
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.in_time import InTime

if TYPE_CHECKING:
    from crewhub_loops.domain.tx import Tx

log = logging.getLogger(__name__)

Feature = Literal["deploy", "releases", "milestones"]
_NAMES: dict[Feature, str] = {
    "deploy": "Deploy",
    "releases": "Releases",
    "milestones": "Milestones",
}
FEATURES: tuple[Feature, ...] = get_args(Feature)


@dataclass(frozen=True)
class Choices:
    """What the facts support: every refusal that is true, core's own first, and the one step that
    is right when there is none."""

    action: str
    refusals: tuple[str, ...] = ()


class AnswerError(NoAnswerError):
    """No answer, or one the facts do not support. It carries a fixed word, no text of a package."""


# (reader, project id, facts) -> a question that holds its own facts and no reader. Its answer:
# (action, refusal), exactly one of them
Ask = Callable[[Reader, str, Mapping[str, object]], Callable[[], tuple[str | None, str | None]]]
# one question of a write: the facts, and what core answers itself
Asked = tuple[Mapping[str, object], Choices]
# whether new work of a feature is refused: its package is not there (True), or was too late too
# often (`in_time.py`)
Blocked = bool | Literal["too_late"]


class Decider:
    """One built-in package as the judge. `ask` None: it is not there."""

    def __init__(self, feature: Feature, ask: Ask | None, *, decides: bool) -> None:
        self.feature = feature
        self._ask = ask
        self.decides = decides
        self.beside = Beside(feature)
        self.in_time = InTime(feature)

    @property
    def missing(self) -> bool:
        return self.decides and self._ask is None

    @property
    def blocked(self) -> Blocked:
        return "too_late" if self.in_time.shut else self.missing

    def judge(self, tx: "Tx", project_id: str, questions: Sequence[Asked]) -> list[str | None]:
        """Per question the package's refusal, or None: go on with `own.action`. It may name any
        refusal that is true, and may go on only when there is none."""
        if self._ask is None:
            raise AnswerError("unavailable")
        asks = [self._ask(tx, project_id, facts) for facts, _ in questions]
        answers = self.in_time.ask(tx, lambda: [ask() for ask in asks])
        return [self._checked(a, own) for a, (_, own) in zip(answers, questions, strict=True)]

    @staticmethod
    def _checked(answer: tuple[str | None, str | None], own: Choices) -> str | None:
        action, refusal = answer
        if refusal is None:
            supported = action == own.action and not own.refusals
        else:
            supported = action is None and refusal in own.refusals
        if not supported:
            raise AnswerError("not_supported")
        return refusal

    def compare(self, tx: "Tx", project_id: str, facts: Mapping[str, object], own: Choices) -> None:
        """Core has already decided. Only noted here; asked when the write is over."""

        def make() -> Question:
            if self._ask is None:
                raise AnswerError("unavailable")
            ask = self._ask(tx, project_id, facts)

            def word() -> str:
                action, refusal = ask()
                return str(refusal or action)

            return Question(str(facts["operation"]), next(iter(own.refusals), own.action), word)

        self.beside.note(tx.beside, make)


_deciders: WeakKeyDictionary[Database, dict[Feature, Decider]] = WeakKeyDictionary()


def use(db: Database, deciders: Mapping[Feature, Decider]) -> None:
    """The loader's, once at every start. Kept by database, not passed along: every argument of a
    delegated write is part of what a person confirms."""
    _deciders[db] = dict(deciders)


def of(db: Database, feature: Feature) -> Decider | None:
    """Who is asked about this feature now. None: core alone decides."""
    return _deciders.get(db, {}).get(feature)


def require_started(db: Database, feature: Feature) -> None:
    """`require_new` for a function that has the database and not the services."""
    decider = _deciders.get(db, {}).get(feature)
    require_available(feature, decider is not None and decider.blocked)


def decide(
    db: Database,
    tx: "Tx",
    feature: Feature,
    project_id: str,
    facts: Mapping[str, object],
    own: Choices,
    *,
    new_work: bool,
) -> str | None:
    """`decide_all` for one question."""
    return decide_all(db, tx, feature, project_id, [(facts, own)], new_work=new_work)[0]


def decide_all(
    db: Database,
    tx: "Tx",
    feature: Feature,
    project_id: str,
    questions: Sequence[Asked],
    *,
    new_work: bool,
) -> list[str | None]:
    """Per question the refusal to raise, or None: go on with `own.action`. Call it after every
    check of rights, revision and state that is not in the facts. Without a usable answer, new
    work is refused and anything else goes on with core's own rules: a package never blocks a way
    back."""
    decider = _deciders.get(db, {}).get(feature)
    first = [next(iter(own.refusals), None) for _, own in questions]
    if decider is None:
        return first
    if not decider.decides:
        for facts, own in questions:
            decider.compare(tx, project_id, facts, own)
        return first
    try:
        return decider.judge(tx, project_id, questions)
    except NoAnswerError as exc:
        log.error("%s: no usable answer of the package (%s)", feature, exc.reason)
    except Exception as exc:  # noqa: BLE001 - whatever is wrong, a way back stays open
        log.error("%s: no usable answer of the package (%s)", feature, type(exc).__name__)
    if new_work:
        require_available(feature, decider.blocked)
        raise ApiError(
            "unavailable",
            f"{_NAMES[feature]} gave no usable answer, so nothing was changed. Try again later.",
            {"feature": feature},
            status=503,
        )
    return first


def unavailable(services: Mapping[str, object], feature: Feature) -> Blocked:
    """Whether new work of this feature is refused: its package decides and is not there,
    or was too late too often."""
    registry = services.get("plugins")
    if feature not in getattr(registry, "deciding_lifecycles", ()):
        return False
    if feature in getattr(registry, "missing_lifecycles", ()):
        return True
    judge = getattr(registry, "judges", {}).get(feature)
    if judge is not None and judge.in_time.shut:
        return "too_late"
    return any(s.id == feature and s.state != "ok" for s in getattr(registry, "builtins", ()))


def unavailable_features(services: Mapping[str, object]) -> frozenset[str]:
    """The lifecycle features that refuse new work now."""
    return frozenset(feature for feature in FEATURES if unavailable(services, feature))


def require_available(feature: Feature, blocked: Blocked) -> None:
    if blocked == "too_late":
        raise ApiError(
            "unavailable",
            f"{_NAMES[feature]} answered too late three times within an hour, so new work is"
            " paused. History stays readable and clearing up still works."
            " An admin can try again under Settings, Features.",
            {"feature": feature},
            status=503,
        )
    if blocked:
        raise ApiError(
            "unavailable",
            f"{_NAMES[feature]} could not start on this server, so new work is paused."
            " History stays readable and clearing up still works."
            " Ask the person who runs this server.",
            {"feature": feature},
            status=503,
        )


def require_new(services: Mapping[str, object], feature: Feature) -> None:
    require_available(feature, unavailable(services, feature))
