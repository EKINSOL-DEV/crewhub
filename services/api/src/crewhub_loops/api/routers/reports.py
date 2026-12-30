"""Reports of a project and their comments (CL-498, `docs/notes/cl498-reports.md`).

    GET    /api/reports                                      newest first, across projects
    GET    /api/projects/{slug}/reports                      the same, one project
    POST   /api/projects/{slug}/reports                      title + summary (+ body, images)
    GET    /api/projects/{slug}/reports/{number}
    PATCH  /api/projects/{slug}/reports/{number}             the author or an admin
    DELETE /api/projects/{slug}/reports/{number}             the author or an admin (soft)
    GET|POST /api/projects/{slug}/reports/{number}/comments
    PATCH|DELETE /api/projects/{slug}/reports/{number}/comments/{comment_id}

Any signed-in person writes; an agent writes with its own key in a project the write boundary lets
it into (`COVERED` in `auth/write_boundary.py`); no new right. The routes are not in the tables of
the builder and reader keys, so those keys are refused (403) before the route runs.
"""

import json
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from crewhub_loops.api.bodies import require_sanitized, sanitize_input
from crewhub_loops.api.routers.attachments import UploadsDep
from crewhub_loops.api.serializers import Lookup, attachments_out
from crewhub_loops.api.state import StateDep
from crewhub_loops.auth import still
from crewhub_loops.auth.deps import Principal, PrincipalDep, require_human, require_user
from crewhub_loops.auth.write_boundary import write_boundary
from crewhub_loops.contracts.comments import EraseRequest
from crewhub_loops.contracts.reports import (
    ArchiveBatchRequest,
    ArchiveBatchResponse,
    ArchivedReportRef,
    ArchivePreviewResponse,
    CreateReportCommentRequest,
    CreateReportRequest,
    PatchReportCommentRequest,
    PatchReportRequest,
    ReportCommentOut,
    ReportCommentResponse,
    ReportCommentsResponse,
    ReportOut,
    ReportResponse,
    ReportRevisionOut,
    ReportRevisionsResponse,
    ReportsResponse,
)
from crewhub_loops.domain import (
    audit,
    comment_erase,
    report_archive,
    report_export,
    role_asks,
    scheduled_tasks,
)
from crewhub_loops.domain import reports as report_service
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.features import REPORT_RETENTION_DEFAULT
from crewhub_loops.domain.projects import get_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.richtext.markdown_out import doc_to_markdown
from crewhub_loops.richtext.profiles import REPORT, REPORT_COMMENT
from crewhub_loops.uploads import RemovedFiles, bind_report, removal, report_attachment_hook

MOUNT_ORDER = 420  # CL-592.1: where create_app mounts this router (today's order)
AUDIT = {  # CL-592.1: audit actions of this router's writes, with their evidence keys
    # CL-498 S9: archive and restore (one report, or a batch), and the daily retention sweep
    # (counts, never text)
    "report.archive": {"batch", "number", "project"},
    "report.archive_batch": {"batch", "count", "olderThanDays", "project", "source"},
    # CL-498: a report is made, edited (the fields that changed, never the text) or deleted
    "report.create": {"number", "project", "source"},
    "report.delete": {"number", "project"},
    "report.edit": {"changed", "number", "project", "version"},
    "report.export": {"bytes", "count", "project"},
    "report.restore": {"number", "project"},
    "report.restore_batch": {"batch", "count", "project"},
    "report.retention": {"batch", "count", "days", "project"},
}
router = APIRouter(prefix="/api", dependencies=[Depends(require_user), Depends(write_boundary)])


def _marks(values: list[str]) -> str:
    return ", ".join("?" for _ in values)


def reports_out(
    reader: Reader, rows: list[sqlite3.Row], principal: Principal | None = None
) -> list[ReportOut]:
    lookup = Lookup(reader)
    ids = [str(r["id"]) for r in rows]
    counts = report_service.comment_counts(reader, ids)
    files: dict[str, list[sqlite3.Row]] = {}
    if ids:
        for att in reader.query(
            f"SELECT * FROM attachments WHERE report_id IN ({_marks(ids)})"  # noqa: S608
            " AND report_comment_id IS NULL AND deleted_at IS NULL ORDER BY rowid",
            tuple(ids),
        ):
            files.setdefault(str(att["report_id"]), []).append(att)
    facts = removal.facts(reader, [a for r in files.values() for a in r], _who(principal))
    out: list[ReportOut] = []
    for row in rows:
        body: dict[str, Any] | None = json.loads(row["body_json"]) if row["body_json"] else None
        out.append(
            ReportOut(
                id=row["id"],
                project=lookup.project(row["project_id"]),
                number=row["number"],
                title=row["title"],
                summary=row["summary"],
                body=body,  # type: ignore[arg-type]
                body_markdown=None if body is None else doc_to_markdown(body.get("doc")),
                author=lookup.require_principal(row["author_id"]),
                source=row["source"],
                source_ref=row["source_ref"],
                version=row["version"],
                comment_count=counts.get(str(row["id"]), 0),
                attachments=attachments_out(files.get(str(row["id"]), []), facts=facts),
                created_at=row["created_at"],
                edited_at=row["edited_at"],
                archived_at=row["archived_at"],
            )
        )
    return out


def _who(principal: Principal | None) -> removal.Who | None:
    return None if principal is None else removal.who_of(principal)


def _in_archived_projects(reader: Reader, report_ids: set[str]) -> set[str]:
    ids = sorted(report_ids)
    rows = reader.query(
        "SELECT r.id FROM reports r JOIN projects p ON p.id = r.project_id"  # noqa: S608
        f" WHERE p.archived_at IS NOT NULL AND r.id IN ({_marks(ids)})",
        tuple(ids),
    )
    return {str(r["id"]) for r in rows}


def comments_out(
    reader: Reader, rows: list[sqlite3.Row], principal: Principal | None = None
) -> list[ReportCommentOut]:
    lookup = Lookup(reader)
    who = _who(principal)
    archived = _in_archived_projects(reader, {str(r["report_id"]) for r in rows})
    ids = [str(r["id"]) for r in rows]
    files: dict[str, list[sqlite3.Row]] = {}
    if ids:
        for att in reader.query(
            f"SELECT * FROM attachments WHERE report_comment_id IN ({_marks(ids)})"  # noqa: S608
            " AND deleted_at IS NULL ORDER BY rowid",
            tuple(ids),
        ):
            files.setdefault(str(att["report_comment_id"]), []).append(att)
    facts = removal.facts(reader, [a for r in files.values() for a in r], who)
    out: list[ReportCommentOut] = []
    for row in rows:
        gone = row["deleted_at"] is not None
        body: dict[str, Any] | None = None if gone else json.loads(row["body_json"])
        archived_here = str(row["report_id"]) in archived
        out.append(
            ReportCommentOut(
                id=row["id"],
                report_id=row["report_id"],
                parent_id=row["parent_id"],
                root_id=row["root_id"],
                author=lookup.require_principal(row["author_id"]),
                body=body,  # type: ignore[arg-type]
                body_markdown=None if body is None else doc_to_markdown(body.get("doc")),
                attachments=[]
                if gone
                else attachments_out(files.get(str(row["id"]), []), facts=facts),
                created_at=row["created_at"],
                edited_at=row["edited_at"],
                deleted_at=row["deleted_at"],
                can_delete=who is not None
                and not gone
                and not archived_here
                and report_service.may_delete_comment(row, who.id, who.is_admin),
                erased=lookup.erased(row["body_json"]),
                can_erase=principal is not None
                and comment_erase.may(principal)
                and not archived_here
                and comment_erase.offered_of_report(row),
            )
        )
    return out


def _source_of(principal: Principal) -> str:
    return "agent" if principal.kind == "agent" else "manual"


@router.get("/reports")
def list_all(
    state: StateDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
    project: str | None = None,
    source: str | None = None,
    author: str | None = None,
    archived: bool = False,
    only_archived: Annotated[bool, Query(alias="onlyArchived")] = False,
) -> ReportsResponse:
    rows, next_cursor = report_service.list_reports(
        state.db,
        slug=project,
        source=source,
        author_id=author,
        limit=limit,
        cursor=cursor,
        include_archived=archived,
        only_archived=only_archived,
    )
    return ReportsResponse(
        reports=reports_out(state.db, rows, principal),
        next_cursor=next_cursor,
        archived_count=report_service.count_archived(state.db, project),
    )


@router.get("/projects/{slug}/reports")
def list_project(
    slug: str,
    state: StateDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
    source: str | None = None,
    author: str | None = None,
    archived: bool = False,
    only_archived: Annotated[bool, Query(alias="onlyArchived")] = False,
) -> ReportsResponse:
    rows, next_cursor = report_service.list_reports(
        state.db,
        slug=slug,
        source=source,
        author_id=author,
        limit=limit,
        cursor=cursor,
        include_archived=archived,
        only_archived=only_archived,
    )
    return ReportsResponse(
        reports=reports_out(state.db, rows, principal),
        next_cursor=next_cursor,
        archived_count=report_service.count_archived(state.db, slug),
    )


@router.post("/projects/{slug}/reports", status_code=201)
def create_report(
    slug: str, body: CreateReportRequest, principal: PrincipalDep, state: StateDep
) -> ReportResponse:
    # the report does not exist yet: the hook accepts the caller's own unbound drafts only
    sanitized = sanitize_input(
        body,
        hook=report_attachment_hook(state.db, principal.id, report_id=None),
        profile=REPORT,
    )
    ids = [*(() if sanitized is None else sanitized.attachment_ids), *body.attachment_ids]

    def bind_files(tx: Tx, report: sqlite3.Row) -> None:
        bind_report(tx, str(report["id"]), None, ids, principal.id, cap=REPORT.max_attachments)
        if body.run is not None:  # CL-497 S5: counted in this transaction, or nothing is made
            scheduled_tasks.account_output(
                tx, principal, body.run, "report", str(report["project_id"]), str(report["id"])
            )

    row = report_service.create_report(
        state.db,
        state.bus,
        slug,
        actor_id=principal.id,
        title=body.title,
        summary=body.summary,
        body=None if sanitized is None else sanitized.envelope,
        body_text="" if sanitized is None else sanitized.body_text,
        source="scheduled" if body.run is not None else _source_of(principal),
        source_ref=body.run,
        extra=bind_files,
    )
    return ReportResponse(report=reports_out(state.db, [row], principal)[0])


def _may_export(state: StateDep, slug: str, principal: Principal) -> None:
    """Before the turn is taken, so whoever may not export keeps nobody waiting. The look counts
    nothing; only without a yes the real question is asked here, which refuses and says why."""
    with state.db.reading() as reader:
        project_id = str(get_project(reader, slug)["id"])
        if role_asks.would_allow(reader, principal.id, "project.reports_export", project_id):
            return
    with write_tx(state.db) as tx:
        role_asks.ask(tx, principal.id, "project.reports_export", project_id)


@router.post("/projects/{slug}/reports/export")
def export_reports(
    slug: str, principal: PrincipalDep, state: StateDep, service: UploadsDep
) -> FileResponse:
    """The project's reports as one zip (`manifest.json`, one JSON file per report, comment and
    earlier version, and the images): the same visibility as the list; deleted reports and comments
    are not in it. Written entry by entry to a temporary file; a lease row in the database (taken by
    compare-and-swap, held ONLY while the zip is built) allows ONE export at a time per install
    (429). The file is sent as a file response whose background task deletes it; the export's own
    sweep removes the files of dead exports (never the building one's). A POST because it writes
    its audit row (a GET never writes); audited with the counts only."""
    report_export.require_member(state.db, slug, principal)
    _may_export(state, slug, principal)
    with still.tidying():
        holder = report_export.acquire(state.db)
    try:
        report_export.sweep_stale(
            state.db, service.root
        )  # a dead export's file goes; the live one's stays
        path, count, size = report_export.build_to_file(
            state.db, slug, service.root, principal, holder
        )
        try:
            # the first save of this request: the right is looked at again when the file is ready,
            # and a refusal removes the file
            with write_tx(state.db, state.bus) as tx:
                project_id = str(get_project(tx, slug)["id"])
                role_asks.ask(tx, principal.id, "project.reports_export", project_id)
                audit.record(
                    tx,
                    actor_id=principal.id,
                    action="report.export",
                    target_id=slug,
                    outcome="exported",
                    evidence={"count": count, "bytes": size, "project": slug},
                )
        except BaseException:
            report_export.discard(path)  # every error path after the build removes the file
            raise
    finally:
        with still.tidying():
            report_export.release(state.db, holder)
    return FileResponse(
        path,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="reports-{slug}.zip"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
        background=BackgroundTask(report_export.discard, path),
    )


@router.get("/projects/{slug}/reports/archive/preview")
def archive_preview(
    slug: str,
    state: StateDep,
    older_than_days: Annotated[int, Query(alias="olderThanDays")] = REPORT_RETENTION_DEFAULT,
    source: str | None = None,
) -> ArchivePreviewResponse:
    """What a bulk archive would take (a read: nothing is written)."""
    count, rows = report_archive.preview(
        state.db, slug, older_than_days=older_than_days, source=source
    )
    return ArchivePreviewResponse(
        older_than_days=older_than_days,
        count=count,
        digest=report_archive.digest_of(rows),
        reports=[
            ArchivedReportRef(
                number=r["number"],
                version=r["version"],
                title=r["title"],
                source=r["source"],
                created_at=r["created_at"],
            )
            for r in rows
        ],
    )


@router.post("/projects/{slug}/reports/archive")
def archive_batch(
    slug: str, body: ArchiveBatchRequest, principal: PrincipalDep, state: StateDep
) -> ArchiveBatchResponse:
    """An admin confirms a preview: exactly its reports (with their versions) are archived as ONE
    batch (undone as one); an edited or a new one is named in the answer and left alone."""
    batch, count, changed, added = report_archive.archive_older(
        state.db,
        state.bus,
        slug,
        older_than_days=body.older_than_days,
        source=body.source,
        reviewed={r.number: r.version for r in body.reports},
        actor_id=principal.id,
        is_admin=principal.is_admin,
    )
    return ArchiveBatchResponse(batch=batch, count=count, changed=changed, added=added)


@router.post("/projects/{slug}/reports/archive/{batch}/undo")
def undo_archive_batch(
    slug: str, batch: str, principal: PrincipalDep, state: StateDep
) -> ArchiveBatchResponse:
    count = report_archive.restore_batch(
        state.db, state.bus, slug, batch, actor_id=principal.id, is_admin=principal.is_admin
    )
    return ArchiveBatchResponse(batch=batch, count=count)


@router.get("/projects/{slug}/reports/{number}")
def get_report(slug: str, number: int, state: StateDep, principal: PrincipalDep) -> ReportResponse:
    row = report_service.get_report(state.db, slug, number)
    return ReportResponse(report=reports_out(state.db, [row], principal)[0])


@router.patch("/projects/{slug}/reports/{number}")
def patch_report(
    slug: str, number: int, body: PatchReportRequest, principal: PrincipalDep, state: StateDep
) -> ReportResponse:
    current = report_service.get_report(state.db, slug, number)
    removed = RemovedFiles()
    sanitized = sanitize_input(
        body,
        hook=report_attachment_hook(
            state.db, principal.id, report_id=str(current["id"]), removed=removed
        ),
        profile=REPORT,
    )
    shown = [] if sanitized is None else removed.without(sanitized.attachment_ids)
    ids = [*shown, *body.attachment_ids]

    def bind_files(tx: Tx, report: sqlite3.Row) -> None:
        bind_report(tx, str(report["id"]), None, ids, principal.id, cap=REPORT.max_attachments)

    row = report_service.update_report(
        state.db,
        state.bus,
        slug,
        number,
        actor_id=principal.id,
        is_admin=principal.is_admin,
        title=body.title,
        summary=body.summary,
        body=None if sanitized is None else sanitized.envelope,
        body_text="" if sanitized is None else sanitized.body_text,
        body_given=sanitized is not None,
        before=removed.check,
        extra=bind_files,
    )
    return ReportResponse(report=reports_out(state.db, [row], principal)[0])


@router.delete("/projects/{slug}/reports/{number}", status_code=204)
def delete_report(slug: str, number: int, principal: PrincipalDep, state: StateDep) -> Response:
    report_service.delete_report(
        state.db, state.bus, slug, number, actor_id=principal.id, is_admin=principal.is_admin
    )
    return Response(status_code=204)


@router.get("/projects/{slug}/reports/{number}/comments")
def list_comments(
    slug: str,
    number: int,
    state: StateDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
) -> ReportCommentsResponse:
    report = report_service.get_report(state.db, slug, number)
    rows, next_cursor = report_service.list_comments(
        state.db, str(report["id"]), limit=limit, cursor=cursor
    )
    return ReportCommentsResponse(
        comments=comments_out(state.db, rows, principal), next_cursor=next_cursor
    )


@router.post("/projects/{slug}/reports/{number}/comments", status_code=201)
def create_comment(
    slug: str,
    number: int,
    body: CreateReportCommentRequest,
    principal: PrincipalDep,
    state: StateDep,
) -> ReportCommentResponse:
    report = report_service.get_report(state.db, slug, number)
    sanitized = require_sanitized(
        body,
        hook=report_attachment_hook(
            state.db, principal.id, report_id=str(report["id"]), comment_id=None
        ),
        profile=REPORT_COMMENT,
    )
    assert sanitized.envelope is not None
    ids = [*sanitized.attachment_ids, *body.attachment_ids]

    def bind_files(tx: Tx, comment: sqlite3.Row) -> None:
        bind_report(
            tx,
            str(comment["report_id"]),
            str(comment["id"]),
            ids,
            principal.id,
            cap=REPORT_COMMENT.max_attachments,
        )

    row = report_service.create_comment(
        state.db,
        state.bus,
        slug,
        number,
        actor_id=principal.id,
        body=sanitized.envelope,
        body_text=sanitized.body_text,
        parent_id=body.parent_id,
        extra=bind_files,
    )
    return ReportCommentResponse(comment=comments_out(state.db, [row], principal)[0])


@router.patch("/projects/{slug}/reports/{number}/comments/{comment_id}")
def patch_comment(
    slug: str,
    number: int,
    comment_id: str,
    body: PatchReportCommentRequest,
    principal: PrincipalDep,
    state: StateDep,
) -> ReportCommentResponse:
    report = report_service.get_report(state.db, slug, number)
    removed = RemovedFiles()
    sanitized = require_sanitized(
        body,
        hook=report_attachment_hook(
            state.db,
            principal.id,
            report_id=str(report["id"]),
            comment_id=comment_id,
            removed=removed,
        ),
        profile=REPORT_COMMENT,
    )
    assert sanitized.envelope is not None
    ids = [*removed.without(sanitized.attachment_ids), *body.attachment_ids]

    def bind_files(tx: Tx, comment: sqlite3.Row) -> None:
        bind_report(
            tx,
            str(comment["report_id"]),
            comment_id,
            ids,
            principal.id,
            cap=REPORT_COMMENT.max_attachments,
        )

    row = report_service.update_comment(
        state.db,
        state.bus,
        slug,
        number,
        comment_id,
        actor_id=principal.id,
        body=sanitized.envelope,
        body_text=sanitized.body_text,
        before=removed.check,
        extra=bind_files,
    )
    return ReportCommentResponse(comment=comments_out(state.db, [row], principal)[0])


@router.delete("/projects/{slug}/reports/{number}/comments/{comment_id}", status_code=204)
def delete_comment(
    slug: str, number: int, comment_id: str, principal: PrincipalDep, state: StateDep
) -> Response:
    keys: list[str] = []

    def take_files(tx: Tx, comment: sqlite3.Row) -> None:  # they always go along (CL-966)
        keys.extend(removal.remove_with_report_comment(tx, str(comment["id"])))

    report_service.delete_comment(
        state.db,
        state.bus,
        slug,
        number,
        comment_id,
        actor_id=principal.id,
        is_admin=principal.is_admin,
        files=take_files,
    )
    removal.drop(state.settings.uploads_dir, keys)
    return Response(status_code=204)


@router.post("/projects/{slug}/reports/{number}/comments/{comment_id}/erase", status_code=204)
def erase_comment(
    slug: str,
    number: int,
    comment_id: str,
    body: EraseRequest,
    principal: Annotated[Principal, Depends(require_human)],
    state: StateDep,
) -> None:
    """The text of a deleted comment, for good (CL-967)."""
    comment_erase.erase_report_comment(
        state.db,
        state.bus,
        slug,
        number,
        comment_id,
        principal=principal,
        edited_at=body.edited_at,
    )


@router.post("/projects/{slug}/reports/{number}/archive")
def archive_one(slug: str, number: int, principal: PrincipalDep, state: StateDep) -> ReportResponse:
    row = report_archive.archive_report(
        state.db, state.bus, slug, number, actor_id=principal.id, is_admin=principal.is_admin
    )
    return ReportResponse(report=reports_out(state.db, [row], principal)[0])


@router.post("/projects/{slug}/reports/{number}/restore")
def restore_one(slug: str, number: int, principal: PrincipalDep, state: StateDep) -> ReportResponse:
    row = report_archive.restore_report(
        state.db, state.bus, slug, number, actor_id=principal.id, is_admin=principal.is_admin
    )
    return ReportResponse(report=reports_out(state.db, [row], principal)[0])


@router.get("/projects/{slug}/reports/{number}/revisions")
def revisions(slug: str, number: int, state: StateDep) -> ReportRevisionsResponse:
    """The previous states of a report, newest first (the edit history)."""
    report = report_service.get_report(state.db, slug, number)
    lookup = Lookup(state.db)
    out: list[ReportRevisionOut] = []
    for row in report_service.list_revisions(state.db, str(report["id"])):
        body: dict[str, Any] | None = json.loads(row["body_json"]) if row["body_json"] else None
        out.append(
            ReportRevisionOut(
                id=row["id"],
                version=row["version"],
                actor=lookup.require_principal(row["actor_id"]),
                ts=row["ts"],
                title=row["title"],
                summary=row["summary"],
                body=body,  # type: ignore[arg-type]
                body_markdown=None if body is None else doc_to_markdown(body.get("doc")),
            )
        )
    return ReportRevisionsResponse(revisions=out)
