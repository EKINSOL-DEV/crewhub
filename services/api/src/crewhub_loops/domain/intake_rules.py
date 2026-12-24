"""The guardrails as they count for ONE request, and who may be its second person.

A class keeps the check it had when it was named: of all the versions in force since then, today's
included, the strictest counts. Dropping a class, accepting, and what a page shows all ask here."""

from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.intake_history import Guardrails, InvalidDecisionError, Rule

STRICTER: tuple[Rule, ...] = ("allow", "needs_human", "refuse")
type Events = tuple[store.StoredEvent, ...]


def saved(project: str, revision: int, value: object) -> Guardrails:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise InvalidDecisionError("Invalid saved guardrails")
    return Guardrails(project, revision, tuple(sorted(value.items())))


def names(value: object) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
        raise InvalidDecisionError("Invalid saved classes")
    return frozenset(value)


def _named_since(events: Events, today: int) -> dict[str, int | None]:
    """Each class this request was ever given or proposed, with the version of the rules at the
    first time. None: that version is not known."""
    since: dict[str, int | None] = {}
    for event in events:
        if event.kind not in ("assess", "correct"):
            continue
        then = event.payload.get("policy_revision")
        known = then if type(then) is int and 0 <= then <= today else None
        for name in names(event.payload.get("classes")):
            before = since.get(name, known)
            since[name] = None if before is None or known is None else min(before, known)
    return since


def _versions(reader: Reader, project: str) -> tuple[dict[int, Guardrails | None], Guardrails]:
    """Every version by its number, None where one cannot be read, and today's, which must be."""
    versions: dict[int, Guardrails | None] = {0: Guardrails(project, 0)}
    today = versions[0]
    published = store.history(reader, project, "@policy")
    for event in published:
        try:
            today = saved(project, event.revision, event.payload.get("rules"))
        except InvalidDecisionError:
            if event is published[-1]:
                raise
            today = None
        versions[event.revision] = today
    assert today is not None  # the last one raised above
    return versions, today


def _strictest(
    name: str, versions: dict[int, Guardrails | None], first: int | None, last: int
) -> Rule:
    """A number that is missing counts as a version that cannot be read."""
    between = [versions.get(n) for n in range(first or 0, last + 1)]
    found: list[Rule] = [v.rule(name) if v else "needs_human" for v in between]
    if first is None:
        found.append("needs_human")
    return max(found, key=STRICTER.index)


def for_request(reader: Reader, project: str, events: Events) -> Guardrails:
    """Today's rules, stricter where a class of this request had a stricter one since it was named.
    A version that is missing or cannot be read never allows. No events: today's rules."""
    versions, today = _versions(reader, project)
    rules = dict(today.rules)
    for name, first in _named_since(events, today.revision).items():
        strictest = _strictest(name, versions, first, today.revision)
        if strictest == "needs_human":
            rules.pop(name, None)  # what a class without a rule asks
        else:
            rules[name] = strictest
    return Guardrails(project, today.revision, tuple(sorted(rules.items())))


def kept(reader: Reader, project: str, events: Events) -> dict[str, Rule]:
    """The classes of this request whose check is stricter than today's rule."""
    _, today = _versions(reader, project)
    here = for_request(reader, project, events)
    named = _named_since(events, today.revision)
    return {n: here.rule(n) for n in sorted(named) if here.rule(n) != today.rule(n)}


def looser(before: Guardrails, after: Guardrails) -> tuple[str, ...]:
    """The classes that ask less than before."""
    known = {*dict(before.rules), *dict(after.rules)}
    return tuple(
        sorted(n for n in known if STRICTER.index(after.rule(n)) < STRICTER.index(before.rule(n)))
    )


def waited(reader: Reader, project: str, events: Events) -> frozenset[str]:
    """Every class of this request that asked for a person already when it was given or proposed,
    without what two people agreed to drop."""
    versions, today = _versions(reader, project)
    found: set[str] = set()
    for i, event in enumerate(events):
        if event.kind == "confirm_correction":
            found -= names(event.payload.get("gone"))
        elif event.kind in ("assess", "correct"):
            then = event.payload.get("policy_revision")
            last = then if type(then) is int and 0 <= then <= today.revision else today.revision
            since = _named_since(events[: i + 1], today.revision)
            found |= {
                name
                for name in names(event.payload.get("classes"))
                if _strictest(name, versions, since[name], last) == "needs_human"
            }
    return frozenset(found)


def first_persons(events: Events) -> frozenset[str]:
    """Who can never be the second person of this request: the one who sent it, and everybody who
    ever named or proposed its classes, also when the lead named them again later."""
    return frozenset(e.actor_id for e in events if e.kind in ("submit", "correct"))


def second_person(events: Events, person: str) -> None:
    if person in first_persons(events):
        raise InvalidDecisionError(
            "Somebody who may handle sensitive requests, and who did not ask for it or name"
            " its classes, must decide on this"
        )
