"""Explicit projections of Intake facts. The service checks ownership before projecting."""

import sqlite3
from dataclasses import dataclass, replace
from typing import Final, Literal

from crewhub_loops.contracts.intake import Accepted, Declined, IntakeViewV1, Waiting, Withdrawn
from crewhub_loops.domain import comments, intake_advice
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.intake_erase import Damaged, EraseAt, Removals, of_request
from crewhub_loops.domain.intake_files import File, of_comment, of_message
from crewhub_loops.domain.intake_history import Rule, Scope
from crewhub_loops.domain.intake_store import ENDINGS, StoredEvent, key_of


@dataclass(frozen=True)
class Outcome:
    """What a triager chose for a reply that came after the acceptance. The requester reads it under
    that reply. `by`: only for who handles the request, and `by_me` when that is who reads it."""

    kind: Literal["kept", "new", "refused"]
    key: str | None  # of the request that it became
    reason: str | None  # of a no
    by: str | None
    by_me: bool
    at: str


@dataclass(frozen=True)
class ComesFrom:
    """The request whose reply this one is. `by`: who made it one, for who handles the request."""

    key: str
    by: str | None
    at: str


@dataclass(frozen=True)
class Message:
    revision: int
    author: str
    body: str
    files: tuple[File, ...] = ()
    outcome: Outcome | None = None


@dataclass(frozen=True)
class Ticket:
    key: str
    title: str
    status: str
    priority: str
    labels: tuple[str, ...]
    assignee: str | None
    milestone: str | None
    body: str
    discussion: tuple[Message, ...]
    followups: tuple[Message, ...]


@dataclass(frozen=True)
class Request:
    request_id: str
    view: IntakeViewV1
    body: str
    files: tuple[File, ...]
    messages: tuple[Message, ...]
    reason: str | None
    ticket: Ticket | None
    gone: Removals
    comes_from: ComesFrom | None = None
    resolution: Literal["rejected"] | None = None  # its ticket was refused after the acceptance


@dataclass(frozen=True)
class Choose:
    """A choice is still to be made: the accepted requests, and the comments since it closed."""

    accepted: int
    comments: int


@dataclass(frozen=True)
class Visible:
    revision: int
    visibility: str  # what a requester sees now
    opened: str  # goes back with the choice: it was not closed again since this was read
    choose: Choose | None


@dataclass(frozen=True)
class Own:
    requests: tuple[Request, ...]
    unreadable: tuple[str, ...]


@dataclass(frozen=True)
class Page:
    requests: tuple["Triage", ...]
    unreadable: tuple[str, ...]  # the numbers, and nothing else, of what could not be read
    damaged: tuple[Damaged, ...]  # of those: the ones this reader may erase
    next: str | None  # of the closed ones: the request to go on before


@dataclass(frozen=True)
class Proposal:
    """A change of the classes that waits for a second person, as every triager reads it."""

    classes: frozenset[str]
    reason: str
    author: str
    mine: bool  # the reader proposed it, so somebody else decides


@dataclass(frozen=True)
class PendingCorrection:
    """One request, for the second person: what its requester reads too, and the proposal."""

    scope: Scope
    key: str
    title: str
    body: str
    files: tuple[File, ...]
    messages: tuple[Message, ...]
    has_notes: bool  # that there are notes for the triagers, never one of them
    before: frozenset[str]
    after: frozenset[str]
    reason: str
    author: str


@dataclass(frozen=True)
class Answer:
    """What the second person said of the last proposal. A yes and a no show the same."""

    confirmed: bool
    author: str
    reason: str | None
    at: str


@dataclass(frozen=True)
class Acceptance:
    author: str
    at: str
    own: bool  # by the account that sent the request


@dataclass(frozen=True)
class Triage:
    request: Request
    scope: Scope
    requester: str
    classes: frozenset[str]
    refused: tuple[str, ...]  # of those classes: what this project refuses, so nobody can accept
    needs_sensitive: tuple[str, ...]  # of those: what this reader may not accept themselves
    own: bool  # this reader asked for it: they do not name or change its classes
    needs_other: bool  # and why: this reader sent it, or named or proposed its classes once
    kept: dict[str, Rule]  # classes named here whose check is stricter than today's rule
    nobody: bool  # what it waits for now, nobody here can do
    nobody_after: bool  # nor accept it with a sensitive class, once this reader names classes
    accepted: Acceptance | None
    pending: frozenset[str] | None
    proposal: Proposal | None
    answer: Answer | None
    notes: tuple[Message, ...]
    waiting_moderation: tuple[int, ...]
    # `no_lead`: what is `unanswered` where no lead was ever asked
    lead_state: intake_advice.State | Literal["no_lead"] | None
    answered: bool  # the requester wrote again, and nobody did anything with it yet
    evidence: tuple[intake_advice.Evidence, ...]
    erase: EraseAt | None
    erase_only: bool = False


def to_erase(item: Triage) -> Triage:
    """What a project admin who is no triager needs to choose what goes: the words, the notes and
    the files. Nothing of how it is judged, and each field is named, so a new one is a decision."""
    scope = item.scope
    return Triage(
        request=replace(
            item.request,
            reason=None,
            comes_from=None,
            messages=tuple(replace(m, outcome=None) for m in item.request.messages),
        ),
        scope=Scope(scope.project_id, scope.request_id, scope.revision, 0, 0),
        requester=item.requester,
        classes=frozenset(),
        refused=(),
        needs_sensitive=(),
        own=False,
        needs_other=False,
        kept={},
        nobody=False,
        nobody_after=False,
        accepted=None,
        pending=None,
        proposal=None,
        answer=None,
        notes=item.notes,
        waiting_moderation=(),
        lead_state=None,
        answered=False,
        evidence=(),
        erase=item.erase,
        erase_only=True,
    )


@dataclass(frozen=True)
class Policy:
    """One published version of the guardrails: what, who and when."""

    revision: int
    rules: dict[str, Rule]
    author: str
    published_at: str


def person(reader: Reader, actor: str) -> str:
    name = reader.query_one("SELECT display_name FROM principals WHERE id = ?", (actor,))
    return str(name[0]) if name else ""


def message(reader: Reader, project: str, request: str, event: StoredEvent) -> Message:
    return Message(
        event.revision,
        person(reader, event.actor_id),
        str(event.payload["body"]),
        of_message(reader, project, request, event.revision),
    )


def answer(reader: Reader, history: tuple[StoredEvent, ...]) -> Answer | None:
    """The second person's word, while nothing but a question or a note came after it."""
    last = next((e for e in reversed(history) if e.kind != "ask"), None)
    if last is None or last.kind not in ("confirm_correction", "sensitive_review"):
        return None
    yes = last.kind == "confirm_correction"
    reason = None if yes else str(last.payload["reason"])
    return Answer(yes, person(reader, last.actor_id), reason, last.created_at)


def file_ids(*shown: Request | Triage) -> set[str]:
    """Every file in what a person is shown."""
    found: set[str] = set()
    for item in shown:
        if isinstance(item, Triage):
            messages = item.notes
        else:
            found |= {f.id for f in item.files}
            ticket = item.ticket
            messages = item.messages + (ticket.discussion + ticket.followups if ticket else ())
        found |= {f.id for m in messages for f in m.files}
    return found


# Each choice for a reply after the acceptance: for whom that line of the history is, and what it is
LOOKS: Final[dict[str, Literal["kept", "new", "refused"]]] = {
    "ticket": "kept",
    "new_request": "new",
    "refused_reply": "refused",
}
LOOKS_SQL: Final = "(" + ",".join(f"'{audience}'" for audience in LOOKS) + ")"


def looks(history: tuple[StoredEvent, ...]) -> dict[int, StoredEvent]:
    """Per reply after the acceptance: the line that says what a triager chose."""
    return {
        source: e
        for e in history
        if e.kind == "ask"
        and e.payload.get("audience") in LOOKS
        and type(source := e.payload.get("reply_revision")) is int
    }


def approved(history: tuple[StoredEvent, ...]) -> set[int]:
    return {n for n, e in looks(history).items() if e.payload["audience"] == "ticket"}


# Every ending of the store but `accept`: what it is to whoever looks at the request
CLOSED: Final[dict[str, type[Declined | Withdrawn]]] = {"decline": Declined, "withdraw": Withdrawn}


def decision(history: tuple[StoredEvent, ...]) -> StoredEvent | None:
    return next((e for e in history if e.kind in ENDINGS), None)


def open_questions(history: tuple[StoredEvent, ...]) -> int:
    """How many questions the requester did not write after yet; none once they withdrew it."""
    count = 0
    for event in reversed(history):
        if event.kind in ("reply", "withdraw"):
            break
        count += event.kind == "ask" and event.payload.get("audience") == "requester"
    return count


def answered(history: tuple[StoredEvent, ...]) -> bool:
    """The requester wrote, and no person did anything since. An internal note changes nothing for
    them, and what the lead made of it is no person's look."""
    last = next(
        (
            e
            for e in reversed(history)
            if e.kind not in ("assess", "escalate") and e.payload.get("audience") != "internal"
        ),
        None,
    )
    return last is not None and last.kind == "reply"


def shared(history: tuple[StoredEvent, ...]) -> tuple[StoredEvent, ...]:
    """What was said after the request itself, for everybody who can open its ticket: the questions
    to the requester and their replies. A reply after the acceptance once a triager approved it."""
    terminal, visible = decision(history), approved(history)
    return tuple(
        e
        for e in history
        if (e.kind == "ask" and e.payload.get("audience") == "requester")
        or (
            e.kind == "reply"
            and (terminal is None or e.revision < terminal.revision or e.revision in visible)
        )
    )


def followups(
    reader: Reader, project: str, request: str, history: tuple[StoredEvent, ...]
) -> tuple[Message, ...]:
    terminal = decision(history)
    if terminal is None or terminal.kind != "accept":
        return ()
    visible = approved(history)
    return tuple(
        message(reader, project, request, e)
        for e in history
        if e.kind == "reply" and e.revision > terminal.revision and e.revision in visible
    )


def hidden_comments(reader: Reader, ticket_id: str) -> set[str]:
    """The comments of an accepted ticket that its requester is not shown."""
    hidden = comments.reader_hidden_ids(reader, ticket_id)
    # A requester sees nothing of a grill: these are questions to the team, also when somebody else
    # replied to one, and so is that reply
    hidden |= {
        str(row["id"])
        for row in reader.query(
            "SELECT c.id FROM comments c JOIN ticket_grill g ON g.ticket_id = c.ticket_id"
            " AND g.question_comment_id IN (c.id, c.parent_id, c.root_id) WHERE c.ticket_id = ?",
            (ticket_id,),
        )
    }
    return hidden


def shown_comments(reader: Reader, ticket_id: str) -> list[sqlite3.Row]:
    """The comments of a ticket that its requester reads, in their order."""
    hidden = hidden_comments(reader, ticket_id)
    return [
        c
        for c in reader.query(
            "SELECT c.id, c.author_id, p.display_name AS author, c.body_text, c.created_at"
            " FROM comments c"
            " JOIN principals p ON p.id = c.author_id WHERE c.ticket_id = ?"
            " AND c.kind = 'normal' AND c.deleted_at IS NULL AND p.kind IN ('user','agent')"
            " ORDER BY c.rowid",
            (ticket_id,),
        )
        if c["id"] not in hidden
    ]


def _ticket(
    reader: Reader,
    project: str,
    request: str,
    ticket_id: str,
    events: tuple[StoredEvent, ...],
) -> Ticket | None:
    row = reader.query_one(
        "SELECT t.key, t.title, t.status, t.priority, t.body_text,"
        " a.display_name AS assignee, m.title AS milestone FROM tickets t"
        " LEFT JOIN principals a ON a.id = t.assignee_id"
        " LEFT JOIN milestones m ON m.id = t.milestone_id"
        " WHERE t.id=? AND t.project_id=? AND t.parent_id IS NULL",
        (ticket_id, project),
    )
    if row is None:
        return None
    discussion = tuple(
        Message(
            i, str(c["author"]), str(c["body_text"]), of_comment(reader, project, request, c["id"])
        )
        # Numbered after the hidden ones are left out: a gap would tell that there is one
        for i, c in enumerate(shown_comments(reader, ticket_id), 1)
    )
    return Ticket(
        row["key"],
        row["title"],
        row["status"],
        row["priority"],
        tuple(
            str(r["name"])
            for r in reader.query(
                "SELECT l.name FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"
                " WHERE tl.ticket_id = ? ORDER BY l.name",
                (ticket_id,),
            )
        ),
        row["assignee"],
        row["milestone"],
        row["body_text"],
        discussion,
        followups(reader, project, request, events),
    )


def render(
    reader: Reader,
    project: str,
    request_id: str,
    events: tuple[StoredEvent, ...],
    key: str,
    *,
    ticket_visible: bool,
    reader_id: str,
    team: bool = False,
) -> Request:
    """As its requester reads it. `team`: for who handles it, with the name of who erased.
    `reader_id`: who reads it."""
    initial = events[0].payload
    terminal = decision(events)
    outcome: Waiting | Declined | Withdrawn | Accepted = Waiting()
    reason = None
    ticket = None
    resolution: Literal["rejected"] | None = None
    if terminal is not None:
        if terminal.kind != "accept":
            outcome = CLOSED[terminal.kind]()
            why = terminal.payload.get("reason")  # a decline has one
            reason = None if why is None else str(why)
        else:
            destination = terminal.payload["destination"]
            if destination not in ("backlog", "planned"):
                raise ValueError("Invalid Intake destination")
            outcome = Accepted(destination=destination)
            accepted = str(terminal.payload["ticket_id"])
            resolution = _rejected(reader, project, accepted)  # also with "Outcome only"
            if ticket_visible:
                ticket = _ticket(reader, project, request_id, accepted, events)
    view = IntakeViewV1(
        key=key, revision=events[-1].revision, title=str(initial["title"]), outcome=outcome
    )
    said = [
        e
        for e in events
        if e.kind == "reply" or (e.kind == "ask" and e.payload.get("audience") == "requester")
    ]
    looked = looks(events)
    public = tuple(
        replace(
            message(reader, project, request_id, e),
            outcome=_outcome(reader, project, chosen, reader_id if team else None)
            if (chosen := looked.get(e.revision))
            else None,
        )
        for e in said
    )
    files = of_message(reader, project, request_id, events[0].revision)
    known = {e.actor_id for e in (events[0], *said)}
    if ticket is not None and terminal is not None:
        shown = shown_comments(reader, str(terminal.payload["ticket_id"]))
        known |= {str(c["author_id"]) for c in shown}
    gone = of_request(reader, project, request_id, known=None if team else known)
    return Request(
        request_id,
        view,
        str(initial["body"]),
        files,
        public,
        reason,
        ticket,
        gone,
        _comes_from(reader, project, events[0], team=team),
        resolution,
    )


def _rejected(reader: Reader, project: str, ticket_id: str) -> Literal["rejected"] | None:
    """Only that it was refused: the reason and who did it are the team's."""
    row = reader.query_one(
        "SELECT resolution FROM tickets WHERE id = ? AND project_id = ?", (ticket_id, project)
    )
    return "rejected" if row is not None and row["resolution"] == "rejected" else None


def _comes_from(
    reader: Reader, project: str, first: StoredEvent, *, team: bool
) -> ComesFrom | None:
    source = first.payload.get("from")
    if not isinstance(source, dict):
        return None
    return ComesFrom(
        key_of(reader, project, str(source["request_id"])),
        person(reader, str(source["by"])) if team else None,
        first.created_at,
    )


def _outcome(reader: Reader, project: str, event: StoredEvent, handler: str | None) -> Outcome:
    """`handler`: who reads it, None for the requester."""
    kind = LOOKS[str(event.payload["audience"])]
    return Outcome(
        kind,
        key_of(reader, project, str(event.payload["request_id"])) if kind == "new" else None,
        str(event.payload["body"]) if kind == "refused" else None,
        None if handler is None else person(reader, event.actor_id),
        event.actor_id == handler,
        event.created_at,
    )
