"""What a person hears of Intake (CL-856): one `intake.notice` event for each person it is for.

The event holds the number and what happened, never a word of the request, and only that person is
served it (`event_visibility`). It becomes a notification as every other event does
(`notifications.intake_notices`). A restricted person has no stream: theirs come with the directory
of Intake, which they ask anyway (`waiting`)."""

import json
import logging
import sqlite3
from collections.abc import Callable, Collection, Sequence
from typing import Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import (
    agent_access,
    held_roles,
    intake_reopened,
    intake_views,
    plugins,
    project_access,
)
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.deliveries import INTAKE_OVER
from crewhub_loops.domain.notifications import INTAKE, prefs_of
from crewhub_loops.domain.tx import Tx
from crewhub_loops.ids import new_id
from crewhub_loops.plugins import intake_guard
from crewhub_loops.timeutil import iso_after

log = logging.getLogger(__name__)

What = Literal[
    "request",
    "question",
    "accepted",
    "declined",
    "reply",
    "answered",
    "followup",
    "reply_kept",
    "reply_new",
    "reply_refused",
    "ticket_rejected",
    "ticket_reopened",
    "person_needed",
    "correction_waiting",
    "correction_retracted",
    "withdrawn",
    "correction_confirmed",
    "correction_refused",
    "correction_lapsed",
    "correction_erased",
    "policy_published",
    "prompt_published",
    "rules_looser",
    "record_stopped",
    "record_off",
    "erase_waits",
]
# What reading ONE request raises when its history is damaged. A fault of the database is not here
DAMAGED = (ApiError, store.UnavailableError, ValueError, LookupError, TypeError, AttributeError)
EVENT = "intake.notice"
# Of these only the last one counts, and only while it is true
TURNS = ("ticket_rejected", "ticket_reopened")
WAKE = "iw_"  # the client id of a line to the lead: this, the project, and what makes it unique
SHOWN = 20  # of the last week, to a restricted person


def _tell(
    tx: Tx, project: str, to: str, what: What, key: str | None, *, by: str, **more: object
) -> None:
    payload = {"recipientId": to, "what": what, "key": key, **more}
    tx.emit(EVENT, actor_id=by, project_id=project, payload=payload)


def _holds(tx: Tx, who: str, project: str, *roles: str) -> bool:
    return {held.id for held in held_roles.held_roles(tx, who, project)}.issuperset(roles)


def may_ask(tx: Tx, who: str, project: str) -> bool:
    """This person can still send requests here."""
    person = tx.query_one("SELECT disabled FROM users WHERE principal_id = ?", (who,))
    return person is not None and person["disabled"] == 0 and _holds(tx, who, project, "intake")


def holders(tx: Tx, project: str, *roles: str) -> list[str]:
    """Every person who holds all of `roles` here."""
    away = project_access.restricted_ids(tx)
    rows = tx.query("SELECT principal_id AS id FROM users WHERE disabled = 0 ORDER BY principal_id")
    return [
        str(r["id"]) for r in rows if r["id"] not in away and _holds(tx, r["id"], project, *roles)
    ]


def _tell_all(
    tx: Tx, project: str, request_id: str, what: What, people: list[str], but: Collection[str]
) -> None:
    """The event names nobody else: a triager reads the requester's name in the inbox, never
    their account."""
    key = store.key_of(tx, project, request_id)
    for person in people:
        if person not in but:
            _tell(tx, project, person, what, key, by="system")


def published(tx: Tx, project: str, owner: str, by: str, setting: str) -> None:
    """The owner hears that somebody else published guardrails or a triage text."""
    if owner != by:
        what: What = "prompt_published" if setting == "prompt" else "policy_published"
        _tell(tx, project, owner, what, None, by=by)


def looser(tx: Tx, project: str, owner: str, by: str, classes: tuple[str, ...], held: int) -> None:
    """New rules ask less for these classes. The owner and every sensitive reviewer hear which, and
    how many open requests still have a class that asks for a person. Not who published them."""
    for person in sorted({owner, *holders(tx, project, "sensitive_reviewer")} - {by}):
        _tell(tx, project, person, "rules_looser", None, by=by, classes=list(classes), held=held)


def stands_still(tx: Tx, project: str, *, failed: bool) -> None:
    """Nothing can be changed in Intake until crewhub is started again: every human admin."""
    away = project_access.restricted_ids(tx)
    for row in tx.query("SELECT principal_id AS id FROM users ORDER BY principal_id"):
        person = str(row["id"])
        if person not in away and agent_access.is_human_admin(tx, person):
            what: What = "record_stopped" if failed else "record_off"
            _tell(tx, project, person, what, None, by="system")


def erase_waits(tx: Tx, since: str) -> None:
    """Something read the database for a day, so what was erased is still in its files. For the
    admins of the installation: they can stop it. Not which request, or whose."""
    row = tx.query_one(
        "SELECT project_id FROM p_intake_removals WHERE created_at >= ? ORDER BY created_at"
        " LIMIT 1",
        (since,),
    )
    if row is None:
        return
    for user in tx.query(
        "SELECT principal_id AS id FROM users WHERE disabled = 0 AND role = 'admin' ORDER BY 1"
    ):
        _tell(tx, str(row["project_id"]), str(user["id"]), "erase_waits", None, by="system")


def submitted(tx: Tx, project: str, request_id: str, *but: str) -> None:
    """Every triager of the project. `but`: who wrote it, and who made it a request."""
    _tell_all(tx, project, request_id, "request", holders(tx, project, "triager"), but)


def wrote(tx: Tx, project: str, request_id: str, what: What, but: Collection[str]) -> None:
    """The requester wrote again, before (`answered`) or after (`followup`) the acceptance: every
    triager. `but`: the requester, and a proposer who hears already that their proposal lapsed."""
    _tell_all(tx, project, request_id, what, holders(tx, project, "triager"), but)


def wake_lead(tx: Tx, project: str) -> None:
    """A request waits for the lead's first look (CL-857): one line of `system` in the lead's chat,
    delivered as every other. It names the command and nothing of a request. The command reads all
    that waits, so no second line while one is still on its way. It never stops the request."""
    from crewhub_loops.domain import dm  # noqa: PLC0415 - as in `delegations.tell_the_lead`

    text = (
        "A request waits in Intake for your first look. If a program that reads requests is set up"
        f" for you, run once: crewhub intake advise --project {project} --program '<that program>'."
        " It reads all that waits. Without such a program, do nothing: a person takes it. Do not"
        " read the request yourself."
    )
    try:
        with tx.savepoint():
            row = tx.query_one("SELECT lead_id FROM projects WHERE id = ?", (project,))
            if row is None or not tx.dispatch_open():
                return
            coming = tx.query_one(
                "SELECT 1 FROM deliveries d JOIN dm_messages m ON m.id = d.dm_message_id"
                " WHERE d.recipient_id = ? AND d.state IN ('pending', 'claimed')"
                " AND m.author_id = 'system' AND m.body_text = ?",
                (row["lead_id"], text),
            )
            if coming is None:
                thread = dm.ensure_thread(tx, str(row["lead_id"]))
                dm.notice(tx, str(thread["id"]), text, new_id(f"{WAKE}{project}_"))
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("intake: the lead could not be told that a request waits; the request stays")


def wake_over(tx: Tx, client_id: str, recipient: str) -> str | None:
    """Before that line goes out: is Intake still on in the project, and is this still its lead with
    the triage role? If not, or when that cannot be read, the code that ends it. Nobody is told."""
    from crewhub_loops.domain import intake_lead  # noqa: PLC0415 - it imports this module

    project = client_id.removeprefix(WAKE).rpartition("_")[0]
    try:
        with tx.savepoint():
            on = (
                intake_guard.ID in tx.verified_plugin_storage
                and plugins.state_of(tx, project, intake_guard.ID)[0]
                and project_access.surely_on(tx)
                and not intake_guard.removed(tx)
                and intake_guard.intact(tx)
            )
            return None if on and intake_lead._lead(tx, project) == recipient else INTAKE_OVER
    except ApiError:
        return INTAKE_OVER  # the project is archived, or its lead does not take part
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("intake: whether a line to the lead still holds cannot be read; it ends")
        return INTAKE_OVER


def decision_waits(
    tx: Tx,
    project: str,
    request_id: str,
    by: str,
    asked: str,
    never: Collection[str],
    *,
    proposal: bool,
) -> None:
    """Who can go on with a class that the project marks as sensitive: the second person of an open
    proposal, or else a triager who is also a sensitive reviewer, because only they accept it. When
    nobody is both who may decide, the triagers hear that. `by` just did it; `never` are who cannot
    be the second person (`intake_rules.first_persons`)."""
    what: What = "correction_waiting" if proposal else "person_needed"
    people = holders(tx, project, "sensitive_reviewer", *(() if proposal else ("triager",)))
    people = [p for p in people if p not in never]
    if not proposal and not people:
        people = holders(tx, project, "triager")
    _tell_all(tx, project, request_id, what, people, (by, asked))


def withdrawn(tx: Tx, project: str, request_id: str, by: str, *, proposal: bool) -> None:
    """The requester took it back: every triager, and with an open proposal who had to decide it."""
    people = holders(tx, project, "triager")
    if proposal:
        people += [p for p in holders(tx, project, "sensitive_reviewer") if p not in people]
    _tell_all(tx, project, request_id, "withdrawn", people, (by,))


def proposal_gone(tx: Tx, project: str, request_id: str, by: str, asked: str) -> None:
    """The proposer took it back: who had to decide on it."""
    people = holders(tx, project, "sensitive_reviewer")
    _tell_all(tx, project, request_id, "correction_retracted", people, (by, asked))


def proposal_erased(
    tx: Tx, project: str, request_id: str, by: str, proposer: str, never: Collection[str]
) -> None:
    """An admin erased the request, so its open proposal is gone: who proposed it and who could
    decide on it, each once and only while they may still see it. `never` as in `decision_waits`.
    It never stops the erase."""
    try:
        with tx.savepoint():
            people = {p for p in holders(tx, project, "sensitive_reviewer") if p not in never}
            people |= {proposer} & set(holders(tx, project, "triager"))
            _tell_all(tx, project, request_id, "correction_erased", sorted(people), (by,))
    except Exception as exc:
        if not tx.conn.in_transaction:
            raise
        # only the kind of fault: an error can quote what it could not read
        kind = type(exc).__name__
        log.error("intake: an ended proposal could not be told (%s); the erase goes on", kind)


def proposal_ended(tx: Tx, project: str, request_id: str, proposer: str, what: What) -> None:
    """The triager who proposed a correction: the second person confirmed or refused it (the
    reason of a no stands in the inbox), or the requester replied, and then it has lapsed."""
    _tell(tx, project, proposer, what, store.key_of(tx, project, request_id), by="system")


def answered(tx: Tx, project: str, request_id: str, what: What, by: str) -> None:
    """The requester, while they may still read their request."""
    row = tx.query_one(
        "SELECT actor_id FROM p_intake_history WHERE project_id = ? AND stream_id = ?"
        " AND kind = 'submit'",
        (project, request_id),
    )
    if row is None or row["actor_id"] == by or not _holds(tx, row["actor_id"], project, "intake"):
        return
    _tell(
        tx, project, str(row["actor_id"]), what, store.key_of(tx, project, request_id), by="system"
    )


def commented(tx: Tx, ticket: sqlite3.Row, comment_id: str, by: str) -> None:
    """A comment that the requester of this ticket is shown."""
    _of_ticket(
        tx,
        ticket,
        "reply",
        by,
        lambda: comment_id not in intake_views.hidden_comments(tx, str(ticket["id"])),
    )


def turned(tx: Tx, ticket: sqlite3.Row, resolution: str | None, by: str) -> None:
    """The ticket was rejected, or is not any more. `ticket`: as it was before."""
    if (resolution == "rejected") != (ticket["resolution"] == "rejected"):
        _of_ticket(tx, ticket, "ticket_rejected" if resolution else "ticket_reopened", by)


def outdated(reader: Reader, events: Sequence[sqlite3.Row]) -> set[int]:
    """The `seq`s of the notices about a rejection that say what is not true any more, or that a
    later one took the place of: a ticket can go back and forth before somebody hears of it."""
    found = set()
    for event in events:
        notice = json.loads(event["payload"])
        if notice.get("what") not in TURNS:
            continue
        now = reader.query_one(
            "SELECT resolution, EXISTS (SELECT 1 FROM events e WHERE e.seq > ?1 AND e.type = ?2"
            " AND json_extract(e.payload, '$.recipientId') = ?3"
            " AND json_extract(e.payload, '$.key') = ?4"
            " AND json_extract(e.payload, '$.what') IN (?5, ?6)) AS later"
            " FROM tickets WHERE key = ?4",
            (event["seq"], EVENT, notice["recipientId"], notice["key"], *TURNS),
        )
        rejected = notice["what"] == "ticket_rejected"
        if now is None or now["later"] or (now["resolution"] == "rejected") != rejected:
            found.add(int(event["seq"]))
    return found


def _of_ticket(
    tx: Tx, ticket: sqlite3.Row, what: What, by: str, shown: Callable[[], bool] = lambda: True
) -> None:
    """Something on an accepted ticket, for its requester. It never stops what is done there."""
    project = str(ticket["project_id"])
    if intake_guard.ID not in tx.verified_plugin_storage or ticket["parent_id"] is not None:
        return
    try:
        with tx.savepoint():
            source = tx.query_one(
                "SELECT request_id FROM p_intake_requests WHERE project_id = ? AND number = ?",
                (project, ticket["number"]),
            )
            if source is None or not plugins.state_of(tx, project, intake_guard.ID)[0]:
                return
            if what not in TURNS and not intake_reopened.shows_ticket(tx, project):
                return
            if shown():
                answered(tx, project, str(source["request_id"]), what, by)
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("intake: the requester could not be told of their ticket; the change goes on")


def waiting(
    reader: Reader, person: str, projects: Collection[str]
) -> list[tuple[str, str, What, str]]:
    """(key, project, what, when) of a restricted person's own notices, newest first."""
    types, dnd = prefs_of(reader, person)
    if dnd is not None or not types.get(INTAKE):
        return []
    rows = reader.query(
        "SELECT seq, project_id, ts, payload FROM events WHERE type = ? AND ts > ?"
        " AND json_extract(payload, '$.recipientId') = ? ORDER BY seq DESC LIMIT ?",
        (EVENT, iso_after(-7 * 86_400), person, SHOWN),
    )
    past = outdated(reader, rows)
    found = []
    asked: dict[str, int] = {}  # per request, how many questions they did not write after yet
    for row in rows:
        notice, project = json.loads(row["payload"]), str(row["project_id"])
        key, what = str(notice["key"]), notice["what"]
        if project not in projects or row["seq"] in past:
            continue
        if what == "question":  # newest first, as the rows are
            if key not in asked:
                asked[key] = _open_questions(reader, project, key)
            asked[key] -= 1
            if asked[key] < 0:
                continue
        found.append((key, project, what, str(row["ts"])))
    return found


def _open_questions(reader: Reader, project: str, key: str) -> int:
    row = reader.query_one(
        "SELECT request_id FROM p_intake_requests WHERE project_id = ? AND number = ?",
        (project, int(key.rpartition("-")[2])),
    )
    if row is None:
        return 0
    try:
        return intake_views.open_questions(store.history(reader, project, str(row["request_id"])))
    except DAMAGED:
        return 0
