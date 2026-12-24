"""Release rows to DTOs (CL-21): summary rows batched per page, the full release with members."""

import sqlite3
from collections.abc import Sequence
from typing import Any

from crewhub_loops.api.serializers import Lookup, body_out
from crewhub_loops.contracts.common import TicketRef
from crewhub_loops.contracts.releases import (
    AppNoteState,
    ChecklistState,
    PublishRequestInfo,
    Release,
    ReleaseAppNote,
    ReleaseChecklistItem,
    ReleaseSummary,
    ReleaseTicket,
    ReleaseVersioning,
    ReportGivenUp,
)
from crewhub_loops.domain import outside, reports
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.releases import release_members, suggested_version


def _marks(values: Sequence[object]) -> str:
    return ", ".join("?" for _ in values)


def _app_note(release: sqlite3.Row, mode: str) -> ReleaseAppNote:
    """`n/a` when the project keeps no app note; a URL or a skip reason once recorded; for
    `crewhub` the published release is the entry (`app_note_at` is set at publish)."""
    if mode == "none":
        return ReleaseAppNote(state="n/a")
    if release["app_note_url"] is not None:
        return ReleaseAppNote(state="posted", url=release["app_note_url"])
    if release["app_note_skipped"] is not None:
        return ReleaseAppNote(state="skipped", reason=release["app_note_skipped"])
    if release["app_note_at"] is not None:
        return ReleaseAppNote(state="posted")
    return ReleaseAppNote(state="pending")


def _counts(reader: Reader, ids: list[str]) -> dict[str, int]:
    if not ids:
        return {}
    rows = reader.query(
        "SELECT release_id, count(*) AS n FROM release_tickets"  # noqa: S608
        f" WHERE release_id IN ({_marks(ids)}) GROUP BY release_id",
        tuple(ids),
    )
    return {str(r["release_id"]): int(r["n"]) for r in rows}


def _summary(
    row: sqlite3.Row, lookup: Lookup, counts: dict[str, int], modes: dict[str, str]
) -> dict[str, Any]:
    return {
        "id": row["id"],
        "number": row["number"],
        "version": row["version"],
        "title": row["title"],
        "state": row["state"],
        "deleted_at": row["deleted_at"],
        "project": lookup.project(row["project_id"]),
        "ticket_count": counts.get(str(row["id"]), 0),
        "created_at": row["created_at"],
        "published_at": row["published_at"],
        "github_tag_url": row["github_tag_url"],
        "tag_sha": row["tag_sha"],
        "app_note": _app_note(row, modes[str(row["project_id"])]),
    }


def _modes(reader: Reader, rows: Sequence[sqlite3.Row]) -> dict[str, str]:
    ids = sorted({str(r["project_id"]) for r in rows})
    if not ids:
        return {}
    found = reader.query(
        f"SELECT id, app_note FROM projects WHERE id IN ({_marks(ids)})",  # noqa: S608
        tuple(ids),
    )
    return {str(r["id"]): str(r["app_note"]) for r in found}


def release_summaries(reader: Reader, rows: Sequence[sqlite3.Row]) -> list[ReleaseSummary]:
    lookup = Lookup(reader)
    counts = _counts(reader, [str(r["id"]) for r in rows])
    modes = _modes(reader, rows)
    return [ReleaseSummary(**_summary(r, lookup, counts, modes)) for r in rows]


def _checklist(release: sqlite3.Row, app_note: ReleaseAppNote) -> list[ReleaseChecklistItem]:
    versioned = release["repo_release_scheme"] is not None
    tagged = release["tagged_at"] is not None

    def step(name: str, state: ChecklistState) -> ReleaseChecklistItem:
        return ReleaseChecklistItem(step=name, state=state)  # type: ignore[arg-type]

    note: dict[AppNoteState, ChecklistState] = {
        "n/a": "n/a",
        "pending": "pending",
        "posted": "done",
        "skipped": "done",
    }
    return [
        step("notes", "done" if release["notes_text"] else "pending"),
        step("version", ("done" if release["version"] else "pending") if versioned else "n/a"),
        step("tag", ("done" if tagged else "pending") if versioned else "n/a"),
        step("appNote", note[app_note.state]),
        step("publish", "done" if release["state"] == "published" else "pending"),
    ]


def _publish_request(row: sqlite3.Row, lookup: Lookup) -> PublishRequestInfo | None:
    """The open request (asked, not yet published); `None` otherwise. Always serialized."""
    if row["publish_requested_at"] is None or row["published_at"] is not None:
        return None
    return PublishRequestInfo(
        at=row["publish_requested_at"], by=lookup.require_principal(row["publish_requested_by"])
    )


def _report_given_up(reader: Reader, row: sqlite3.Row) -> ReportGivenUp | None:
    since = reports.given_up_since(reader, row)
    if since is None:
        return None
    return ReportGivenUp(since=since, blocked=reports.obstacle(reader, str(row["project_id"])))


def release_out(reader: Reader, row: sqlite3.Row) -> Release:
    """The full release: snapshot members with their live status, carrier, people, checklist."""
    project = reader.query_one("SELECT * FROM projects WHERE id = ?", (row["project_id"],))
    assert project is not None
    lookup = Lookup(reader)
    summary = _summary(
        row,
        lookup,
        _counts(reader, [str(row["id"])]),
        {str(project["id"]): str(project["app_note"])},
    )
    envelope, markdown = body_out(row["notes_json"])
    carrier = reader.query_one(
        "SELECT id, key, title FROM tickets WHERE id = ?", (row["ticket_id"],)
    )
    assert carrier is not None
    # The release's own snapshot of the repo it was made against, not the project's target of today.
    versioning = (
        None
        if row["repo_release_scheme"] is None
        else ReleaseVersioning(
            scheme=row["repo_release_scheme"],
            repo=row["repo_owner_name"],
            default_branch=row["repo_default_branch"],
            backfilled=bool(row["snapshot_backfilled"]),
        )
    )
    members = release_members(reader, str(row["id"]))
    marked = outside.tickets(reader, (carrier["id"], *(m["ticket_id"] for m in members)))
    return Release(
        **summary,
        body=envelope,  # type: ignore[arg-type]
        body_markdown=markdown,
        tickets=[
            ReleaseTicket(
                id=m["ticket_id"],
                key=m["key"],
                title=m["title"],
                kind=m["kind"],
                closed_at=m["closed_at"],
                position=m["position"],
                status=m["live_status"],
                archived_at=m["live_archived_at"],
                from_outside=str(m["ticket_id"]) in marked,
            )
            for m in members
        ],
        carrier=TicketRef(
            id=carrier["id"],
            key=carrier["key"],
            title=carrier["title"],
            from_outside=str(carrier["id"]) in marked,
        ),
        requested_lead=lookup.require_principal(row["requested_lead_id"]),
        created_by=lookup.require_principal(row["created_by"]),
        published_by=lookup.principal(row["published_by"]),
        revision=row["revision"],
        frozen=row["tagged_at"] is not None,
        versioning=versioning,
        suggested_version=suggested_version(reader, row),
        checklist=_checklist(row, summary["app_note"]),
        publish_request=_publish_request(row, lookup),
        report_given_up=_report_given_up(reader, row),
    )
