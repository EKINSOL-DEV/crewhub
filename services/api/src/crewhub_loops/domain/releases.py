"""Releases (CL-21, PLAN-crewhub-loops-releases §1.3, §1.4, §2): create, read, list, delete, lead.

A release archives its Done tickets when the draft is made, so the Done lane clears on click, and
asks the project lead (one `release` delivery) to write the notes. The delivery pipeline is ticket
bound, so every release has one real **carrier ticket**: created in the release transaction,
in progress, assigned to the lead, labelled `release`. Deleting a draft undoes all of it.

Every write goes through one `write_tx`; the compare-and-swap is `releases.revision`.
"""

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, revision_conflict
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import lifecycle, role_asks, table_sort, ticket_kind
from crewhub_loops.domain.agent_access import is_human_admin
from crewhub_loops.domain.agent_validation import redact_copied, text_key_like
from crewhub_loops.domain.archive import (
    ReleaseRestoreAction,
    _restore_intent,
    archive_ticket_tx,
    eligible_clauses,
    new_batch_id,
    restore_subtasks,
    window_start,
)
from crewhub_loops.domain.common import (
    Reader,
    clip,
    decode_cursor,
    encode_cursor,
    is_tutorial_project,
    load_party,
    require_no_tutorial_tickets,
    require_party,
    strip_control,
)
from crewhub_loops.domain.deliveries import RELEASE_WITHDRAWN, settle_obsolete
from crewhub_loops.domain.features import RELEASES, draft_release, require_feature
from crewhub_loops.domain.projects import get_project, release_target, require_active_project
from crewhub_loops.domain.routing import SMOKE_LABEL, Route, route_release
from crewhub_loops.domain.ticket_write import change_ticket
from crewhub_loops.domain.tickets import (
    _ticket_actor_kind,
    create_ticket_in_tx,
    get_ticket,
    plain_doc,
    top_position,
)
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso, utcnow

RELEASE_LABEL = "release"
_KIND_ORDER = {"feature": 0, "bug": 1, "task": 2, "question": 3}
_BODY_MEMBERS = 50  # the carrier's body lists this many members, then "… and N more"


def get_release(reader: Reader, release_id: str) -> sqlite3.Row:
    """By `rl_…` id; a tombstone resolves (it has `deleted_at`). 404 otherwise."""
    row = reader.query_one("SELECT * FROM releases WHERE id = ?", (release_id,))
    if row is None:
        raise ApiError("not_found", "Release not found")
    return row


def get_active_release(reader: Reader, release_id: str) -> sqlite3.Row:
    """`get_release` for a caller that acts on the release (reads it directly or changes it).

    409 `feature_off` when its project has releases off. Every release mutation looks its release up
    through this, inside its own transaction, so a switch-off between the request and the write
    cannot be missed."""
    row = get_release(reader, release_id)
    require_feature(reader, str(row["project_id"]), RELEASES)
    return row


def release_members(reader: Reader, release_id: str) -> list[sqlite3.Row]:
    """The snapshot rows in order, with the ticket's live status and archive time."""
    return reader.query(
        "SELECT rt.*, t.status AS live_status, t.archived_at AS live_archived_at"
        " FROM release_tickets rt JOIN tickets t ON t.id = rt.ticket_id"
        " WHERE rt.release_id = ? ORDER BY rt.position, rt.ticket_id",
        (release_id,),
    )


def _active_project(reader: Reader, slug: str) -> sqlite3.Row:
    project = get_project(reader, slug)
    require_active_project(reader, str(project["id"]))
    return project


def _release_label(tx: Tx, actor_id: str) -> str:
    """The global label `release` (colour `circle`), created when missing."""
    row = tx.query_one(
        "SELECT id FROM labels WHERE project_id IS NULL AND name = ?", (RELEASE_LABEL,)
    )
    if row is not None:
        return str(row["id"])
    label_id = new_id(PREFIXES["label"])
    tx.execute(
        "INSERT INTO labels (id, project_id, name, color, created_at)"
        " VALUES (?, NULL, ?, 'circle', ?)",
        (label_id, RELEASE_LABEL, now_iso()),
    )
    return label_id


def _release_lead(tx: Tx, project: sqlite3.Row) -> str:
    """The project lead when it is an enabled agent of role `lead`; else 409 `no_release_lead`."""
    lead = load_party(tx, str(project["lead_id"]))
    if lead is None or not lead.receives_deliveries:
        raise ApiError("no_release_lead", "This project has no lead agent")
    return lead.id


def _member_label(number: int, version: str | None) -> str:
    return version if version else f"#{number}"


def _carrier_label(number: int, version: str | None) -> str:
    """CL-624 (the outside review r1 P2): the release's label as the carrier copies it: its version
    (typed: letters, digits, `_` and `-`, up to 40) redacted, else `#<number>`."""
    return redact_copied(_member_label(number, version))


def _carrier_title(number: int, version: str | None, title: str) -> str:
    """CL-624: the release's own title and its version COPIED into the carrier ticket's title,
    redacted first (the one place both the creation and `_sync_carrier` build it)."""
    return clip(
        f"Release {_carrier_label(number, version)}: {redact_copied(strip_control(title))}", 200
    )


# CL-624 (the coordinator, B1): the line that stands for the release's link when the link itself
# would be refused by the text rule (a project slug of one long mixed piece, a long host label)
LINK_LEFT_OUT = "Release {label} (its link is left out: open it from the Releases tab)"


def _carrier_body(
    url: str, members: Sequence[sqlite3.Row], label: str
) -> tuple[dict[str, Any], str]:
    """Release link and one `- KEY Title` per member (the first 50; titles are data, plain text).
    CL-624: each member's title is COPIED, so it is redacted first: a stored title that looks like a
    key can never stop a release from being made or re-listed. The link is built by code from the
    base URL, the project's slug and the release id: it is written as it is, unless the text rule
    would refuse it; then `LINK_LEFT_OUT` with the release's own `label` stands in its place."""
    lines = [LINK_LEFT_OUT.format(label=label) if text_key_like(url) else f"Release: {url}"]
    lines += [
        f"- {m['key']} {clip(redact_copied(strip_control(str(m['title']))), 120)}"
        for m in members[:_BODY_MEMBERS]
    ]
    if len(members) > _BODY_MEMBERS:
        lines.append(f"… and {len(members) - _BODY_MEMBERS} more")
    text = "\n".join(lines)
    return plain_doc(text), text


def create_release(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    snapshot: Sequence[tuple[str, int]],
    title: str | None = None,
    version: str | None = None,
    public_url: str,
) -> sqlite3.Row:
    """Make a draft of the confirmed `(ticket id, version)` snapshot; the release row.

    One transaction, in this order: an open draft is 409 `draft_exists` (a retried create lands
    here); a ticket that can never join (other project, unknown, a carrier, already in a release) is
    400 `not_eligible`; a ticket that changed (not Done, archived, other version) is 409
    `snapshot_stale`; a project lead that is not an enabled lead agent is 409 `no_release_lead`
    (nothing is archived); a taken version is 409 `exists`. Then: number, carrier ticket, snapshot
    rows, members archived (history `archived` + `release`, one `batchId`), `release.created` on the
    carrier and one `release` delivery to the lead.

    The draft keeps a snapshot of the project's release target (owner/name, default branch,
    scheme) as it is now: its version rules and its tag link are judged on that, whatever the
    target becomes later."""
    if not 1 <= len(snapshot) <= 1000 or len({i for i, _ in snapshot}) != len(snapshot):
        raise ApiError("validation_error", "Send 1-1000 distinct tickets", {"field": "tickets"})
    with write_tx(db, bus) as tx:
        require_no_tutorial_tickets(tx, [i for i, _ in snapshot])  # O8a, before any other rule
        project = _active_project(tx, slug)
        project_id = str(project["id"])
        require_feature(tx, project_id, RELEASES)
        role_asks.ask(tx, actor_id, "release.draft", project_id)
        lifecycle.require_started(db, "releases")
        if is_tutorial_project(project):  # O8a: nothing of the tutorial is released
            raise ApiError("tutorial_locked", "A tutorial project has no releases")
        draft = draft_release(tx, project_id)
        if draft is not None:
            raise ApiError(
                "draft_exists",
                "This project already has a draft release",
                {"releaseId": draft["id"]},
            )
        rows = _snapshot_rows(tx, project_id, snapshot)
        lead_id = _release_lead(tx, project)
        if version is not None and tx.query_one(
            "SELECT 1 FROM releases WHERE project_id = ? AND version = ?", (project_id, version)
        ):
            raise ApiError("exists", "A release with this version already exists")
        number = int(project["next_release_number"])
        tx.execute(
            "UPDATE projects SET next_release_number = ? WHERE id = ?", (number + 1, project_id)
        )
        release_id = new_id(PREFIXES["release"])
        target = release_target(tx, project)
        now = now_iso()
        title = strip_control(title).strip() if title else ""
        title = title or f"Release {now[:10]}"
        members = _ordered(list(rows.values()))
        body, body_text = _carrier_body(
            f"{public_url.rstrip('/')}/p/{project['slug']}/releases/{release_id}",
            members,
            _carrier_label(number, version),
        )
        smoke = all_smoke(tx, [str(r["id"]) for r in members])
        carrier = create_ticket_in_tx(
            tx,
            actor_id=actor_id,
            project=slug,
            title=_carrier_title(number, version, title),
            body=body,
            body_text=body_text,
            kind="task",
            status="in_progress",
            assignee_id=lead_id,
            label_ids=[_release_label(tx, actor_id)],
            creation_road="release.draft",
            route=False,  # exactly one `release` delivery below, no `new_ticket`
        )
        tx.execute(
            "INSERT INTO releases (id, project_id, number, version, title, state, ticket_id,"
            " requested_lead_id, created_by, created_at, updated_at, repo_owner_name,"
            " repo_default_branch, repo_release_scheme)"
            " VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                release_id,
                project_id,
                number,
                version,
                title,
                carrier["id"],
                lead_id,
                actor_id,
                now,
                now,
                None if target is None else target.full_name,
                None if target is None else target.default_branch,
                None if target is None else target.release_scheme,
            ),
        )
        label = {"id": release_id, "label": _member_label(number, version)}
        batch_id = new_batch_id()
        # A draft is a human action. Direct internal calls from other principals
        # must leave the member updates uncovered as well as the carrier insert.
        human_draft = tx.write_journal_on and _ticket_actor_kind(tx, actor_id) == "user"
        for position, member in enumerate(members, start=1):
            tx.execute(
                "INSERT INTO release_tickets (release_id, ticket_id, position, key, title, kind,"
                " closed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    release_id,
                    member["id"],
                    position,
                    member["key"],
                    member["title"],
                    ticket_kind.shown(member),  # a grill is shown as one
                    member["closed_at"],
                ),
            )
            archive_ticket_tx(
                tx,
                member,
                actor_id,
                reason="release",
                batch_id=batch_id,
                batch_size=len(members),
                release_action="release.draft" if human_draft else None,
                release_id=release_id,
            )
            tx.add_history(str(member["id"]), actor_id, "release", None, label)
        seq = tx.emit(
            "release.created",
            actor_id=actor_id,
            ticket_id=str(carrier["id"]),
            payload={"releaseId": release_id, "number": number, "count": len(members)},
        )
        routes = route_release(actor=require_party(tx, actor_id), lead=load_party(tx, lead_id))
        if not smoke:
            _deliver(tx, seq, str(carrier["id"]), routes)
        return get_release(tx, release_id)


def _deliver(tx: Tx, seq: int, carrier_id: str, routes: Sequence[Route]) -> None:
    """One delivery per route. Not `create_deliveries`: that helper goes quiet for a ticket carrying
    the `smoke` label, and the carrier's labels are editable by anyone. Whether a release is smoke
    data is decided from its members (`all_smoke`)."""
    for route in routes:
        tx.add_delivery(seq, route.recipient_id, carrier_id, route.reason)


def _ordered(rows: Sequence[sqlite3.Row]) -> list[sqlite3.Row]:
    """Feature, bug, task, question; inside a kind the newest `closed_at` first (none last)."""
    by_time = sorted(rows, key=lambda r: str(r["closed_at"] or ""), reverse=True)
    return sorted(by_time, key=lambda r: _KIND_ORDER.get(str(r["kind"]), 9))


def all_smoke(reader: Reader, ticket_ids: Sequence[str]) -> bool:
    """A release made only of smoke tickets is smoke data: it wakes no lane. One real ticket among
    them (a leftover smoke ticket in Done) makes it a real release. Judged on the members, never
    on the carrier's editable labels."""
    if not ticket_ids:
        return False
    marks = ", ".join("?" for _ in ticket_ids)
    row = reader.query_one(
        "SELECT count(DISTINCT tl.ticket_id) AS n FROM ticket_labels tl"  # noqa: S608
        f" JOIN labels l ON l.id = tl.label_id WHERE l.name = ? AND tl.ticket_id IN ({marks})",
        (SMOKE_LABEL, *ticket_ids),
    )
    return row is not None and int(row["n"]) == len(set(ticket_ids))


def _snapshot_rows(
    tx: Tx, project_id: str, snapshot: Sequence[tuple[str, int]]
) -> dict[str, sqlite3.Row]:
    """The members' ticket rows, once every id passes: 400 `not_eligible` for a ticket that can
    never join, 409 `snapshot_stale` for one that changed since the person looked."""
    rows: dict[str, sqlite3.Row] = {}
    never: list[str] = []
    stale: list[str] = []
    for tid, seen_version in snapshot:
        row = tx.query_one("SELECT * FROM tickets WHERE id = ?", (tid,))
        if (
            row is None
            or row["project_id"] != project_id
            or row["parent_id"] is not None  # CL-111: a subtask is not a release member
            or tx.query_one("SELECT 1 FROM releases WHERE ticket_id = ?", (tid,))
            or tx.query_one("SELECT 1 FROM release_tickets WHERE ticket_id = ?", (tid,))
        ):
            never.append(tid)
        elif (
            row["status"] != "done"
            or row["archived_at"] is not None
            or row["resolution"] is not None
            or row["version"] != seen_version
        ):
            stale.append(tid)
        else:
            rows[tid] = row
    if never:
        raise ApiError("not_eligible", "Some tickets cannot go in a release", {"ticketIds": never})
    if stale:
        raise ApiError(
            "snapshot_stale",
            "The done tickets changed since you looked",
            {"changed": stale, **_eligible_counts(tx, project_id)},
        )
    return rows


def _eligible_counts(tx: Tx, project_id: str) -> dict[str, int]:
    where = " AND ".join(eligible_clauses(tx, for_release=True))
    rows = tx.query(
        f"SELECT t.closed_at FROM tickets t WHERE t.project_id = ? AND {where}"  # noqa: S608
        " AND t.id NOT IN (SELECT ticket_id FROM release_tickets)",
        (project_id,),
    )
    return {"count": len(rows), "olderCount": _older(rows)}


def _older(rows: Sequence[sqlite3.Row]) -> int:
    start = window_start()
    return sum(1 for r in rows if r["closed_at"] is None or r["closed_at"] < start)


def _published_cursor(cursor: str | None) -> list[str] | None:
    """`[published_at, id]` of the last row, or exactly `["", ""]` (the page ended on the draft).
    Anything else, e.g. non-strings, is 400 `validation_error`."""
    after = decode_cursor(cursor, 2)
    if after is None:
        return None
    first, second = after
    if not (isinstance(first, str) and isinstance(second, str)) or (first == "") != (second == ""):
        raise ApiError("validation_error", "Invalid cursor")
    return [first, second]


_RELEASES_SORT = {
    "release": "number",
    "title": "lower(title)",
    "tickets": "(SELECT count(*) FROM release_tickets rt WHERE rt.release_id = releases.id)",
    "published": "COALESCE(published_at, '9999')",
    "tag": "COALESCE(tagged_at, '9999')",
}


def _list_releases_sorted(
    reader: Reader,
    project_id: str,
    state: str | None,
    limit: int,
    cursor: str | None,
    sort: table_sort.Sort,
) -> tuple[list[sqlite3.Row], str | None]:
    expr = table_sort.expression(sort, _RELEASES_SORT)
    clauses = ["project_id = ?", "deleted_at IS NULL"]
    params: list[object] = [project_id]
    if state is not None:
        clauses.append("state = ?")
        params.append(state)
    keyset = table_sort.keyset_clause(sort, expr, "id", cursor, params)
    if keyset is not None:
        clauses.append(keyset)
    rows = reader.query(
        f"SELECT *, {expr} AS sort_value FROM releases WHERE {' AND '.join(clauses)}"  # noqa: S608
        f"{table_sort.order_by(sort, expr, 'id')} LIMIT ?",
        (*params, limit + 1),
    )
    page = rows[:limit]
    if len(rows) <= limit:
        return page, None
    return page, table_sort.next_cursor(sort, page[-1]["sort_value"], page[-1]["id"])


def list_releases(
    reader: Reader,
    slug: str,
    *,
    state: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
    sort: table_sort.Sort | None = None,
) -> tuple[list[sqlite3.Row], str | None]:
    """The project's releases: the draft first, then `published_at DESC`; tombstones hidden.

    `sort` (CL-277): one query over every state asked for, the draft an ordinary row, a column
    from the fixed `_RELEASES_SORT`, ties by id. Without it the page is exactly the one above."""
    project = get_project(reader, slug)
    require_feature(reader, str(project["id"]), RELEASES)
    if sort is not None:
        return _list_releases_sorted(reader, str(project["id"]), state, limit, cursor, sort)
    rows: list[sqlite3.Row] = []
    if cursor is None and state in (None, "draft"):
        rows += reader.query(
            "SELECT * FROM releases WHERE project_id = ? AND state = 'draft'"
            " AND deleted_at IS NULL",
            (project["id"],),
        )
    if state in (None, "published"):
        clauses = ["project_id = ?", "state = 'published'", "deleted_at IS NULL"]
        params: list[object] = [project["id"]]
        after = _published_cursor(cursor)
        if after is not None and after[0] != "":  # ["", ""]: the page ended on the draft
            clauses.append("(published_at < ? OR (published_at = ? AND id < ?))")
            params += [after[0], after[0], after[1]]
        room = limit + 1 - len(rows)
        rows += reader.query(
            f"SELECT * FROM releases WHERE {' AND '.join(clauses)}"  # noqa: S608
            " ORDER BY published_at DESC, id DESC LIMIT ?",
            (*params, room),
        )
    page = rows[:limit]
    if len(rows) > limit:
        last = page[-1]
        return page, encode_cursor(
            [last["published_at"] or "", last["id"] if last["published_at"] else ""]
        )
    return page, None


def _unarchive_member(
    tx: Tx,
    ticket_id: str,
    actor_id: str,
    release: sqlite3.Row,
    label: dict[str, str],
    *,
    action: ReleaseRestoreAction,
) -> None:
    ticket = get_ticket(tx, ticket_id)
    now = now_iso()
    position = top_position(tx, str(ticket["project_id"]), str(ticket["status"]))
    intent = _restore_intent(
        tx, ticket_id, position, now, release_id=release["id"], release_action=action
    )
    change_ticket(
        tx, ticket_id, {"archived_at": None, "position": position}, now=now, intent=intent
    )
    tx.add_history(ticket_id, actor_id, "archived", True, False)
    tx.add_history(ticket_id, actor_id, "release", label, None)
    tx.emit(
        "ticket.unarchived",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={"batchId": None, "releaseId": release["id"]},
    )
    restore_subtasks(
        tx, ticket, actor_id, now, release_id=str(release["id"]), release_action=action
    )  # CL-111


def delete_release(
    db: Database,
    bus: Bus | None,
    release_id: str,
    *,
    actor_id: str,
    is_admin: bool,
    revision: int,
) -> None:
    """A person deletes a draft; an admin tombstones a published release.

    Draft: the members go back to the top of Done, their membership rows go, the carrier ticket is
    archived (not Done) and the row is deleted; the number is never reused. A tagged draft (CL-835):
    an admin only (any other person is 403); an open publish request is first withdrawn in the same
    transaction, and `release.deleted` also carries the version, the tag URL and whether a request
    was withdrawn. Published: `deleted_at`/`deleted_by`, tickets and memberships stay, GitHub and
    app entries are never touched. An agent is 403; a person deleting a published release too."""
    # release_actions imports this module, so its withdrawal is imported here, when it is needed.
    from crewhub_loops.domain.release_actions import (  # noqa: PLC0415 - import cycle
        withdraw_publish_request_tx,
    )

    with write_tx(db, bus) as tx:
        actor = load_party(tx, actor_id)
        if actor is None or actor.kind != "user":
            raise ApiError("forbidden", "Only a person can delete a release")
        release = get_active_release(tx, release_id)
        require_active_project(tx, str(release["project_id"]))
        if release["deleted_at"] is not None:
            return  # a retried delete of a tombstone changes nothing
        published = release["state"] == "published"
        # the route's role is read before this transaction: read again in it, as for a tagged draft
        if published and not (is_admin and is_human_admin(tx, actor_id)):
            raise ApiError("forbidden", "Only an admin can delete a published release")
        if int(release["revision"]) != revision:
            raise revision_conflict("release", int(release["revision"]))
        role_asks.ask(tx, actor_id, "release.delete", str(release["project_id"]))
        carrier_id = str(release["ticket_id"])
        if published:
            now = now_iso()
            tx.execute(
                "UPDATE releases SET deleted_at = ?, deleted_by = ?, revision = revision + 1,"
                " updated_at = ? WHERE id = ?",
                (now, actor_id, now, release_id),
            )
            tx.emit(
                "release.deleted",
                actor_id=actor_id,
                ticket_id=carrier_id,
                payload={"releaseId": release_id, "tombstone": True},
            )
            return
        tagged = release["tagged_at"] is not None
        # the route's role is read before this transaction: read it again in it (an admin demoted
        # or disabled since then is refused)
        if tagged and not (is_admin and is_human_admin(tx, actor_id)):
            raise ApiError("forbidden", "Only an admin can delete a tagged release")
        withdrawn = tagged and withdraw_publish_request_tx(tx, release, actor_id)
        label = {
            "id": release_id,
            "label": _member_label(int(release["number"]), release["version"]),
        }
        # Oldest first, each to the top: the newest ends on top, as it was before the release.
        members = tx.query(
            "SELECT rt.ticket_id FROM release_tickets rt JOIN tickets t ON t.id = rt.ticket_id"
            " WHERE rt.release_id = ? ORDER BY t.closed_at ASC, t.id ASC",
            (release_id,),
        )
        for member in members:
            _unarchive_member(
                tx, str(member["ticket_id"]), actor_id, release, label, action="release.delete"
            )
        withdraw_release_deliveries(tx, carrier_id, actor_id)
        tx.execute("DELETE FROM release_tickets WHERE release_id = ?", (release_id,))
        tx.execute("DELETE FROM releases WHERE id = ?", (release_id,))
        carrier = get_ticket(tx, carrier_id)
        if carrier["archived_at"] is None:
            archive_ticket_tx(
                tx,
                carrier,
                actor_id,
                reason="release_deleted",
                release_id=release_id,
                release_action="release.delete",
            )
        payload: dict[str, Any] = {"releaseId": release_id, "tombstone": False}
        if tagged:  # the audit of a tagged draft; who and when are the event's actor and time
            payload |= {
                "tagged": True,
                "version": release["version"],
                "tagUrl": release["github_tag_url"],
                "publishRequestWithdrawn": withdrawn,
            }
        tx.emit("release.deleted", actor_id=actor_id, ticket_id=carrier_id, payload=payload)


def suggested_version(
    reader: Reader, release: sqlite3.Row, *, now: datetime | None = None
) -> str | None:
    """`date`: `YYYY.MM.DD`, then `.2`, `.3` when that day is taken. `semver`: after a first
    published version, the minor if any member is a feature, else the patch. Otherwise `None`:
    nothing is invented. Only a draft gets a suggestion. The scheme is the draft's snapshot."""
    project = reader.query_one("SELECT id FROM projects WHERE id = ?", (release["project_id"],))
    scheme = release["repo_release_scheme"]
    if project is None or release["state"] != "draft" or scheme is None:
        return None
    if scheme == "date":
        day = (now or utcnow()).strftime("%Y.%m.%d")
        taken = {
            str(r["version"])
            for r in reader.query(
                "SELECT version FROM releases WHERE project_id = ? AND version LIKE ?",
                (project["id"], day + "%"),
            )
        }
        if day not in taken:
            return day
        n = 2
        while f"{day}.{n}" in taken:
            n += 1
        return f"{day}.{n}"
    latest = _latest_semver(reader, str(project["id"]))
    if latest is None:
        return None
    feature = reader.query_one(
        "SELECT 1 FROM release_tickets WHERE release_id = ? AND kind = 'feature'", (release["id"],)
    )
    major, minor, patch = latest
    return f"{major}.{minor + 1}.0" if feature else f"{major}.{minor}.{patch + 1}"


def _latest_semver(reader: Reader, project_id: str) -> tuple[int, int, int] | None:
    best: tuple[int, int, int] | None = None
    for r in reader.query(
        "SELECT version FROM releases WHERE project_id = ? AND state = 'published'"
        " AND version IS NOT NULL",
        (project_id,),
    ):
        parts = str(r["version"]).split(".")
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            found = (int(parts[0]), int(parts[1]), int(parts[2]))
            best = found if best is None or found > best else best
    return best


def withdraw_release_deliveries(tx: Tx, ticket_id: str, actor_id: str) -> int:
    """A draft is deleted: settle the carrier's `release` deliveries that nobody started
    (`pending`, or `claimed` with no `started`). A started, uncertain or forwarded one keeps its
    receipt handling."""
    rows = tx.query(
        "SELECT * FROM deliveries WHERE ticket_id = ? AND reason = 'release'"
        " AND (state = 'pending' OR (state = 'claimed' AND attempt_started_at IS NULL))",
        (ticket_id,),
    )
    for row in rows:
        settle_obsolete(tx, row, actor_id, RELEASE_WITHDRAWN)
    return len(rows)
