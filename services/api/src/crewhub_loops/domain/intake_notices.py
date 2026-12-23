"""What a person hears of Intake (CL-856): one `intake.notice` event for each person it is for.

The event holds the number and what happened, never a word of the request, and only that person is
served it (`event_visibility`). It becomes a notification as every other event does
(`notifications.intake_notices`). A restricted person has no stream: theirs come with the directory
of Intake, which they ask anyway (`waiting`)."""

import json
import logging
import sqlite3
from collections.abc import Collection
from typing import Literal

from crewhub_loops.domain import held_roles, intake_views, plugins, project_access
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.notifications import INTAKE, prefs_of
from crewhub_loops.domain.tx import Tx
from crewhub_loops.plugins import intake_guard
from crewhub_loops.timeutil import iso_after

log = logging.getLogger(__name__)

What = Literal[
    "request",
    "question",
    "accepted",
    "declined",
    "reply",
    "correction_confirmed",
    "correction_refused",
    "correction_lapsed",
    "policy_published",
    "prompt_published",
]
EVENT = "intake.notice"
SHOWN = 20  # of the last week, to a restricted person


def _tell(tx: Tx, project: str, to: str, what: What, key: str | None, *, by: str) -> None:
    payload = {"recipientId": to, "what": what, "key": key}
    tx.emit(EVENT, actor_id=by, project_id=project, payload=payload)


def _holds(tx: Tx, who: str, project: str, role: str) -> bool:
    return any(held.id == role for held in held_roles.held_roles(tx, who, project))


def _key(tx: Tx, project: str, request_id: str) -> str:
    row = tx.query_one("SELECT key FROM projects WHERE id = ?", (project,))
    number = store.reserved_number(tx, project, request_id)
    if row is None or number is None:
        raise store.UnavailableError("Missing Intake reservation")
    return f"{row['key']}-{number}"


def published(tx: Tx, project: str, owner: str, by: str, setting: str) -> None:
    """The owner hears that somebody else published guardrails or a triage text."""
    if owner != by:
        what: What = "prompt_published" if setting == "prompt" else "policy_published"
        _tell(tx, project, owner, what, None, by=by)


def submitted(tx: Tx, project: str, request_id: str, by: str) -> None:
    """Every triager of the project. The event names nobody else: a triager reads the requester's
    name in the inbox, never their account."""
    key = _key(tx, project, request_id)
    away = {by, *project_access.restricted_ids(tx)}
    for row in tx.query(
        "SELECT principal_id AS id FROM users WHERE disabled = 0 ORDER BY principal_id"
    ):
        if row["id"] not in away and _holds(tx, row["id"], project, "triager"):
            _tell(tx, project, str(row["id"]), "request", key, by="system")


def proposal_ended(tx: Tx, project: str, request_id: str, proposer: str, what: What) -> None:
    """The triager who proposed a correction: the second person confirmed or refused it (the
    reason of a no stands in the inbox), or the requester replied, and then it has lapsed."""
    _tell(tx, project, proposer, what, _key(tx, project, request_id), by="system")


def answered(tx: Tx, project: str, request_id: str, what: What, by: str) -> None:
    """The requester, while they may still read their request."""
    row = tx.query_one(
        "SELECT actor_id FROM p_intake_history WHERE project_id = ? AND stream_id = ?"
        " AND kind = 'submit'",
        (project, request_id),
    )
    if row is None or row["actor_id"] == by or not _holds(tx, row["actor_id"], project, "intake"):
        return
    _tell(tx, project, str(row["actor_id"]), what, _key(tx, project, request_id), by="system")


def commented(tx: Tx, ticket: sqlite3.Row, comment_id: str, by: str) -> None:
    """A comment that the requester of this ticket is shown. It never stops the comment."""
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
            shown = store.history(tx, project, "@visibility")
            if shown and shown[-1].payload.get("visibility") != "ticket":
                return
            if comment_id not in intake_views.hidden_comments(tx, str(ticket["id"])):
                answered(tx, project, str(source["request_id"]), "reply", by)
    except Exception:
        if not tx.conn.in_transaction:
            raise
        log.exception("intake: the requester could not be told of a comment; the comment goes on")


def waiting(
    reader: Reader, person: str, projects: Collection[str]
) -> list[tuple[str, str, What, str]]:
    """(key, project, what, when) of a restricted person's own notices, newest first."""
    types, dnd = prefs_of(reader, person)
    if dnd is not None or not types.get(INTAKE):
        return []
    rows = reader.query(
        "SELECT project_id, ts, payload FROM events WHERE type = ? AND ts > ?"
        " AND json_extract(payload, '$.recipientId') = ? ORDER BY seq DESC LIMIT ?",
        (EVENT, iso_after(-7 * 86_400), person, SHOWN),
    )
    found = ((row, json.loads(row["payload"])) for row in rows)
    return [
        (str(p["key"]), str(row["project_id"]), p["what"], str(row["ts"]))
        for row, p in found
        if row["project_id"] in projects
    ]
