"""Activity feed query: filtered events newest first, plus the per-row detail.

Detail (a comment excerpt or a field change) is loaded per page with one query per relation
(comments, history), never per event.
"""

import json
import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.activity import ActivityChange, ReportRef
from crewhub_loops.contracts.events import FEED_TYPES
from crewhub_loops.domain import outside
from crewhub_loops.domain.common import Reader, decode_cursor, encode_cursor
from crewhub_loops.domain.event_visibility import feed_clause
from crewhub_loops.domain.projects import get_project
from crewhub_loops.timeutil import parse_iso, to_iso

REPORT_ROWS = ("report.created", "report.commented")
# The watchdog acts as `system`, but a stall or a resume is the point of the observe milestone:
# these rows stay in the default feed (`excludeSystem`). Other system rows (forwarded receipts)
# need `system=show`; an explicit actor filter (`actorKind=user|agent`) still hides them.
WATCHDOG_TYPES = ("ticket.stalled", "ticket.resumed")
# CL-498: a release's or an automation's report is written by `system` and is the point of it:
# its row stays in the default feed
SYSTEM_SHOWN_TYPES = (*WATCHDOG_TYPES, "report.created")
EXCERPT_CHARS = 140
# History rows are written in the same transaction as their event, a few milliseconds before it.
_HISTORY_WINDOW = timedelta(seconds=2)
_CHANGE_FIELDS = ("status", "assignee", "priority", "waiting_on", "title", "kind", "project")
_PRINCIPAL_FIELDS = ("assignee", "waiting_on")


def _marks(values: Sequence[object]) -> str:
    return ", ".join("?" for _ in values)


def _named(prefix: str, values: Sequence[object], params: dict[str, Any]) -> str:
    """`:p0, :p1, ...` for `values`, which are added to `params` under those names."""
    names = [f"{prefix}{i}" for i in range(len(values))]
    params.update(zip(names, values, strict=True))
    return ", ".join(f":{name}" for name in names)


def _type_clause(types: Sequence[str]) -> str | None:
    """SQL for the `types` filter; several types are OR-ed, none or an unknown set means all."""
    parts: list[str] = []
    if "created" in types:
        parts.append("e.type = 'ticket.created'")
    if "comments" in types:
        parts.append("e.type IN ('comment.created', 'comment.updated', 'comment.deleted')")
    if "status" in types:
        # Status only changes through a move; a PATCH cannot carry it.
        parts.append("e.type = 'ticket.moved'")
    if "reports" in types:
        parts.append("e.type IN ('report.created', 'report.commented')")
    return None if not parts else "(" + " OR ".join(parts) + ")"


def list_activity(
    reader: Reader,
    *,
    limit: int,
    cursor: str | None = None,
    projects: Sequence[str] = (),
    types: Sequence[str] = (),
    actor_kinds: Sequence[str] = (),
    exclude_system: bool = False,
    viewer_id: str | None = None,
) -> tuple[list[sqlite3.Row], str | None]:
    """Events newest first; the cursor is the last seq of the previous page."""
    # CL-654 step 4: ONE statement, every value a NAMED parameter (a statement cannot mix both
    # styles); the visibility rule brings its own (`:ev_viewer`), no caller binds a placeholder of
    # it. CL-654 step 2: the feed names its rows (`contracts/events.py`); a new type is hidden
    # until it is listed there.
    params: dict[str, Any] = {}
    where = [f"e.type IN ({_named('ft', sorted(FEED_TYPES), params)})"]
    visible, rule_params = feed_clause(viewer_id)
    where.append(visible)
    params.update(rule_params)
    after = decode_cursor(cursor, 1)
    if after is not None:
        # bool is an int subclass; SQLite integers are 64-bit signed
        if type(after[0]) is not int or not 0 <= after[0] <= 2**63 - 1:  # noqa: E721
            raise ApiError("validation_error", "Invalid cursor")
        where.append("e.seq < :after")
        params["after"] = after[0]
    if projects:
        ids = [str(get_project(reader, slug)["id"]) for slug in dict.fromkeys(projects)]
        where.append(f"e.project_id IN ({_named('pj', ids, params)})")
    clause = _type_clause(types)
    if clause is not None:
        where.append(clause)
    # CL-498: a report row of a report that is deleted or archived, or of a comment that is
    # deleted, is no activity; `visible_clause` is the one rule of which report rows are listed
    from crewhub_loops.domain.reports import (
        visible_clause,  # noqa: PLC0415 - reports import comments, which meet us
    )

    live = visible_clause("r")
    where.append(
        "(e.type NOT IN ('report.created', 'report.commented') OR EXISTS (SELECT 1 FROM reports r"  # noqa: S608
        f" WHERE r.id = json_extract(e.payload, '$.reportId') AND {live}"
        " AND ((e.type = 'report.created' AND r.recovered_at IS NULL)"
        " OR (e.type = 'report.commented' AND EXISTS (SELECT 1 FROM report_comments c"
        " WHERE c.id = json_extract(e.payload, '$.commentId') AND c.deleted_at IS NULL)))))"
    )
    kinds = list(dict.fromkeys(actor_kinds))
    keep_watchdog = (
        exclude_system and not kinds
    )  # no explicit actor filter: the watchdog's rows stay
    if exclude_system:
        kinds = [k for k in kinds if k != "system"] or ["user", "agent"]
    if kinds and keep_watchdog:
        where.append(
            f"(p.kind IN ({_named('ak', kinds, params)})"
            f" OR e.type IN ({_named('ss', SYSTEM_SHOWN_TYPES, params)}))"
        )
    elif kinds:
        where.append(f"p.kind IN ({_named('ak', kinds, params)})")
    params["limit"] = limit + 1
    rows = reader.query(
        "SELECT e.* FROM events e JOIN principals p ON p.id = e.actor_id"  # noqa: S608
        f" WHERE {' AND '.join(where)} ORDER BY e.seq DESC LIMIT :limit",
        params,
    )
    page = rows[:limit]
    next_cursor = encode_cursor([page[-1]["seq"]]) if len(rows) > limit else None
    return page, next_cursor


def _printable(text: str) -> str:
    """Control characters become spaces (newlines, tabs), format and bidi controls vanish."""
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat == "Cc":
            out.append(" ")
        elif cat != "Cf":
            out.append(ch)
    return "".join(out)


def excerpt(text: str | None, limit: int = EXCERPT_CHARS) -> str | None:
    """One line of at most `limit` characters (default `EXCERPT_CHARS`), cut at a word."""
    flat = re.sub(r"\s+", " ", _printable(text or "")).strip()
    if not flat:
        return None
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit // 2 else cut).rstrip() + "…"


class Detail:
    """What a row shows below the title, keyed by event seq."""

    def __init__(self) -> None:
        self.excerpt: str | None = None
        self.excerpt_from_outside = False
        self.change: ActivityChange | None = None
        self.system_code: str | None = None
        self.report: ReportRef | None = None


def _value(raw: str | None) -> str | None:
    if raw is None:
        return None
    value = json.loads(raw)
    return None if value is None else str(value)


def _updates_by_ticket(rows: Sequence[sqlite3.Row]) -> dict[str, list[sqlite3.Row]]:
    out: dict[str, list[sqlite3.Row]] = {}
    for r in sorted(rows, key=lambda r: int(r["seq"])):
        if r["type"] == "ticket.updated" and r["ticket_id"]:
            out.setdefault(str(r["ticket_id"]), []).append(r)
    return out


def details(reader: Reader, rows: Sequence[sqlite3.Row]) -> dict[int, Detail]:
    out = {int(r["seq"]): Detail() for r in rows}
    payloads = {int(r["seq"]): json.loads(r["payload"]) for r in rows}

    comment_ids = [
        str(p["commentId"])
        for r in rows
        if r["type"] in ("comment.created", "comment.updated")
        and "commentId" in (p := payloads[int(r["seq"])])
    ]
    comments: dict[str, sqlite3.Row] = {}
    if comment_ids:
        comments = {
            str(c["id"]): c
            for c in reader.query(
                "SELECT id, kind, system_code, body_text, deleted_at FROM comments"  # noqa: S608
                f" WHERE id IN ({_marks(comment_ids)})",
                tuple(comment_ids),
            )
        }
    updates = _updates_by_ticket(rows)
    history: dict[str, list[sqlite3.Row]] = {}
    if updates:
        stamps = [parse_iso(r["ts"]) for rows_of in updates.values() for r in rows_of]
        ticket_ids = sorted(updates)
        for h in reader.query(
            "SELECT ticket_id, actor_id, field, old, new, ts FROM ticket_history"  # noqa: S608
            f" WHERE ticket_id IN ({_marks(ticket_ids)}) AND field IN ({_marks(_CHANGE_FIELDS)})"
            " AND ts >= ? AND ts <= ? ORDER BY id",
            (
                *ticket_ids,
                *_CHANGE_FIELDS,
                to_iso(min(stamps) - _HISTORY_WINDOW),
                to_iso(max(stamps)),
            ),
        ):
            history.setdefault(str(h["ticket_id"]), []).append(h)

    wanted: set[str] = set()
    changes: dict[int, tuple[str, str | None, str | None]] = {}
    for r in rows:
        if r["type"] == "ticket.moved":
            p = payloads[int(r["seq"])]
            # CL-89: a rejection reads as the status `rejected` (Done, won't do) in the feed
            was = "rejected" if p.get("resolutionCleared") else p.get("from")
            now = "rejected" if p.get("resolution") else p.get("to")
            if (
                was != now
            ):  # a reorder inside a column (a rejected ticket's too) is no status change
                changes[int(r["seq"])] = ("status", was, now)
    # A `ticket.updated` event follows its history rows in one transaction: its change is the latest
    # row of the same actor and one of the changed fields, at most `_HISTORY_WINDOW` before it.
    for tid, rows_of in updates.items():
        for r in rows_of:
            at = parse_iso(r["ts"])
            changed = payloads[int(r["seq"])].get("changed", [])
            for h in reversed(history.get(tid, [])):
                lag = at - parse_iso(h["ts"])
                if (
                    h["actor_id"] == r["actor_id"]
                    and h["field"] in changed
                    and timedelta(0) <= lag <= _HISTORY_WINDOW
                ):
                    changes[int(r["seq"])] = (str(h["field"]), _value(h["old"]), _value(h["new"]))
                    break
    for field, old, new in changes.values():
        if field in _PRINCIPAL_FIELDS:
            wanted.update(v for v in (old, new) if v)
    names: dict[str, str] = {}
    if wanted:
        names = {
            str(p["id"]): str(p["display_name"])
            for p in reader.query(
                f"SELECT id, display_name FROM principals WHERE id IN ({_marks(sorted(wanted))})",  # noqa: S608
                tuple(sorted(wanted)),
            )
        }

    reports_by_id: dict[str, sqlite3.Row] = {}
    report_ids = sorted(
        {
            str(p["reportId"])
            for r in rows
            if r["type"] in REPORT_ROWS and "reportId" in (p := payloads[int(r["seq"])])
        }
    )
    if report_ids:
        reports_by_id = {
            str(x["id"]): x
            for x in reader.query(
                "SELECT id, number, title, summary FROM reports"  # noqa: S608
                f" WHERE id IN ({_marks(report_ids)})",
                tuple(report_ids),
            )
        }
    report_comments: dict[str, sqlite3.Row] = {}
    rc_ids = [
        str(p["commentId"])
        for r in rows
        if r["type"] == "report.commented" and "commentId" in (p := payloads[int(r["seq"])])
    ]
    if rc_ids:
        report_comments = {
            str(c["id"]): c
            for c in reader.query(
                "SELECT id, body_text, deleted_at FROM report_comments"  # noqa: S608
                f" WHERE id IN ({_marks(rc_ids)})",
                tuple(rc_ids),
            )
        }

    theirs = outside.comments(reader, comments)
    for r in rows:
        seq = int(r["seq"])
        detail = out[seq]
        if r["type"] in REPORT_ROWS:
            found = reports_by_id.get(str(payloads[seq].get("reportId")))
            if found is not None:
                detail.report = ReportRef(
                    number=int(found["number"]),
                    title=str(found["title"]),
                    summary=str(found["summary"]),
                )
                if r["type"] == "report.created":
                    detail.excerpt = excerpt(str(found["summary"]))
                else:
                    said = report_comments.get(str(payloads[seq].get("commentId")))
                    if said is not None and said["deleted_at"] is None:
                        detail.excerpt = excerpt(said["body_text"])
            continue
        comment = comments.get(str(payloads[seq].get("commentId")))
        if comment is not None and comment["deleted_at"] is None:
            if comment["kind"] == "system":
                detail.system_code = str(comment["system_code"])
            else:
                detail.excerpt = excerpt(comment["body_text"])
                detail.excerpt_from_outside = str(comment["id"]) in theirs
        if seq in changes:
            field, old, new = changes[seq]
            if field in _PRINCIPAL_FIELDS:
                old, new = (names.get(v, v) if v else None for v in (old, new))
            detail.change = ActivityChange(field=field, previous=old, current=new)  # type: ignore[arg-type]
    return out


def ticket_context(
    reader: Reader, ticket_ids: Sequence[str]
) -> tuple[dict[str, sqlite3.Row], dict[str, sqlite3.Row], dict[str, sqlite3.Row]]:
    """(last normal comment that has its text, latest `waiting_on` change, ticket) by ticket id.

    Each is one query that reads a single row per ticket in SQL (`idx_comments_ticket`,
    `idx_history_ticket`), so the cost follows the number of tickets, not their history.
    """
    ids = list(dict.fromkeys(ticket_ids))
    last: dict[str, sqlite3.Row] = {}
    waiting: dict[str, sqlite3.Row] = {}
    tickets: dict[str, sqlite3.Row] = {}
    if not ids:
        return last, waiting, tickets
    marks = _marks(ids)
    for c in reader.query(
        "SELECT c.id, c.ticket_id, c.author_id, c.body_text, c.created_at FROM comments c"  # noqa: S608
        f" WHERE c.ticket_id IN ({marks}) AND c.rowid = ("
        " SELECT c2.rowid FROM comments c2 WHERE c2.ticket_id = c.ticket_id"
        " AND c2.kind = 'normal' AND c2.deleted_at IS NULL"
        " AND json_extract(c2.body_json, '$.erased') IS NULL"
        " ORDER BY c2.created_at DESC, c2.rowid DESC LIMIT 1)",
        tuple(ids),
    ):
        last[str(c["ticket_id"])] = c
    for h in reader.query(
        "SELECT h.ticket_id, h.actor_id, h.new, h.ts FROM ticket_history h"  # noqa: S608
        f" WHERE h.ticket_id IN ({marks}) AND h.id = ("
        " SELECT max(h2.id) FROM ticket_history h2"
        " WHERE h2.ticket_id = h.ticket_id AND h2.field = 'waiting_on')",
        tuple(ids),
    ):
        waiting[str(h["ticket_id"])] = h
    for t in reader.query(
        f"SELECT id, created_by, created_at FROM tickets WHERE id IN ({marks})",  # noqa: S608
        tuple(ids),
    ):
        tickets[str(t["id"])] = t
    return last, waiting, tickets


def principals(reader: Reader, ids: Sequence[str]) -> list[sqlite3.Row]:
    """`id, kind, display_name` of the given principals in one query."""
    if not ids:
        return []
    return reader.query(
        f"SELECT id, kind, display_name FROM principals WHERE id IN ({_marks(ids)})",  # noqa: S608
        tuple(ids),
    )
