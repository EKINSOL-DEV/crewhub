"""Release edits and the publish flow (CL-21 R6a, PLAN-crewhub-loops-releases §2, §4.4, §4.5, A1.1).

- `patch_release`: title, version, notes, members and the requested lead, one revision bump.
- `request_publish` / `withdraw_publish_request`: a person asks the lead to publish (one `release`
  delivery, event code `publish_requested`) or takes the request back.
- `publish_release`: the lead (only while a request is open) or an admin with `force`; the carrier
  ticket goes to Review, waiting on the requester. Never Done.
- `record_tag` / `record_app_note`: what the lead did on GitHub and in the app.

Every write is one `write_tx` and a compare-and-swap on `releases.revision`. Ids and revisions
only go into events; notes never do.
"""

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, revision_conflict
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    audit,
    body_revisions,
    lifecycle,
    plugin_permissions,
    report_input,
    role_asks,
    ticket_kind,
)
from crewhub_loops.domain.agent_access import require_human_admin
from crewhub_loops.domain.archive import archive_ticket_tx, new_batch_id
from crewhub_loops.domain.common import (
    Reader,
    load_party,
    require_not_renamed,
    require_party,
    strip_control,
)
from crewhub_loops.domain.deliveries import settle_obsolete
from crewhub_loops.domain.features import REGISTRY, RELEASES
from crewhub_loops.domain.labels import (
    AWAITING_DEPLOY_NAME,
    ReadyRemoval,
    clear_awaiting_deploy,
)
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.relations import releasing
from crewhub_loops.domain.releases import (
    _carrier_body,
    _carrier_label,
    _carrier_title,
    _deliver,
    _member_label,
    _ordered,
    _unarchive_member,
    get_active_release,
    get_release,
    release_members,
)
from crewhub_loops.domain.routing import Party, route_release
from crewhub_loops.domain.ticket_write import (
    Assignment,
    TicketChange,
    change_assignee,
    change_ticket,
)
from crewhub_loops.domain.tickets import get_ticket, top_position
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.domain.waits import enabled_person, is_person
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.richtext.profiles import href as valid_href
from crewhub_loops.richtext.sanitize import Sanitized
from crewhub_loops.timeutil import now_iso

_MAX_URL = 2048
_EDIT_ACTIONS = ("release.edit",)
_PUBLISH_ACTIONS = ("release.publish",)


def _live(tx: Tx, release_id: str) -> sqlite3.Row:
    """The release; a tombstone is gone for a write; `feature_off` if its project has them off."""
    release = get_active_release(tx, release_id)
    if release["deleted_at"] is not None:
        raise ApiError("not_found", "Release not found")
    require_active_project(tx, str(release["project_id"]))
    return release


def _cas(release: sqlite3.Row, revision: int) -> None:
    if int(release["revision"]) != revision:
        raise revision_conflict("release", int(release["revision"]))


def _request_open(release: sqlite3.Row) -> bool:
    return release["publish_requested_at"] is not None and release["published_at"] is None


def _require_package(db: Database, release: sqlite3.Row) -> None:
    """A draft that nobody asked to publish is new work, and new work waits for the package of
    Releases. What was asked goes on, and so does the care of a release that is published."""
    if release["state"] == "draft" and not _request_open(release):
        lifecycle.require_started(db, "releases")


def _made_a_delivery(tx: Tx, carrier_id: str) -> bool:
    """Smoke is decided once, at create: a release that never produced a `release` delivery is
    smoke data and stays silent. Labels are editable, so they are not read again."""
    row = tx.query_one(
        "SELECT 1 FROM deliveries WHERE ticket_id = ? AND reason = 'release' LIMIT 1", (carrier_id,)
    )
    return row is not None


def _bump(tx: Tx, release_id: str, revision: int, sets: dict[str, object]) -> None:
    columns = "".join(f"{col} = ?, " for col in sets)
    tx.execute(
        f"UPDATE releases SET {columns}revision = ?, updated_at = ? WHERE id = ?",  # noqa: S608
        (*sets.values(), revision, now_iso(), release_id),
    )


def _emit_updated(
    tx: Tx,
    release: sqlite3.Row,
    actor_id: str,
    revision: int,
    changed: list[str],
    code: str | None = None,
) -> int:
    payload: dict[str, Any] = {
        "releaseId": release["id"],
        "revision": revision,
        "changed": changed,
    }
    if code is not None:
        payload["code"] = code
    return tx.emit(
        "release.updated", actor_id=actor_id, ticket_id=str(release["ticket_id"]), payload=payload
    )


def _human(tx: Tx, actor_id: str, what: str) -> Party:
    party = load_party(tx, actor_id)
    if party is None or party.kind != "user":
        raise ApiError("forbidden", f"Only a person can {what}")
    return party


# -- patch ----------------------------------------------------------------------------------------


def _eligible_new_members(tx: Tx, project_id: str, ids: Sequence[str]) -> dict[str, sqlite3.Row]:
    """Tickets that may join a draft: same project, Done, unarchived, no carrier, in no release."""
    rows: dict[str, sqlite3.Row] = {}
    never: list[str] = []
    for tid in ids:
        row = tx.query_one("SELECT * FROM tickets WHERE id = ?", (tid,))
        if (
            row is None
            or row["project_id"] != project_id
            or row["parent_id"] is not None  # CL-111: a subtask is not a release member
            or row["status"] != "done"
            or row["resolution"] is not None
            or row["archived_at"] is not None
            or tx.query_one("SELECT 1 FROM releases WHERE ticket_id = ?", (tid,))
            or tx.query_one("SELECT 1 FROM release_tickets WHERE ticket_id = ?", (tid,))
        ):
            never.append(tid)
        else:
            rows[tid] = row
    if never:
        raise ApiError("not_eligible", "Some tickets cannot go in a release", {"ticketIds": never})
    return rows


def _change_members(tx: Tx, release: sqlite3.Row, actor_id: str, want: Sequence[str]) -> None:
    release_id = str(release["id"])
    current = {str(r["ticket_id"]): r for r in release_members(tx, release_id)}
    keep = list(dict.fromkeys(want))
    added = [t for t in keep if t not in current]
    removed = [t for t in current if t not in keep]
    new_rows = _eligible_new_members(tx, str(release["project_id"]), added)
    label = {"id": release_id, "label": _member_label(int(release["number"]), release["version"])}
    for tid in removed:
        if get_ticket(tx, tid)["archived_at"] is not None:
            _unarchive_member(tx, tid, actor_id, release, label, action="release.edit")
        tx.execute("DELETE FROM release_tickets WHERE ticket_id = ?", (tid,))
    batch_id = new_batch_id()
    for tid in added:
        row = new_rows[tid]
        tx.execute(
            "INSERT INTO release_tickets (release_id, ticket_id, position, key, title, kind,"
            " closed_at) VALUES (?, ?, 0, ?, ?, ?, ?)",
            (release_id, tid, row["key"], row["title"], ticket_kind.shown(row), row["closed_at"]),
        )
        archive_ticket_tx(
            tx,
            row,
            actor_id,
            reason="release",
            batch_id=batch_id,
            batch_size=len(added),
            release_action="release.edit",
            release_id=release_id,
        )
        tx.add_history(tid, actor_id, "release", None, label)
    for position, member in enumerate(_ordered(release_members(tx, release_id)), start=1):
        tx.execute(
            "UPDATE release_tickets SET position = ? WHERE ticket_id = ?",
            (position, member["ticket_id"]),
        )


def _edit_effects(ticket_id: str, *groups: str) -> tuple[Entry, ...]:
    entry = Entry("tickets", "update", ticket_id, columns=frozenset(groups), actions=_EDIT_ACTIONS)
    return (entry,)


def _sync_carrier(
    tx: Tx, release: sqlite3.Row, actor_id: str, *, title: str, version: str | None,
    public_url: str, members_changed: bool,
) -> None:  # fmt: skip
    """The carrier ticket follows the release: its title, and its member list when that changed.

    The carrier ticket of a release is written by the RELEASE'S OWN rule (who may patch a release:
    its requested lead, `patch_release`), never by the creator/assignee/lead/operator rule of
    `ticket edit` (CL-319). Both writes still leave their history line with the actor; the member
    list overwrites the description through `body_revisions.replace_body`, which keeps the text it
    replaces (a description a person edited on the carrier is never silently lost)."""
    carrier = get_ticket(tx, str(release["ticket_id"]))
    new_title = _carrier_title(int(release["number"]), version, title)
    now = now_iso()
    # Keep the two text changes and the single version bump in distinct scopes.
    ticket_id = str(carrier["id"])
    text_effects = _edit_effects(ticket_id, "text")
    if new_title != carrier["title"]:
        with authorize(tx, _EDIT_ACTIONS, text_effects):
            tx.execute("UPDATE tickets SET title = ? WHERE id = ?", (new_title, carrier["id"]))
        tx.add_history(str(carrier["id"]), actor_id, "title", carrier["title"], new_title)
    if members_changed:
        members = release_members(tx, str(release["id"]))
        url = f"{public_url.rstrip('/')}/p/{_slug(tx, release)}/releases/{release['id']}"
        body, text = _carrier_body(url, members, _carrier_label(int(release["number"]), version))
        with authorize(tx, _EDIT_ACTIONS, text_effects):
            body_revisions.replace_body(tx, carrier, actor_id, body, text)
    (bookkeeping,) = _edit_effects(ticket_id, "bookkeeping")
    change_ticket(
        tx,
        str(carrier["id"]),
        now=now,
        intent=TicketChange(tx.write_identity, bookkeeping, now=now),
    )


def _slug(reader: Reader, release: sqlite3.Row) -> str:
    row = reader.query_one("SELECT slug FROM projects WHERE id = ?", (release["project_id"],))
    assert row is not None
    return str(row["slug"])


def patch_release(
    db: Database,
    bus: Bus | None,
    release_id: str,
    *,
    actor_id: str,
    is_admin: bool,
    revision: int,
    public_url: str = "",
    title: str | None = None,
    version: str | None = None,
    version_set: bool = False,
    notes: Sanitized | None = None,
    ticket_ids: Sequence[str] | None = None,
    lead_id: str | None = None,
) -> sqlite3.Row:
    """Edit a release. A person edits title, version and notes in any state; the members (draft, not
    tagged) and the requested lead (an admin, draft) too. The requested lead agent edits title,
    version and notes of a draft only. Nothing to change is a no-op (no revision bump)."""
    with write_tx(db, bus) as tx:
        party = load_party(tx, actor_id)
        release = _live(tx, release_id)
        if party is None:
            raise ApiError("forbidden", "Unknown actor")
        if party.kind != "user":
            if not (party.agent_role == "lead" and actor_id == release["requested_lead_id"]):
                raise ApiError("forbidden", "Only the requested lead can edit this release")
            if ticket_ids is not None or lead_id is not None:
                raise ApiError("forbidden", "A lead agent cannot change members or the lead")
            if release["state"] != "draft":
                raise ApiError("release_published", "The release is already published")
        if lead_id is not None and not is_admin:
            raise ApiError("forbidden", "Only an admin can reassign the lead")
        if (ticket_ids is not None or lead_id is not None) and release["state"] != "draft":
            raise ApiError("release_published", "The release is already published")
        _cas(release, revision)

        sets: dict[str, object] = {}
        changed: list[str] = []
        new_title = str(release["title"])
        new_version = release["version"]
        if title is not None:
            cleaned = strip_control(title).strip()
            if not 1 <= len(cleaned) <= 120:
                raise ApiError(
                    "validation_error", "Title must be 1-120 characters", {"field": "title"}
                )
            if cleaned != release["title"]:
                sets["title"], new_title = cleaned, cleaned
                changed.append("title")
        if version_set and version != release["version"]:
            if release["tagged_at"] is not None:
                raise ApiError("release_frozen", "The release is tagged, so its version is locked")
            if version is not None and tx.query_one(
                "SELECT 1 FROM releases WHERE project_id = ? AND version = ? AND id != ?",
                (release["project_id"], version, release_id),
            ):
                raise ApiError("exists", "A release with this version already exists")
            sets["version"], new_version = version, version
            changed.append("version")
        if notes is not None:
            envelope = notes.envelope
            if (None if envelope is None else dumps(envelope)) != release["notes_json"]:
                sets["notes_json"] = None if envelope is None else dumps(envelope)
                sets["notes_text"] = notes.body_text
                changed.append("notes")
        members_changed = False
        if ticket_ids is not None:
            before = {str(r["ticket_id"]) for r in release_members(tx, release_id)}
            if set(ticket_ids) != before:
                if release["tagged_at"] is not None:
                    raise ApiError(
                        "release_frozen", "The release is tagged, so its tickets are locked"
                    )
                _change_members(tx, release, actor_id, ticket_ids)
                members_changed = True
                changed.append("tickets")
        lead: Party | None = None
        if lead_id is not None and lead_id != release["requested_lead_id"]:
            require_not_renamed(tx, lead_id, "requestedLeadId")
            lead = load_party(tx, lead_id)
            if lead is None or not lead.receives_deliveries:
                raise ApiError(
                    "validation_error", "Not an enabled lead agent", {"field": "requestedLeadId"}
                )
            sets["requested_lead_id"] = lead_id
            changed.append("requestedLeadId")
        if not changed:
            return release
        role_asks.ask(
            tx, actor_id, "release.edit", str(release["project_id"]), on=("release", release_id)
        )
        _require_package(db, release)
        if ticket_ids is not None or lead_id is not None:
            lifecycle.require_started(db, "releases")
        new_revision = int(release["revision"]) + 1
        _bump(tx, release_id, new_revision, sets)
        fresh = get_release(tx, release_id)
        if "title" in changed or "version" in changed or members_changed:
            _sync_carrier(
                tx, fresh, actor_id, title=new_title, version=new_version,
                public_url=public_url, members_changed=members_changed,
            )  # fmt: skip
        if lead is not None:
            carrier = get_ticket(tx, str(release["ticket_id"]))
            # A manual reassignment may already have put the requested lead on the carrier.
            changes_hands = carrier["assignee_id"] != lead.id

            assignment = Assignment(
                tx.write_identity,
                str(carrier["id"]),
                actor_id,
                lead.id,
                _EDIT_ACTIONS,
                changes_hands=changes_hands,
            )
            change_assignee(tx, str(carrier["id"]), actor_id, lead.id, assignment=assignment)
        seq = _emit_updated(tx, release, actor_id, new_revision, changed)
        if lead is not None and _made_a_delivery(tx, str(release["ticket_id"])):
            _deliver(
                tx,
                seq,
                str(release["ticket_id"]),
                route_release(actor=require_party(tx, actor_id), lead=lead),
            )
        return get_release(tx, release_id)


# -- publish request ------------------------------------------------------------------------------


def release_facts(
    tx: Tx, release: sqlite3.Row, operation: str, *, admin_force: bool = False
) -> dict[str, object]:
    """What decides one step of a release (`ReleaseFacts`): yes or no, never notes, a version, a
    name or a repository."""
    lead = load_party(tx, str(release["requested_lead_id"]))
    return {
        "operation": operation,
        "published": release["state"] == "published",
        "open_request": _request_open(release),
        # a smoke release wakes no lane
        "silent": not _made_a_delivery(tx, str(release["ticket_id"])),
        "can_deliver": lead is not None and lead.receives_deliveries,
        "admin_force": admin_force,
        "has_notes": bool(str(release["notes_text"]).strip()),
        "has_members": bool(release_members(tx, str(release["id"]))),
        "version_required": release["repo_release_scheme"] is not None,
        "has_version": release["version"] is not None,
    }


def release_choices(facts: Mapping[str, Any]) -> lifecycle.Choices:
    """Core's own rules for one step, the first refusal first."""
    if facts["published"]:
        if facts["operation"] == "publish":
            return lifecycle.Choices("unchanged")
        return lifecycle.Choices("", ("release_published",))
    if facts["operation"] == "withdraw":
        return lifecycle.Choices("withdraw" if facts["open_request"] else "unchanged")
    if facts["operation"] == "request":
        if facts["open_request"]:
            return lifecycle.Choices("unchanged")
        if facts["silent"]:
            return lifecycle.Choices("request_silently")
        return lifecycle.Choices("request", () if facts["can_deliver"] else ("no_release_lead",))
    refusals = []
    if not (facts["open_request"] or facts["admin_force"]):
        refusals.append("publish_not_requested")
    if not facts["has_notes"]:
        refusals.append("notes_required")
    if not facts["has_members"]:
        refusals.append("nothing_to_release")
    if facts["version_required"] and not facts["has_version"]:
        refusals.append("version_required")
    return lifecycle.Choices("publish", tuple(refusals))


_REFUSED = {
    "release_published": "The release is already published",
    "no_release_lead": "The release has no lead agent to publish it",
    "publish_not_requested": "No person has asked for this publish",
    "notes_required": "Write the release notes first",
    "nothing_to_release": "The release has no tickets",
    "version_required": "This project needs a version to publish",
}


def _decide(
    db: Database, tx: Tx, release: sqlite3.Row, facts: dict[str, object], *, new_work: bool
) -> str:
    """The step to take, or its refusal. Asked after the rights, the revision and every answer that
    changes nothing; those are core's."""
    own = release_choices(facts)
    refusal = lifecycle.decide(
        db, tx, "releases", str(release["project_id"]), facts, own, new_work=new_work
    )
    if refusal is not None:
        raise ApiError(refusal, _REFUSED[refusal])
    return own.action


def request_publish(
    db: Database,
    bus: Bus | None,
    release_id: str,
    *,
    actor_id: str,
    revision: int,
) -> sqlite3.Row:
    """A person asks the requested lead to publish: one `release` delivery (event code
    `publish_requested`). Already open: nothing changes. 409 `release_published` once published;
    409 `no_release_lead` when the lead cannot receive it."""
    with write_tx(db, bus) as tx:
        actor = _human(tx, actor_id, "ask for a publish")
        release = _live(tx, release_id)
        if release["state"] != "draft":
            raise ApiError("release_published", "The release is already published")
        if _request_open(release):
            return release
        _cas(release, revision)
        role_asks.ask(tx, actor_id, "release.draft", str(release["project_id"]))
        lifecycle.require_started(db, "releases")
        carrier_id = str(release["ticket_id"])
        lead = load_party(tx, str(release["requested_lead_id"]))
        action = _decide(db, tx, release, release_facts(tx, release, "request"), new_work=True)
        new_revision = int(release["revision"]) + 1
        _bump(
            tx,
            release_id,
            new_revision,
            {"publish_requested_at": now_iso(), "publish_requested_by": actor_id},
        )
        seq = _emit_updated(
            tx, release, actor_id, new_revision, ["publishRequest"], code="publish_requested"
        )
        if action == "request":
            _deliver(tx, seq, carrier_id, route_release(actor=actor, lead=lead))
        return get_release(tx, release_id)


def withdraw_publish_request(
    db: Database, bus: Bus | None, release_id: str, *, actor_id: str, revision: int
) -> sqlite3.Row:
    """A person takes the request back; its delivery, if the lead has not started it, is settled."""
    with write_tx(db, bus) as tx:
        _human(tx, actor_id, "withdraw a publish request")
        release = _live(tx, release_id)
        if release["state"] != "draft":
            raise ApiError("release_published", "The release is already published")
        if not _request_open(release):
            return release
        _cas(release, revision)
        project_id = str(release["project_id"])
        role_asks.ask(tx, actor_id, "release.draft", project_id, takes_back=True)
        _decide(db, tx, release, release_facts(tx, release, "withdraw"), new_work=False)
        withdraw_publish_request_tx(tx, release, actor_id)
        return get_release(tx, release_id)


def withdraw_publish_request_tx(tx: Tx, release: sqlite3.Row, actor_id: str) -> bool:
    """The withdrawal inside the caller's transaction: the request fields cleared, the
    `publish_withdrawn` update event, and its delivery settled. False (nothing written) when no
    request is open. Also run by an admin's delete of a tagged draft (CL-835), so a failure there
    deletes nothing."""
    if not _request_open(release):
        return False
    new_revision = int(release["revision"]) + 1
    _bump(
        tx,
        str(release["id"]),
        new_revision,
        {"publish_requested_at": None, "publish_requested_by": None},
    )
    _emit_updated(tx, release, actor_id, new_revision, ["publishRequest"], code="publish_withdrawn")
    withdraw_publish_request_deliveries(tx, str(release["ticket_id"]), actor_id)
    return True


# -- publish --------------------------------------------------------------------------------------


def _review_effects(tx: Tx, carrier: sqlite3.Row, new_wait: str | None) -> tuple[Entry, ...]:
    if not tx.write_journal_on:
        return ()
    tid = str(carrier["id"])
    # Publication always stamps status_changed_at. Migration 046 clears the asker
    # only if the wait actually changes. A preserved question keeps both parties.
    groups = {"move", "position", "bookkeeping"}
    if carrier["waiting_on_id"] != new_wait:
        groups.add("wait")
    if carrier["status"] != "review" and carrier["parked_until"] is not None:
        groups.add("park")
    entry = Entry(
        "tickets",
        "update",
        tid,
        columns=frozenset(groups),
        value="review",
        actions=_PUBLISH_ACTIONS,
    )
    return (entry,)


def _to_review(tx: Tx, carrier: sqlite3.Row, actor_id: str, requester_id: str) -> None:
    """The carrier ticket goes to Review, waiting on the requester: the state of any finished agent
    work. A person sets Done later. Written like a move (`ticket.moved`), so the requester is
    notified. A person the carrier already waits on stays (CL-138: a publish is no reason to take
    somebody's question away); the requester is put there only when it waits on nobody or on an
    agent, and only while the requester is an enabled person: a requester disabled since their
    request gets no wait (the carrier then waits on nobody: it is not parked on a lead that may
    be the publisher itself, and nobody is notified who cannot act)."""
    ticket_id = str(carrier["id"])
    if is_person(tx, carrier["waiting_on_id"]):
        new_wait: str | None = str(carrier["waiting_on_id"])
    else:
        new_wait = requester_id if enabled_person(tx, requester_id) else None
    now = now_iso()
    position = top_position(tx, str(carrier["project_id"]), "review")
    with authorize(tx, _PUBLISH_ACTIONS, _review_effects(tx, carrier, new_wait)):
        tx.execute(
            "UPDATE tickets SET status = 'review', position = ?, waiting_on_id = ?,"
            " closed_at = NULL, resolution = NULL, resolution_reason = NULL,"
            " version = version + 1, updated_at = ?, status_changed_at = ? WHERE id = ?",
            (position, new_wait, now, now, ticket_id),
        )
    # leaving In progress ends "awaiting deploy" here too (a publish is a way out of In progress)
    cleared = False
    if carrier["status"] == "in_progress":
        removal = (
            ReadyRemoval(ticket_id, "publish", _PUBLISH_ACTIONS) if tx.write_journal_on else None
        )
        cleared = clear_awaiting_deploy(tx, ticket_id, actor_id, removal=removal)
    if carrier["status"] != "review":
        tx.add_history(ticket_id, actor_id, "status", carrier["status"], "review")
    if carrier["waiting_on_id"] != new_wait:
        tx.add_history(ticket_id, actor_id, "waiting_on", carrier["waiting_on_id"], new_wait)
    tx.emit(
        "ticket.moved",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={
            "from": carrier["status"],
            "to": "review",
            "position": position,
            **({"labelsCleared": [AWAITING_DEPLOY_NAME]} if cleared else {}),
        },
    )


def publish_release(
    db: Database,
    bus: Bus | None,
    release_id: str,
    *,
    actor_id: str,
    is_admin: bool,
    revision: int,
    force: bool = False,
    target: report_input.ReportInput | None = None,
) -> sqlite3.Row:
    """Publish. The requested lead agent, only while a publish request is open (else 403
    `publish_not_requested`); or an admin with `force` (the lead is down). Needs notes (409
    `notes_required`), at least one member (409 `nothing_to_release`) and, for a release made
    against a versioned repo (its snapshot), a version (409 `version_required`). An already
    published release answers 200 with no event. The carrier goes to Review, waiting on the
    requester."""
    with (
        report_input.pending(db, target) as pending,
        write_tx(db, bus, after_commit=pending) as tx,
    ):
        party = load_party(tx, actor_id)
        release = _live(tx, release_id)
        if party is None:
            raise ApiError("forbidden", "Unknown actor")
        if party.kind == "user":
            if not (is_admin and force):
                raise ApiError(
                    "publish_not_requested",
                    "Ask the lead to publish (publish request); only an admin can force it",
                )
        elif force or not (party.agent_role == "lead" and actor_id == release["requested_lead_id"]):
            raise ApiError("forbidden", "Only the requested lead can publish this release")
        if release["state"] == "published":
            return release
        if party.kind != "user" and not _request_open(release):
            raise ApiError("publish_not_requested", "No person has asked for this publish")
        _cas(release, revision)
        role_asks.ask(
            tx, actor_id, "release.publish", str(release["project_id"]), on=("release", release_id)
        )
        _require_package(db, release)
        project = tx.query_one("SELECT * FROM projects WHERE id = ?", (release["project_id"],))
        assert project is not None
        facts = release_facts(tx, release, "publish", admin_force=party.kind == "user")
        # what a person asked for is work under way; a forced publication is new
        _decide(db, tx, release, facts, new_work=not _request_open(release))
        now = now_iso()
        new_revision = int(release["revision"]) + 1
        sets: dict[str, object] = {
            "state": "published",
            "published_at": now,
            "published_by": actor_id,
        }
        if project["app_note"] == "crewhub":  # the published release is the app entry
            sets["app_note_at"] = now
        _bump(tx, release_id, new_revision, sets)
        requester = release["publish_requested_by"] or release["created_by"]
        carrier = get_ticket(tx, str(release["ticket_id"]))
        with releasing(tx, carrier, actor_id):  # Review frees what the carrier blocked (T64)
            _to_review(tx, carrier, actor_id, str(requester))
        tx.emit(
            "release.published",
            actor_id=actor_id,
            ticket_id=str(release["ticket_id"]),
            payload={
                "releaseId": release_id,
                "revision": new_revision,
                "version": release["version"],
            },
        )
        from crewhub_loops.domain.reports import (
            release_report_after_publish,  # noqa: PLC0415 - cycle
        )

        written = release_report_after_publish(tx, release_id)
        if pending is not None:
            pending.capture(written)
        return get_release(tx, release_id)


def write_given_up_report(
    db: Database,
    bus: Bus | None,
    release_id: str,
    *,
    principal: Principal,
    target: report_input.ReportInput | None = None,
) -> sqlite3.Row:
    """CL-955: an admin, signed in here, has the report written that was given up after seven days.
    Never a key and never an agent; audited. A release that has a report by now changes nothing."""
    from crewhub_loops.domain.reports import write_given_up_in_tx  # noqa: PLC0415 - cycle

    with report_input.pending(db, target) as pending, write_tx(db, bus, after_commit=pending) as tx:
        plugin_permissions.require_session(tx, principal)
        require_human_admin(tx, principal.id)
        release = _live(tx, release_id)
        written = write_given_up_in_tx(tx, release)
        if written is None:
            return release
        report = written[1]
        audit.record(
            tx,
            actor_id=principal.id,
            action="releases.report.write",
            target_id=release_id,
            evidence={"report": str(report["id"]), "number": int(report["number"])},
            outcome="written",
        )
        if pending is not None:
            pending.capture(written)
        return get_release(tx, release_id)


# -- tag and app note -----------------------------------------------------------------------------


def _no_controls(value: str) -> bool:
    return all(ord(c) > 32 and ord(c) != 127 for c in value)


def check_tag_url(url: str, repo: str, version: str) -> None:
    """`https://github.com/{repo}/releases/tag/v{version}` exactly: ASCII only, no userinfo, port,
    query or fragment. Only the owner and the repo compare case-insensitively (GitHub names are
    ASCII); `/releases/tag/v{version}` is compared exactly, so `v1.0-RC1` is not `1.0-rc1`.
    Never fetched. 400 `bad_tag_url`."""
    bad = ApiError("bad_tag_url", "That is not the tag link of this release")
    if len(url) > _MAX_URL or not url.isascii() or not _no_controls(url):
        raise bad
    try:
        parts = urlsplit(url)
    except ValueError:
        raise bad from None
    if parts.scheme != "https" or parts.netloc != "github.com" or parts.query or parts.fragment:
        raise bad
    if "?" in url or "#" in url or "%" in parts.path:
        raise bad
    got = parts.path.split("/")
    want = f"/{repo}/releases/tag/v{version}".split("/")
    if (
        len(got) != len(want)
        or [g.lower() for g in got[:3]] != [w.lower() for w in want[:3]]
        or got[3:] != want[3:]
    ):
        raise bad


def _tag_actor(tx: Tx, release: sqlite3.Row, actor_id: str, is_admin: bool) -> None:
    """An admin at any time; the project's lead agent only while a publish request is open (A1)."""
    party = load_party(tx, actor_id)
    if party is None:
        raise ApiError("forbidden", "Unknown actor")
    if party.kind == "user":
        if not is_admin:
            raise ApiError("forbidden", "Only an admin or the project lead can record a tag")
        return
    project = tx.query_one("SELECT lead_id FROM projects WHERE id = ?", (release["project_id"],))
    if party.agent_role != "lead" or project is None or project["lead_id"] != actor_id:
        raise ApiError("forbidden", "Only the project lead can record a tag")
    if not _request_open(release):
        raise ApiError("publish_not_requested", "No person has asked for this publish")


def record_tag(
    db: Database,
    bus: Bus | None,
    release_id: str,
    *,
    actor_id: str,
    is_admin: bool,
    revision: int,
    url: str,
    sha: str,
) -> sqlite3.Row:
    """Record the GitHub tag the lead made: URL and the 40-hex commit. It freezes a draft (members
    and version). The same values again are a 200; other values are a 409. The link is checked
    against the repo in the release's snapshot, not against the project's target of today."""
    with write_tx(db, bus) as tx:
        release = _live(tx, release_id)
        _tag_actor(tx, release, actor_id, is_admin)
        if release["repo_release_scheme"] is None or not release["repo_owner_name"]:
            raise ApiError("conflict", "This project is not set up for GitHub tags")
        if release["version"] is None:
            raise ApiError(
                "version_required", "The release needs a version before it can be tagged"
            )
        check_tag_url(url, str(release["repo_owner_name"]), str(release["version"]))
        if release["tagged_at"] is not None:
            if (release["github_tag_url"], release["tag_sha"]) == (url, sha):
                return release
            raise ApiError("conflict", "This release is already tagged with other values")
        _cas(release, revision)
        role_asks.ask(tx, actor_id, "release.tag", str(release["project_id"]))
        _require_package(db, release)
        new_revision = int(release["revision"]) + 1
        now = now_iso()
        _bump(
            tx,
            release_id,
            new_revision,
            {"github_tag_url": url, "tag_sha": sha, "tagged_at": now},
        )
        _emit_updated(tx, release, actor_id, new_revision, ["tag"])
        return get_release(tx, release_id)


def check_app_note(url: str | None, skipped: str | None) -> tuple[str | None, str | None]:
    """Exactly one of a link (https, no userinfo, at most 2048 characters, never fetched) or a
    skip reason (1-200 characters). 400 `bad_app_note`."""
    bad = ApiError("bad_app_note", "Send either a link or a reason to skip, not both")
    if (url is None) == (skipped is None):
        raise bad
    if url is not None:
        try:
            parts = urlsplit(url)
            valid_href(url)
        except ValueError:
            raise ApiError("bad_app_note", "That app note link is not valid") from None
        if (
            len(url) > _MAX_URL
            or not _no_controls(url)
            or parts.scheme != "https"
            or not parts.hostname
            or "@" in parts.netloc
        ):
            raise ApiError("bad_app_note", "That app note link is not valid")
        return url, None
    reason = strip_control(skipped or "").strip()
    if not 1 <= len(reason) <= 200:
        raise ApiError("bad_app_note", "The reason must be 1-200 characters")
    return None, reason


def record_app_note(
    db: Database,
    bus: Bus | None,
    release_id: str,
    *,
    actor_id: str,
    is_admin: bool,
    revision: int,
    url: str | None,
    skipped: str | None,
) -> sqlite3.Row:
    """Record that the lead posted the note in its own app (link) or skipped it (reason). Only
    for a project with `app_note = own`; for `crewhub` the published release is the entry."""
    with write_tx(db, bus) as tx:
        release = _live(tx, release_id)
        party = load_party(tx, actor_id)
        project = tx.query_one("SELECT * FROM projects WHERE id = ?", (release["project_id"],))
        assert project is not None
        if party is None:
            raise ApiError("forbidden", "Unknown actor")
        if party.kind == "user":
            if not is_admin:
                raise ApiError("forbidden", "Only an admin or the project lead can record it")
        elif party.agent_role != "lead" or project["lead_id"] != actor_id:
            raise ApiError("forbidden", "Only the project lead can record it")
        good_url, reason = check_app_note(url, skipped)
        if project["app_note"] != "own":
            raise ApiError("bad_app_note", "This project keeps no app note of its own")
        if (release["app_note_url"], release["app_note_skipped"]) == (good_url, reason):
            return release
        _cas(release, revision)
        role_asks.ask(tx, actor_id, "release.app_note", str(release["project_id"]))
        _require_package(db, release)
        new_revision = int(release["revision"]) + 1
        _bump(
            tx,
            release_id,
            new_revision,
            {"app_note_url": good_url, "app_note_skipped": reason, "app_note_at": now_iso()},
        )
        _emit_updated(tx, release, actor_id, new_revision, ["appNote"])
        return get_release(tx, release_id)


# -- what's new -----------------------------------------------------------------------------------


def whats_new(reader: Reader, limit: int = 5) -> list[sqlite3.Row]:
    """Published releases of `crewhub` app-note projects whose releases feature is on."""
    default = int(bool(REGISTRY[RELEASES].default))
    return reader.query(
        "SELECT r.* FROM releases r JOIN projects p ON p.id = r.project_id"
        " LEFT JOIN project_features f ON f.project_id = p.id AND f.key = ?"
        " WHERE r.state = 'published' AND r.deleted_at IS NULL AND p.app_note = 'crewhub'"
        " AND COALESCE(f.value = 'true', ?)"
        " ORDER BY r.published_at DESC, r.id DESC LIMIT ?",
        (RELEASES, default, limit),
    )


def withdraw_publish_request_deliveries(tx: Tx, ticket_id: str, actor_id: str) -> int:
    """A person withdrew a publish request: settle the delivery it made if nobody started it."""
    rows = tx.query(
        "SELECT d.* FROM deliveries d JOIN events e ON e.seq = d.event_seq"
        " WHERE d.ticket_id = ? AND d.reason = 'release'"
        " AND json_extract(e.payload, '$.code') = 'publish_requested'"
        " AND (d.state = 'pending' OR (d.state = 'claimed' AND d.attempt_started_at IS NULL))",
        (ticket_id,),
    )
    for row in rows:
        settle_obsolete(tx, row, actor_id, "publish_withdrawn")
    return len(rows)
