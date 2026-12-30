"""CL-498: reports. A report is an entry of a project with a title, a summary and an optional rich
body, with comments of its own (`report_comments`). Not a ticket: it has no status, key or board.

ONE validator (`validate`), ONE edit function per object, ONE `keep` for the history: every producer
(a person, an agent; later an automation, a release, a scheduled run) goes through
`create_report_in_tx`, so "always a title and a summary" holds for all of them.

Rights, as the note says (`docs/notes/cl498-reports.md` §4): any signed-in person and any agent that
the write boundary lets into the project may write; no new right. The author or an admin edits and
deletes a report; the author edits a comment, the author or an admin deletes it. A system write has
the actor `system`.

Who sees what: a report is read like a ticket is. Every signed-in principal reads every project
(PLAN §0 Q4), a builder key or a reader key reads an exact table of routes of its member projects
and the report routes are not in it, and the events of a report go through the SAME predicate as
every other event (`api/stream.event_visibility_sql`, which the activity feed and the stream use).
`visible_clause` is the one place that says which report ROWS are listed.
"""

import logging
import sqlite3
import unicodedata
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit, plugin_answers, report_input, role_asks, write_journal
from crewhub_loops.domain.agent_validation import key_like, redact_key_like
from crewhub_loops.domain.comments import mentioned_parties, thread_root
from crewhub_loops.domain.common import (
    Reader,
    decode_cursor,
    encode_cursor,
    load_party,
    require_party,
)
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.routing import Route, route_report_comment
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

logger = logging.getLogger(__name__)

TITLE_MAX = 120
SUMMARY_MAX = 500
LIST_LIMIT = 100
AGENT_REPORTS_PER_DAY = 20  # per agent, per project
SYSTEM_REPORTS_PER_DAY = 100  # by `system` (automations, releases), per project
AGENT_COMMENTS_PER_DAY = 50  # per agent, per report
SOURCES = ("manual", "agent", "automation", "release", "scheduled")

Hook = Callable[[Tx, sqlite3.Row], None]


# -- the one validator ----------------------------------------------------------------------------


def _line(value: object, field: str, maximum: int) -> str:
    """A title or a summary: plain text on ONE line. A line break, a control, a bidi override or any
    other format character is REFUSED, not cleaned: the text is shown in lists, notifications and
    the postman line, where it must not forge a second line."""
    if not isinstance(value, str):
        raise ApiError("validation_error", f"The {field} must be text", {"field": field})
    text = value.strip()
    if any(
        unicodedata.category(c)[0] == "C" or unicodedata.category(c) in ("Zl", "Zp") for c in text
    ):
        raise ApiError(
            "validation_error",
            f"The {field} is one plain line: no line breaks or control characters",
            {"field": field},
        )
    if not 1 <= len(text) <= maximum:
        raise ApiError(
            "validation_error",
            f"The {field} is required, at most {maximum} characters",
            {"field": field, "max": maximum},
        )
    refuse_key_like(text, field)
    return text


def refuse_key_like(text: str, what: str) -> None:
    """The same refusal as a chat message (`dm._insert`): text that looks like a credential is not
    stored, because a report is read by everyone who reads the project. A pattern match only."""
    if key_like(text):
        raise ApiError(
            "validation_error",
            f"The {what} looks like a key",
            {"field": what, "reason": "key_like"},
        )


def validate(title: object, summary: object) -> tuple[str, str]:
    """(title, summary), cleaned, or a 400 that names the field. The only place that decides."""
    return _line(title, "title", TITLE_MAX), _line(summary, "summary", SUMMARY_MAX)


# -- reading --------------------------------------------------------------------------------------


def visible_clause(alias: str = "r", *, include_archived: bool = False) -> str:
    """Which report rows are listed: not deleted, and (by default) not archived. Reading the project
    itself is open to every signed-in principal and refused to the keys with a table of routes (see
    the module note), so this is the one clause every list asks."""
    clause = f"{alias}.deleted_at IS NULL"
    return clause if include_archived else f"{clause} AND {alias}.archived_at IS NULL"


def get_report(reader: Reader, slug: str, number: int) -> sqlite3.Row:
    """The report `number` of the project `slug`, with its project's slug; 404 for a deleted one."""
    visible = visible_clause("r", include_archived=True)
    row = reader.query_one(
        "SELECT r.*, p.slug AS project_slug FROM reports r JOIN projects p ON p.id = r.project_id"  # noqa: S608
        f" WHERE p.slug = ? AND r.number = ? AND {visible}",
        (slug, number),
    )
    if row is None:
        raise ApiError("not_found", "Report not found")
    return row


def list_reports(
    reader: Reader,
    *,
    slug: str | None = None,
    source: str | None = None,
    author_id: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
    include_archived: bool = False,
    only_archived: bool = False,
) -> tuple[list[sqlite3.Row], str | None]:
    """Newest first, cursor-paged, across projects or in one. `only_archived`: the archive list."""
    limit = min(max(limit, 1), LIST_LIMIT)
    where = [visible_clause("r", include_archived=include_archived or only_archived)]
    if only_archived:
        where.append("r.archived_at IS NOT NULL")
    params: list[Any] = []
    if slug is not None:
        where.append("r.project_id = ?")
        params.append(str(get_project(reader, slug)["id"]))
    if source is not None:
        if source not in SOURCES:
            raise ApiError("validation_error", "Unknown source", {"field": "source"})
        where.append("r.source = ?")
        params.append(source)
    if author_id is not None:
        where.append("r.author_id = ?")
        params.append(author_id)
    after = decode_cursor(cursor, 1)
    if after is not None:
        if type(after[0]) is not int or not 0 <= after[0] <= 2**63 - 1:  # noqa: E721
            raise ApiError("validation_error", "Invalid cursor")
        where.append(
            "(r.created_at, r.rowid) < (SELECT created_at, rowid FROM reports WHERE rowid = ?)"
        )
        params.append(after[0])
    rows = reader.query(
        "SELECT r.*, r.rowid AS n, p.slug AS project_slug FROM reports r"  # noqa: S608
        f" JOIN projects p ON p.id = r.project_id WHERE {' AND '.join(where)}"
        " ORDER BY r.created_at DESC, r.rowid DESC LIMIT ?",
        (*params, limit + 1),
    )
    page = rows[:limit]
    return page, (encode_cursor([page[-1]["n"]]) if len(rows) > limit else None)


def count_archived(reader: Reader, slug: str | None = None) -> int:
    """How many archived (not deleted) reports there are, in one project or in all."""
    where = "deleted_at IS NULL AND archived_at IS NOT NULL"
    params: tuple[Any, ...] = ()
    if slug is not None:
        where += " AND project_id = ?"
        params = (str(get_project(reader, slug)["id"]),)
    row = reader.query_one(f"SELECT count(*) AS n FROM reports WHERE {where}", params)  # noqa: S608
    return 0 if row is None else int(row["n"])


def comment_counts(reader: Reader, report_ids: list[str]) -> dict[str, int]:
    if not report_ids:
        return {}
    marks = ", ".join("?" for _ in report_ids)
    return {
        str(r["report_id"]): int(r["n"])
        for r in reader.query(
            f"SELECT report_id, count(*) AS n FROM report_comments WHERE report_id IN ({marks})"  # noqa: S608
            " AND deleted_at IS NULL GROUP BY report_id",
            tuple(report_ids),
        )
    }


# -- writing a report -----------------------------------------------------------------------------


def _since_a_day() -> str:
    return to_iso(utcnow() - timedelta(days=1))


def _too_many(what: str, cap: int) -> ApiError:
    return ApiError("too_many_requests", f"At most {cap} {what} a day", {"max": cap}, status=429)


def create_report(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    title: object,
    summary: object,
    body: dict[str, Any] | None,
    body_text: str = "",
    source: str = "manual",
    source_ref: str | None = None,
    extra: Hook | None = None,
) -> sqlite3.Row:
    with write_tx(db, bus) as tx:
        report = create_report_in_tx(
            tx,
            slug,
            actor_id=actor_id,
            title=title,
            summary=summary,
            body=body,
            body_text=body_text,
            source=source,
            source_ref=source_ref,
            extra=extra,
        )
        role_asks.ask(tx, actor_id, "project.reports", str(report["project_id"]))
        return report


def create_report_in_tx(
    tx: Tx,
    slug: str,
    *,
    actor_id: str,
    title: object,
    summary: object,
    body: dict[str, Any] | None,
    body_text: str = "",
    source: str = "manual",
    source_ref: str | None = None,
    extra: Hook | None = None,
    payload_extra: dict[str, Any] | None = None,
    recovered_publication: str | None = None,
) -> sqlite3.Row:
    """The ONE way a report is made, in the caller's transaction (an automation applies it inside
    the event's). `extra` binds the attachments with the new row; `payload_extra` is added to the
    event (an automation says which one made it)."""
    if source not in SOURCES:
        raise ApiError("validation_error", "Unknown source", {"field": "source"})
    if recovered_publication is not None and (source != "release" or actor_id != SYSTEM):
        raise ApiError("validation_error", "Only a release report can be recovered")
    project = get_project(tx, slug)
    require_active_project(tx, str(project["id"]))
    clean_title, clean_summary = validate(title, summary)
    if body is not None:
        refuse_key_like(dumps(body), "body")
    actor = require_party(tx, actor_id)
    since = _since_a_day()
    if actor.kind in ("agent", "system"):
        agent = actor.kind == "agent"
        cap = AGENT_REPORTS_PER_DAY if agent else SYSTEM_REPORTS_PER_DAY
        made = tx.query_one(
            "SELECT count(*) AS n FROM reports WHERE project_id = ? AND author_id = ?"
            " AND COALESCE(recovered_at, created_at) >= ?",
            (project["id"], actor_id, since),
        )
        if made is not None and int(made["n"]) >= cap:
            raise _too_many(
                "reports from one agent in a project"
                if agent
                else "automatic reports in a project",
                cap,
            )
    top = tx.query_one(
        "SELECT COALESCE(MAX(number), 0) AS top FROM reports WHERE project_id = ?",
        (project["id"],),
    )
    number = (int(top["top"]) if top is not None else 0) + 1
    report_id = new_id(PREFIXES["report"])
    now = now_iso()
    tx.execute(
        "INSERT INTO reports (id, project_id, number, title, summary, body_json, body_text,"
        " author_id, source, source_ref, created_at, recovered_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            report_id,
            project["id"],
            number,
            clean_title,
            clean_summary,
            None if body is None else dumps(body),
            body_text if body is not None else "",
            actor_id,
            source,
            source_ref,
            recovered_publication or now,
            now if recovered_publication else None,
        ),
    )
    tx.emit(
        "report.created",
        actor_id=actor_id,
        project_id=str(project["id"]),
        payload={
            "reportId": report_id,
            "number": number,
            "source": source,
            **(payload_extra or {}),
        },
    )
    audit.record(
        tx,
        actor_id=actor_id,
        action="report.create",
        target_id=report_id,
        outcome="created",
        evidence={"number": number, "source": source, "project": str(project["slug"])},
    )
    row = get_report(tx, str(project["slug"]), number)
    if extra is not None:
        extra(tx, row)
    return row


def keep(tx: Tx, report: sqlite3.Row, actor_id: str) -> None:
    """The ONE writer of `report_revisions` (CL-498, the edit history; append-only by trigger):
    keeps the PREVIOUS title, summary and body of a report, with the version they had and who
    replaces them. Called by `update_report_in_tx` in the transaction of the edit."""
    tx.execute(
        "INSERT INTO report_revisions (report_id, version, actor_id, ts, title, summary, body_json,"
        " body_text) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            report["id"],
            report["version"],
            actor_id,
            now_iso(),
            report["title"],
            report["summary"],
            report["body_json"],
            str(report["body_text"] or ""),
        ),
    )


REVISIONS_LIST_LIMIT = 50  # the edit history of a report (a ticket's body revisions take 100)


def list_revisions(
    reader: Reader, report_id: str, *, limit: int = REVISIONS_LIST_LIMIT
) -> list[sqlite3.Row]:
    """The newest `limit` revisions of the report, newest first (the history `keep` writes; a
    revision is a copy of text the report itself showed before, so it is as visible as the
    report is)."""
    return reader.query(
        "SELECT * FROM report_revisions WHERE report_id = ? ORDER BY id DESC LIMIT ?",
        (report_id, min(max(limit, 1), REVISIONS_LIST_LIMIT)),
    )


def _may_change(report: sqlite3.Row, actor_id: str, is_admin: bool) -> None:
    if report["author_id"] != actor_id and not is_admin:
        raise ApiError("forbidden", "Only the author or an admin can change a report")


def update_report(
    db: Database,
    bus: Bus | None,
    slug: str,
    number: int,
    *,
    actor_id: str,
    is_admin: bool,
    title: object | None,
    summary: object | None,
    body: dict[str, Any] | None,
    body_text: str = "",
    body_given: bool = False,
    before: Hook | None = None,
    extra: Hook | None = None,
) -> sqlite3.Row:
    """The author or an admin changes the title, the summary and/or the body (`body_given`: the
    request carried one, an empty one clears it). Nothing that really changes is a true no-op: no
    revision, event or `edited_at`. Every real change keeps the previous values first. `before`
    sees the report with the body that is about to be replaced (CL-966)."""
    with write_tx(db, bus) as tx:
        report = get_report(tx, slug, number)
        require_active_project(tx, str(report["project_id"]))
        _may_change(report, actor_id, is_admin)
        new_title, new_summary = validate(
            report["title"] if title is None else title,
            report["summary"] if summary is None else summary,
        )
        if body_given and body is not None:
            refuse_key_like(dumps(body), "body")
        new_json = (
            report["body_json"] if not body_given else (None if body is None else dumps(body))
        )
        new_text = str(report["body_text"] or "") if not body_given else (body_text if body else "")
        changed = [
            name
            for name, differs in (
                ("title", new_title != report["title"]),
                ("summary", new_summary != report["summary"]),
                ("body", new_json != report["body_json"]),
            )
            if differs
        ]
        written = write_journal.net_changes(tx.conn)
        row = report
        if before is not None and "body" in changed:
            before(tx, report)
        if changed:
            keep(tx, report, actor_id)
            tx.execute(
                "UPDATE reports SET title = ?, summary = ?, body_json = ?, body_text = ?,"
                " version = version + 1, edited_at = ? WHERE id = ?",
                (new_title, new_summary, new_json, new_text, now_iso(), report["id"]),
            )
            tx.emit(
                "report.updated",
                actor_id=actor_id,
                project_id=str(report["project_id"]),
                payload={"reportId": report["id"], "number": number, "changed": changed},
            )
            audit.record(
                tx,
                actor_id=actor_id,
                action="report.edit",
                target_id=str(report["id"]),
                outcome="edited",
                evidence={
                    "number": number,
                    "version": int(report["version"]) + 1,
                    "changed": changed,
                    "project": slug,
                },
            )
            row = get_report(tx, slug, number)
        if extra is not None:
            extra(tx, row)  # the binding of a file that is already in the text is a no-op
        # only now is it known whether a file was new
        if write_journal.net_changes(tx.conn) != written:
            role_asks.ask(
                tx,
                actor_id,
                "project.reports_change",
                str(report["project_id"]),
                on=("report", str(report["id"])),
            )
        return row


def delete_report(
    db: Database, bus: Bus | None, slug: str, number: int, *, actor_id: str, is_admin: bool
) -> None:
    """Soft delete by the author or an admin. A deleted report answers 404, like a missing one."""
    with write_tx(db, bus) as tx:
        report = get_report(tx, slug, number)
        require_active_project(tx, str(report["project_id"]))
        _may_change(report, actor_id, is_admin)
        role_asks.ask(
            tx,
            actor_id,
            "project.reports_change",
            str(report["project_id"]),
            on=("report", str(report["id"])),
        )
        tx.execute("UPDATE reports SET deleted_at = ? WHERE id = ?", (now_iso(), report["id"]))
        tx.emit(
            "report.deleted",
            actor_id=actor_id,
            project_id=str(report["project_id"]),
            payload={"reportId": report["id"], "number": number},
        )
        audit.record(
            tx,
            actor_id=actor_id,
            action="report.delete",
            target_id=str(report["id"]),
            outcome="deleted",
            evidence={"number": number, "project": slug},
        )


# -- comments -------------------------------------------------------------------------------------


def get_comment(reader: Reader, report_id: str, comment_id: str) -> sqlite3.Row:
    row = reader.query_one(
        "SELECT * FROM report_comments WHERE id = ? AND report_id = ?", (comment_id, report_id)
    )
    if row is None:
        raise ApiError("not_found", "Comment not found")
    return row


def comment_routes(
    tx: Reader, report: sqlite3.Row, actor_id: str, body_text: str, body: dict[str, Any]
) -> list[Route]:
    """Who a comment on this report reaches (`routing.route_report_comment`: the project lead
    always, for a person's comment)."""
    project = tx.query_one("SELECT lead_id FROM projects WHERE id = ?", (report["project_id"],))
    return route_report_comment(
        actor=require_party(tx, actor_id),
        author=load_party(tx, report["author_id"]),
        mentioned=mentioned_parties(tx, body_text, body, report=True),  # type: ignore[arg-type]
        lead=load_party(tx, None if project is None else str(project["lead_id"])),
        report_deleted=report["deleted_at"] is not None,
    )


def create_comment(
    db: Database,
    bus: Bus | None,
    slug: str,
    number: int,
    *,
    actor_id: str,
    body: dict[str, Any],
    body_text: str,
    parent_id: str | None = None,
    extra: Hook | None = None,
) -> sqlite3.Row:
    """Add a comment to a report and tell who it concerns: one delivery (reason `report_comment`,
    the report and comment pointers) per route of `routing.route_report_comment`, in the same
    transaction. A person's comment always reaches the project lead (the owner, Q8)."""
    with write_tx(db, bus) as tx:
        report = get_report(tx, slug, number)
        require_active_project(tx, str(report["project_id"]))
        refuse_key_like(dumps(body), "comment")
        actor = require_party(tx, actor_id)
        if actor.kind == "agent":
            made = tx.query_one(
                "SELECT count(*) AS n FROM report_comments WHERE report_id = ? AND author_id = ?"
                " AND created_at >= ?",
                (report["id"], actor_id, _since_a_day()),
            )
            if made is not None and int(made["n"]) >= AGENT_COMMENTS_PER_DAY:
                raise _too_many("comments from one agent on a report", AGENT_COMMENTS_PER_DAY)
        role_asks.ask(tx, actor_id, "project.reports", str(report["project_id"]))
        comment_id = new_id(PREFIXES["report_comment"])
        root_id = thread_root(
            tx, "report_comments", "report_id", str(report["id"]), parent_id, comment_id
        )
        tx.execute(
            "INSERT INTO report_comments (id, report_id, parent_id, root_id, author_id, body_json,"
            " body_text, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                comment_id,
                report["id"],
                parent_id,
                root_id,
                actor_id,
                dumps(body),
                body_text,
                now_iso(),
            ),
        )
        seq = tx.emit(
            "report.commented",
            actor_id=actor_id,
            project_id=str(report["project_id"]),
            payload={
                "reportId": report["id"],
                "number": number,
                "commentId": comment_id,
                "parentId": parent_id,
            },
        )
        for route in comment_routes(tx, report, actor_id, body_text, body):
            tx.add_report_delivery(seq, route.recipient_id, str(report["id"]), comment_id)
        row = get_comment(tx, str(report["id"]), comment_id)
        if extra is not None:
            extra(tx, row)
        return row


def update_comment(
    db: Database,
    bus: Bus | None,
    slug: str,
    number: int,
    comment_id: str,
    *,
    actor_id: str,
    body: dict[str, Any],
    body_text: str,
    before: Hook | None = None,
    extra: Hook | None = None,
) -> sqlite3.Row:
    """Author-only edit. An unchanged body changes nothing at all."""
    with write_tx(db, bus) as tx:
        report = get_report(tx, slug, number)
        require_active_project(tx, str(report["project_id"]))
        row = get_comment(tx, str(report["id"]), comment_id)
        if row["author_id"] != actor_id or row["deleted_at"]:
            raise ApiError("forbidden", "Only the author can edit a comment")
        refuse_key_like(dumps(body), "comment")
        written = write_journal.net_changes(tx.conn)
        if dumps(body) != row["body_json"] or body_text != row["body_text"]:
            if before is not None:
                before(tx, row)
            tx.execute(
                "UPDATE report_comments SET body_json = ?, body_text = ?, edited_at = ?"
                " WHERE id = ?",
                (dumps(body), body_text, now_iso(), comment_id),
            )
            tx.emit(
                "report.comment_updated",
                actor_id=actor_id,
                project_id=str(report["project_id"]),
                payload={"reportId": report["id"], "number": number, "commentId": comment_id},
            )
        updated = get_comment(tx, str(report["id"]), comment_id)
        if extra is not None:
            extra(tx, updated)
        # only now is it known whether a file was new
        if write_journal.net_changes(tx.conn) != written:
            role_asks.ask(
                tx,
                actor_id,
                "project.report_comment_edit",
                str(report["project_id"]),
                on=("report_comment", comment_id),
            )
        return updated


def may_delete_comment(row: sqlite3.Row, actor_id: str, is_admin: bool) -> bool:
    """The author or an admin. The deletion asks this, and the list asks it for the button."""
    return bool(row["author_id"] == actor_id or is_admin)


def delete_comment(
    db: Database,
    bus: Bus | None,
    slug: str,
    number: int,
    comment_id: str,
    *,
    actor_id: str,
    is_admin: bool,
    files: Hook | None = None,
) -> None:
    """Soft delete by the author or an admin; a repeat is a no-op. `files` takes the comment's
    files along, while it is still there and in this transaction."""
    with write_tx(db, bus) as tx:
        report = get_report(tx, slug, number)
        require_active_project(tx, str(report["project_id"]))
        row = get_comment(tx, str(report["id"]), comment_id)
        if not may_delete_comment(row, actor_id, is_admin):
            raise ApiError("forbidden", "Only the author or an admin can delete a comment")
        if row["deleted_at"] is not None:
            return
        role_asks.ask(
            tx,
            actor_id,
            "project.reports_change",
            str(report["project_id"]),
            on=("report_comment", comment_id),
        )
        if files is not None:
            files(tx, row)
        tx.execute(
            "UPDATE report_comments SET deleted_at = ? WHERE id = ?", (now_iso(), comment_id)
        )
        tx.emit(
            "report.comment_deleted",
            actor_id=actor_id,
            project_id=str(report["project_id"]),
            payload={"reportId": report["id"], "number": number, "commentId": comment_id},
        )


def list_comments(
    reader: Reader, report_id: str, *, limit: int = 50, cursor: str | None = None
) -> tuple[list[sqlite3.Row], str | None]:
    """Oldest first, whole threads: `limit` root comments per page plus all their replies."""
    after = decode_cursor(cursor, 1)
    params: list[object] = [report_id]
    where = "report_id = ? AND parent_id IS NULL"
    if after is not None:
        if type(after[0]) is not int or not 0 <= after[0] <= 2**63 - 1:  # noqa: E721
            raise ApiError("validation_error", "Invalid cursor")
        where += " AND rowid > ?"
        params.append(after[0])
    roots = reader.query(
        f"SELECT rowid AS n, id FROM report_comments WHERE {where} ORDER BY rowid LIMIT ?",  # noqa: S608
        (*params, limit + 1),
    )
    page = roots[:limit]
    if not page:
        return [], None
    next_cursor = encode_cursor([page[-1]["n"]]) if len(roots) > limit else None
    marks = ", ".join("?" for _ in page)
    rows = reader.query(
        f"SELECT * FROM report_comments WHERE root_id IN ({marks}) ORDER BY rowid",  # noqa: S608
        tuple(r["id"] for r in page),
    )
    return rows, next_cursor


# -- reports made by the system: facts only (CL-498 S4) ---------------------------------------
# Titles, summaries and bodies below are built from FACTS (a version, a count, a ticket key and
# title as TEXT nodes). Nothing is interpolated into markup: a ticket title is data in a text node.

SYSTEM = "system"
FACTS_SHOWN = 50  # tickets listed in a release report; the rest is a count


def plain(value: object, limit: int) -> str:
    """One line of plain text: controls, separators and format characters become spaces, runs of
    space one space, at most `limit` characters."""
    text = "".join(
        " " if unicodedata.category(c)[0] == "C" or unicodedata.category(c) in ("Zl", "Zp") else c
        for c in str(value)
    )
    return " ".join(text.split())[:limit].rstrip()


def copied(value: object, limit: int) -> str:
    """`plain` of a text an AUTOMATIC writer copies into a report and did not write (a ticket title,
    a release label): what the validator refuses (`agent_validation.key_like`) is replaced by
    `[redacted]` first, so the copy is never refused and the report is not lost. The redaction runs
    before the cut."""
    return plain(redact_key_like(plain(value, 10_000)), limit)


def facts_body(lines: list[str], bullets: list[str] | None = None) -> tuple[dict[str, Any], str]:
    """(envelope, plain text) of a few paragraphs and an optional bullet list, all TEXT nodes."""
    content: list[dict[str, Any]] = [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]} for line in lines if line
    ]
    if bullets:
        content.append(
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [
                            {"type": "paragraph", "content": [{"type": "text", "text": item}]}
                        ],
                    }
                    for item in bullets
                ],
            }
        )
    envelope = {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": content}}
    return envelope, "\n".join([*lines, *(bullets or [])])


def rendered_facts(lines: tuple[str, ...], bullets: tuple[str, ...]) -> tuple[str, str]:
    """The two stored body fields for comparing an automatic report without writing one."""
    body, text = facts_body(list(lines), list(bullets))
    return dumps(body), text


class _ReportWriteError(Exception):
    """Distinguish a writer failure from an error in the savepoint itself."""


@dataclass(frozen=True, slots=True)
class Publication:
    """Core keeps the identities. Only the four display fields may reach a composer."""

    project_id: str
    project_slug: str
    release_id: str
    label: str
    day: str
    count: int
    members: tuple[tuple[str, str], ...]
    retry_step: int | None


def publication_facts(reader: Reader, release_id: str) -> Publication | None:
    """Capture in the publisher's transaction. Later edits cannot reconstruct these facts."""
    from crewhub_loops.domain.features import RELEASE_REPORT, RELEASES, feature_enabled
    from crewhub_loops.domain.releases import all_smoke

    # A retry needs a live publication. Even an archived or deleted report counts as saved.
    release = reader.query_one(
        "SELECT r.project_id, p.slug AS project_slug, r.version, r.title, r.number, r.published_at"
        ", r.report_retry_label, r.report_retry_step, r.report_retry_at"
        " FROM releases r JOIN projects p ON p.id = r.project_id AND p.archived_at IS NULL"
        " WHERE r.id = ? AND r.state = 'published' AND r.deleted_at IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM bundled_removals"
        " WHERE plugin_id = 'release-report' AND restored_at IS NULL)"
        " AND NOT EXISTS (SELECT 1 FROM reports WHERE source = 'release' AND source_ref = r.id)",
        (release_id,),
    )
    if release is None or not (
        feature_enabled(reader, str(release["project_id"]), RELEASE_REPORT)
        and feature_enabled(reader, str(release["project_id"]), RELEASES)
    ):
        return None
    label = release["report_retry_label"]
    # A partial marker cannot safely be treated as a fresh publication.
    if not (
        (label is None)
        == (release["report_retry_at"] is None)
        == (release["report_retry_step"] is None)
    ):
        return None
    if label is None:
        # Only the initial decision depends on today's smoke labels, including those
        # on members outside the preview. Eligibility is fixed once a retry is pending.
        ids = reader.query(
            "SELECT ticket_id FROM release_tickets WHERE release_id = ?", (release_id,)
        )
        if all_smoke(reader, [str(row["ticket_id"]) for row in ids]):
            return None
        count = len(ids)
        label = copied(release["version"] or release["title"] or f"#{release['number']}", 80)
    else:
        (size,) = reader.query(
            "SELECT count(*) AS n FROM release_tickets WHERE release_id = ?", (release_id,)
        )
        count = int(size["n"])
    preview = reader.query(
        "SELECT key, title FROM release_tickets WHERE release_id = ? ORDER BY position LIMIT ?",
        (release_id, FACTS_SHOWN),
    )
    return Publication(
        project_id=str(release["project_id"]),
        project_slug=str(release["project_slug"]),
        release_id=release_id,
        label=label,
        day=str(release["published_at"])[:10],
        count=count,
        retry_step=release["report_retry_step"],
        members=tuple((plain(m["key"], 40), copied(m["title"], 120)) for m in preview),
    )


# The original facts, the saved row and whether core chose keys only.
type WrittenReport = tuple[Publication, sqlite3.Row, bool]


def release_report_after_publish(tx: Tx, release_id: str) -> WrittenReport | None:
    """CL-498 (the owner, Q2): a report for a PUBLISHED release when the project's `release_report`
    flag is on (written ON for every new project; an admin switches it off) and its `releases`
    feature is on. Actor `system`, `source = 'release'`, `source_ref` = the release id (a unique
    index: one report per release). A failed report write leaves publication intact only after
    its savepoint rolls back successfully. A release made only of smoke tickets gets
    none (smoke data is not announced). The text is facts: the version or title, the date, the
    count and the tickets as `KEY title` text lines."""
    facts = publication_facts(tx, release_id)
    if facts is None:
        return None
    return _write_publication(tx, facts)


def _clear_retry(tx: Tx, release_id: str) -> None:
    tx.execute(
        "UPDATE releases SET report_retry_label = NULL, report_retry_step = NULL,"
        " report_retry_at = NULL, report_retry_expired_at = NULL WHERE id = ?",
        (release_id,),
    )


# Bound unattended delivery. An older publication keeps its original marker, also after a long
# outage or pause: an admin can still have its report written (`write_given_up_in_tx`, CL-955).
_AUTO_RETRY_WINDOW = timedelta(days=7)
_DUE_RELEASE_REPORT = (
    "SELECT r.id, r.state, r.deleted_at, r.report_retry_at, r.published_at,"
    " r.report_retry_expired_at, r.report_retry_label, r.report_retry_step,"
    " EXISTS (SELECT 1 FROM reports"
    " WHERE source = 'release' AND source_ref = r.id) AS saved"
    " FROM releases r WHERE r.report_retry_at <= ?"
    " AND r.report_retry_label IS NOT NULL AND r.report_retry_step IS NOT NULL"
    " AND r.published_at > ? AND r.report_retry_expired_at IS NULL"
    " ORDER BY r.report_retry_at, r.id LIMIT 1"
)


def _due(reader: Reader, now: datetime) -> sqlite3.Row | None:
    return reader.query_one(_DUE_RELEASE_REPORT, (to_iso(now), to_iso(now - _AUTO_RETRY_WINDOW)))


def _expired(reader: Reader, now: datetime) -> str | None:
    row = reader.query_one(
        "SELECT id FROM releases WHERE report_retry_at IS NOT NULL"
        " AND report_retry_step IS NOT NULL AND report_retry_label IS NOT NULL"
        " AND published_at <= ? AND report_retry_expired_at IS NULL"
        " ORDER BY report_retry_at, id LIMIT 1",
        (to_iso(now - _AUTO_RETRY_WINDOW),),
    )
    return str(row["id"]) if row else None


def release_report_due(reader: Reader, *, now: datetime) -> bool:
    """A read-only hint. An expired marker needs one final, durable transition."""
    return _due(reader, now) is not None or _expired(reader, now) is not None


def retry_due_release_report(
    db: Database,
    bus: Bus | None,
    *,
    target: report_input.ReportInput | None = None,
    stopping: Callable[[], bool] = lambda: False,
) -> bool:
    """Process at most one record due now. Recheck after acquiring the write lock
    because another writer may have acted or the clock may have moved back.

    The same write transaction selects and resolves the record, so a second worker
    sees the new deadline or the completed report. No historical release is inferred
    to need a report. A disabled project must not block other projects in the queue.

    `stopping`: waiting for the database can outlast the server. Once it says yes, no report
    and no backoff is begun. The record stays due for the next start.
    """
    due = None
    expired = None

    def committed() -> None:
        if expired is not None:
            with suppress(Exception):
                logger.warning(
                    "reports: the report of release %s could not be written within seven days."
                    " It is given up. An admin can have it written on the page of the release",
                    expired,
                )
        if pending is not None:
            pending()

    try:
        with (
            report_input.pending(db, target) as pending,
            write_tx(db, bus, after_commit=committed) as tx,
        ):
            if stopping():
                return False
            now = utcnow()
            expired = _expired(tx, now)
            if expired is not None:
                tx.execute(
                    "UPDATE releases SET report_retry_expired_at = ? WHERE id = ?",
                    (to_iso(now), expired),
                )
            due = _due(tx, now)
            if due is None:
                return False
            release_id = str(due["id"])
            if due["saved"] or due["deleted_at"] is not None or due["state"] != "published":
                _clear_retry(tx, release_id)
                return True
            facts = publication_facts(tx, release_id)
            if facts is None:
                tx.execute(
                    "UPDATE releases SET report_retry_at = ? WHERE id = ?",
                    (to_iso(now + timedelta(minutes=5)), release_id),
                )
            else:
                written = _write_publication(tx, facts)
                if pending is not None:
                    pending.capture(written)
            return True
    except Exception:
        if due is not None and not stopping():
            # A full rollback loses any in-transaction backoff. Yield the queue to
            # other projects, preserving the original exception if storage is down.
            with suppress(Exception):
                _defer_unchanged_retry(db, due)
        raise


# Why a report that was given up cannot be written now, with the sentence of the refusal.
type Obstacle = Literal["archived", "plugin_removed", "switched_off"]
_OBSTACLES: dict[Obstacle, str] = {
    "archived": "This project is archived, so its release report cannot be written",
    "plugin_removed": "The plugin Release reports is removed, so the report cannot be written",
    "switched_off": "Release reports are off for this project, so the report cannot be written",
}


def given_up_since(reader: Reader, release: sqlite3.Row) -> str | None:
    """Since when the report of this release is given up. None: it is not. Only a published
    release without a report has one; an archived or deleted report counts as a report."""
    since = release["report_retry_expired_at"]
    if since is None or release["state"] != "published" or release["deleted_at"] is not None:
        return None
    saved = reader.query_one(
        "SELECT 1 FROM reports WHERE source = 'release' AND source_ref = ?", (release["id"],)
    )
    return None if saved is not None else str(since)


def obstacle(reader: Reader, project_id: str) -> Obstacle | None:
    """What keeps a release report of this project from being written now; the page says it too."""
    from crewhub_loops.domain.features import RELEASE_REPORT, RELEASES, feature_enabled

    if reader.query_one(
        "SELECT 1 FROM bundled_removals WHERE plugin_id = 'release-report' AND restored_at IS NULL"
    ):
        return "plugin_removed"
    if reader.query_one(
        "SELECT 1 FROM projects WHERE id = ? AND archived_at IS NOT NULL", (project_id,)
    ):
        return "archived"
    on = feature_enabled(reader, project_id, RELEASE_REPORT)
    return None if on and feature_enabled(reader, project_id, RELEASES) else "switched_off"


def write_given_up_in_tx(tx: Tx, release: sqlite3.Row) -> WrittenReport | None:
    """CL-955: the report of THIS release, which was given up, from the facts kept at its
    publication and with that date (`recovered_at` keeps it out of the activity). None: it has a
    report already, and nothing is written. It is written or refused: a refusal rolls back all of
    it, so the release stays given up and can be asked again. The caller checked who asks."""
    if given_up_since(tx, release) is None:
        saved = tx.query_one(
            "SELECT 1 FROM reports WHERE source = 'release' AND source_ref = ?", (release["id"],)
        )
        if saved is not None:
            return None
        raise ApiError(
            "conflict", "The report of this release was not given up", {"reason": "not_given_up"}
        )
    why = obstacle(tx, str(release["project_id"]))
    if why is not None:
        raise ApiError("conflict", _OBSTACLES[why], {"reason": why})
    facts = publication_facts(tx, str(release["id"]))
    written = (
        None
        if facts is None
        else _write_publication(tx, facts, recovered_publication=str(release["published_at"]))
    )
    if written is None:
        raise ApiError(
            "unavailable",
            "The report could not be written now. Try again later",
            {"reason": "not_written"},
            status=503,
        )
    return written


def _next_retry(previous: int | None) -> tuple[int, str]:
    step = 0 if previous is None else min(previous + 1, 6)
    return step, to_iso(utcnow() + timedelta(seconds=min(60 * 2**step, 3600)))


def _defer_unchanged_retry(db: Database, due: sqlite3.Row) -> None:
    """Never recreate a cleared marker or delay another worker's updated retry."""
    with write_tx(db, None) as tx:
        tx.execute(
            "UPDATE releases SET report_retry_step = ?, report_retry_at = ?"
            " WHERE id = ? AND state = ? AND deleted_at IS ?"
            " AND report_retry_at = ? AND report_retry_label = ? AND report_retry_step = ?"
            " AND (EXISTS (SELECT 1 FROM reports WHERE source = 'release'"
            " AND source_ref = releases.id)) = ?",
            (
                *_next_retry(due["report_retry_step"]),
                due["id"],
                due["state"],
                due["deleted_at"],
                due["report_retry_at"],
                due["report_retry_label"],
                due["report_retry_step"],
                due["saved"],
            ),
        )


def _own_text(facts: Publication) -> plugin_answers.ReportText:
    label, count = facts.label, facts.count
    tickets = f"{count} ticket{'' if count == 1 else 's'}"
    lines = [f"Release {label} was published on {facts.day} (UTC) with {tickets}."]
    if count > FACTS_SHOWN:
        lines.append(f"And {count - FACTS_SHOWN} more.")
    return plugin_answers.ReportText(
        title=f"Release {label}",
        summary=f"Release {label} published: {tickets}",
        lines=tuple(lines),
        bullets=tuple(f"{key} {title}" for key, title in facts.members),
        keys_only=tuple(key for key, _ in facts.members),
    )


def _report_text(tx: Tx, facts: Publication) -> plugin_answers.ReportText | None:
    """Core's own words, or the plugin's once it decides (CL-859). None: the plugin has no usable
    answer, so nothing is written now and the report stays due."""
    if not plugin_answers.decides(plugin_answers.REPORTS):
        return _own_text(facts)
    answer = plugin_answers.ask(plugin_answers.REPORTS, lambda: facts, tx)
    return answer if isinstance(answer, plugin_answers.ReportText) else None


def _write_publication(
    tx: Tx, facts: Publication, *, recovered_publication: str | None = None
) -> WrittenReport | None:
    release_id = facts.release_id
    said = _report_text(tx, facts)
    cause: BaseException | None = None
    for attempt, bullets in enumerate(() if said is None else (said.bullets, said.keys_only)):
        assert said is not None
        body, text = facts_body(list(said.lines), list(bullets))
        try:
            with tx.savepoint():
                try:
                    saved = create_report_in_tx(
                        tx,
                        facts.project_slug,
                        actor_id=SYSTEM,
                        title=said.title,
                        summary=said.summary,
                        body=body,
                        body_text=text,
                        source="release",
                        source_ref=release_id,
                        recovered_publication=recovered_publication,
                    )
                except Exception as exc:
                    raise _ReportWriteError from exc
        except _ReportWriteError as failed:
            # Only the writer's exception survives a successful rollback. A broken savepoint
            # must abort the publisher's transaction before it can commit or notify the bus.
            cause = failed.__cause__
            if (
                attempt == 0
                and isinstance(cause, ApiError)
                and isinstance(cause.detail, dict)
                and cause.detail.get("reason") == "key_like"
            ):
                continue
            break
        if facts.retry_step is not None:
            _clear_retry(tx, release_id)
        return facts, saved, attempt == 1
    # Keep the original display label only until a report exists. This is
    # internal delivery state and does not change the release revision.
    step, retry_at = _next_retry(facts.retry_step)
    tx.execute(
        "UPDATE releases SET report_retry_label = ?, report_retry_step = ?,"
        " report_retry_at = ? WHERE id = ?",
        (facts.label, step, retry_at, release_id),
    )
    # The report rolled back cleanly. Keep its contents out of the warning and
    # keep a failing log handler from aborting publication.
    with suppress(Exception):
        why = (
            "plugin"
            if said is None
            else "database"
            if isinstance(cause, sqlite3.Error)
            else "validation"
            if isinstance(cause, (ApiError, ValueError))
            else "internal"
        )
        logger.warning("reports: no report for release %s (%s)", release_id, why)
    return None
