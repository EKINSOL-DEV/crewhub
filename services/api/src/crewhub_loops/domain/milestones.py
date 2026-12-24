"""Milestones (CL-37, PLAN-crewhub-loops-milestones §1, §2.1): create, read, list, edit, order,
archive, delete.

A milestone is a collector between a project and its tickets. Every write is one `write_tx` and a
compare-and-swap on `milestones.revision`; every read and write of a milestone needs the project's
`milestones` feature on (409 `feature_off`), and every write an unarchived project. People manage
the lifecycle (the routers only admit people); tickets are never changed by a milestone's state.

State machine: `planned <-> active`, `planned|active -> done|cancelled` (sets `completed_at`),
`done|cancelled -> active` (reopen, clears it). `done` and `cancelled` freeze title, description,
date and owner until reopened. Archived means read-only; only `done` or `cancelled` can be archived.
"""

import sqlite3
from datetime import UTC, datetime
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, revision_conflict
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations, lifecycle, request_ends, role_asks, schedule
from crewhub_loops.domain.common import (
    Reader,
    decode_cursor,
    encode_cursor,
    get_principal,
    is_off,
    require_not_renamed,
    require_not_viewer,
)
from crewhub_loops.domain.delegations import delegated_write
from crewhub_loops.domain.features import MILESTONES, require_feature
from crewhub_loops.domain.projects import get_project, get_project_by_id, require_active_project
from crewhub_loops.domain.rights import (
    require_human,
    require_human_or_project_admin,
    right_evidence,
)
from crewhub_loops.domain.tickets import POSITION_GAP
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.ids import MILESTONE_ID_RE, MILESTONE_KEY_RE, PREFIXES, new_id
from crewhub_loops.richtext.sanitize import Sanitized
from crewhub_loops.timeutil import now_iso


@cache
def zone() -> ZoneInfo:
    """The ONE zone a milestone's days are counted in (CL-717): the install's, the one Scheduled
    reads (`schedule.install_zone`), read once per process like `scheduled_tasks.zone`. A test that
    sets `TZ` clears it with `zone.cache_clear()`."""
    return schedule.install_zone()


def today() -> str:
    """The install's calendar day right now, `YYYY-MM-DD` (CL-717): what a browser that does not
    know the zone's name shows "overdue" by, instead of a guess."""
    return datetime.now(UTC).astimezone(zone()).date().isoformat()


MIN_GAP = 1e-6
_CLOSED = ("done", "cancelled")
_TRANSITIONS = {
    "planned": {"active", "done", "cancelled"},
    "active": {"planned", "done", "cancelled"},
    "done": {"active"},
    "cancelled": {"active"},
}


def milestone_key(project_key: str, number: int) -> str:
    """`CL-M3`: derived when read, never stored."""
    return f"{project_key}-M{number}"


def get_milestone(reader: Reader, ref: str) -> sqlite3.Row:
    """By `ms_…` id or by key (`CL-M3`); 404 otherwise."""
    row: sqlite3.Row | None = None
    if MILESTONE_ID_RE.match(ref):
        row = reader.query_one("SELECT * FROM milestones WHERE id = ?", (ref,))
    elif MILESTONE_KEY_RE.match(ref):
        key, _, number = ref.rpartition("-M")
        row = reader.query_one(
            "SELECT m.* FROM milestones m JOIN projects p ON p.id = m.project_id"
            " WHERE p.key = ? AND m.number = ?",
            (key, int(number)),
        )
    if row is None:
        raise ApiError("not_found", "Milestone not found")
    return row


def get_active_milestone(reader: Reader, ref: str) -> sqlite3.Row:
    """`get_milestone` for a caller that reads or changes it: 409 `feature_off` when the project has
    milestones off. Every route looks its milestone up through this, inside its own transaction for
    a write, so a switch-off between the request and the write cannot be missed."""
    row = get_milestone(reader, ref)
    require_feature(reader, str(row["project_id"]), MILESTONES)
    return row


def _open_for_write(tx: Tx, row: sqlite3.Row, revision: int) -> None:
    """Unarchived project, unarchived milestone, and the revision the caller saw."""
    require_active_project(tx, str(row["project_id"]))
    if row["archived_at"] is not None:
        raise ApiError("milestone_archived", "This milestone is archived")
    if int(row["revision"]) != revision:
        raise revision_conflict("milestone", int(row["revision"]))


def require_open(row: sqlite3.Row) -> None:
    """Membership changes need an open milestone: not archived, not `done` or `cancelled`."""
    if row["archived_at"] is not None:
        raise ApiError("milestone_archived", "This milestone is archived")
    if row["state"] in _CLOSED:
        raise ApiError("milestone_closed", "This milestone is closed: reopen it first")


def milestone_event(
    tx: Tx, type_: str, row: sqlite3.Row, actor_id: str, extra: dict[str, Any] | None = None
) -> int:
    """A milestone event (project scoped, no ticket) with the derived key."""
    return _emit(tx, type_, row, actor_id, _key_of(tx, row), extra, via_right=False)


def check_revision(row: sqlite3.Row, revision: int) -> None:
    if int(row["revision"]) != revision:
        raise revision_conflict("milestone", int(row["revision"]))


def _require_owner(reader: Reader, owner_id: str | None) -> None:
    """The milestone lead is a person or a lead agent (never a router, a probe or `system`), and
    its account is on."""
    if owner_id is None:
        return
    require_not_renamed(reader, owner_id, "ownerId")
    principal = get_principal(reader, owner_id)
    ok = principal is not None and (
        principal["kind"] == "user"
        or (principal["kind"] == "agent" and principal["agent_role"] == "lead")
    )
    if ok:  # L1: a viewer only looks; a milestone it owned could not be handed on
        require_not_viewer(principal, "ownerId")
    if not ok:
        raise ApiError(
            "validation_error",
            "The owner must be a person or a lead agent",
            {"field": "ownerId", "reason": "not_owner"},
        )
    if is_off(reader, owner_id):
        raise ApiError(
            "validation_error",
            "This account is switched off, so it cannot be the owner of a milestone",
            {"field": "ownerId", "reason": "owner_off"},
        )


def _emit(
    tx: Tx,
    type_: str,
    row: sqlite3.Row,
    actor_id: str,
    key: str,
    extra: dict[str, Any] | None = None,
    *,
    via_right: bool = True,
) -> int:
    """A milestone event: project scoped, no ticket."""
    return delegations.emit(
        tx,
        type_,
        actor_id=actor_id,
        project_id=str(row["project_id"]),
        payload={
            "milestoneId": str(row["id"]),
            "key": key,
            "title": str(row["title"]),
            **(right_evidence(tx, actor_id, str(row["project_id"])) if via_right else {}),
            **(extra or {}),
        },
    )


def _key_of(reader: Reader, row: sqlite3.Row) -> str:
    project = get_project_by_id(reader, str(row["project_id"]))
    return milestone_key(str(project["key"]), int(row["number"]))


def list_milestones(
    reader: Reader,
    slug: str,
    *,
    state: str | None = None,
    archived: bool = False,
    limit: int = 50,
    cursor: str | None = None,
) -> tuple[list[sqlite3.Row], str | None]:
    """The project's milestones by `position` (then id); unarchived unless `archived`."""
    project = get_project(reader, slug)
    require_feature(reader, str(project["id"]), MILESTONES)
    where = ["project_id = ?", "archived_at IS NOT NULL" if archived else "archived_at IS NULL"]
    params: list[Any] = [project["id"]]
    if state is not None:
        where.append("state = ?")
        params.append(state)
    after = decode_cursor(cursor, 2)
    if after is not None:
        if type(after[0]) not in (int, float) or type(after[1]) is not str:  # noqa: E721
            raise ApiError("validation_error", "Invalid cursor")
        where.append("(position > ? OR (position = ? AND id > ?))")
        params += [after[0], after[0], after[1]]
    rows = reader.query(
        f"SELECT * FROM milestones WHERE {' AND '.join(where)}"  # noqa: S608
        " ORDER BY position, id LIMIT ?",
        (*params, limit + 1),
    )
    page = rows[:limit]
    more = len(rows) > limit
    return page, encode_cursor([page[-1]["position"], page[-1]["id"]]) if more else None


@delegated_write("milestones.create", "slug")
def create_milestone(
    db: Database,
    bus: Bus | None,
    slug: str,
    *,
    actor_id: str,
    title: str,
    description: Sanitized | None = None,
    target_date: str | None = None,
    owner_id: str | None = None,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """A `planned` milestone at the end of the project's list."""
    with write_tx(db, bus) as tx:
        project = get_project(tx, slug)
        project_id = str(project["id"])
        require_human_or_project_admin(
            tx,
            actor_id,
            project_id,
            human_admin=False,
            owner_user_id=owner_user_id,
            authorization=authorization,
        )
        require_feature(tx, project_id, MILESTONES)
        require_active_project(tx, project_id)
        _require_owner(tx, owner_id)
        role_asks.ask(tx, actor_id, "milestone.admin", project_id)
        lifecycle.require_started(db, "milestones")
        number = int(project["next_milestone_number"])
        tx.execute(
            "UPDATE projects SET next_milestone_number = ? WHERE id = ?", (number + 1, project_id)
        )
        last = tx.query_one(
            "SELECT max(position) AS p FROM milestones WHERE project_id = ?", (project_id,)
        )
        position = (
            POSITION_GAP if last is None or last["p"] is None else float(last["p"]) + POSITION_GAP
        )
        milestone_id = new_id(PREFIXES["milestone"])
        now = now_iso()
        envelope = None if description is None else description.envelope
        tx.execute(
            "INSERT INTO milestones (id, project_id, number, title, description_json,"
            " description_text, state, target_date, position, owner_id, created_by, created_at,"
            " updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?, ?, ?, ?, ?)",
            (
                milestone_id,
                project_id,
                number,
                title,
                None if envelope is None else dumps(envelope),
                "" if description is None else description.body_text,
                target_date,
                position,
                owner_id,
                actor_id,
                now,
                now,
            ),
        )
        row = get_milestone(tx, milestone_id)
        _emit(tx, "milestone.created", row, actor_id, milestone_key(str(project["key"]), number))
    return row


def _ask_admin(tx: Tx, actor_id: str, row: sqlite3.Row) -> None:
    role_asks.ask(tx, actor_id, "milestone.admin", str(row["project_id"]), thing=str(row["id"]))


def change_choices(current: str, wanted: str | None, *, edits: bool) -> lifecycle.Choices:
    """What a change of state or of the text may do. Core's own order: the step first."""
    target = wanted or current
    refusals: list[str] = []
    if target != current and target not in _TRANSITIONS[current]:
        refusals.append("transition")
    if current in _CLOSED and target != "active" and edits:
        refusals.append("milestone_closed")
    return lifecycle.Choices(target, tuple(refusals))


@delegated_write("milestones.patch", "ref")
def patch_milestone(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    revision: int,
    changes: dict[str, Any],
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """Apply the fields present in `changes` (`title`, `description` as a `Sanitized`,
    `target_date`, `owner_id`, `state`); absent = untouched, `None` clears a date or an owner.
    Nothing that really changes = no write and no revision bump."""
    with write_tx(db, bus) as tx:
        row = get_active_milestone(tx, ref)
        require_human_or_project_admin(
            tx,
            actor_id,
            str(row["project_id"]),
            human_admin=False,
            owner_user_id=owner_user_id,
            authorization=authorization,
        )
        _open_for_write(tx, row, revision)
        current = str(row["state"])
        wanted = changes.get("state")
        reopening = wanted == "active" and current in _CLOSED
        edits = {k for k in ("title", "description", "target_date", "owner_id") if k in changes}
        sets: dict[str, Any] = {}
        old: dict[str, Any] = {}
        new: dict[str, Any] = {}
        for column, field in (
            ("title", "title"),
            ("target_date", "targetDate"),
            ("owner_id", "ownerId"),
        ):
            if column in changes and changes[column] != row[column]:
                sets[column] = changes[column]
                old[field], new[field] = row[column], changes[column]
        description = changes.get("description")
        if description is not None:
            envelope = description.envelope
            stored = None if envelope is None else dumps(envelope)
            if (
                stored != row["description_json"]
                or description.body_text != row["description_text"]
            ):
                sets["description_json"] = stored
                sets["description_text"] = description.body_text
        moment = now_iso()
        closing = wanted in _CLOSED and wanted != current
        if wanted is not None and wanted != current:
            sets["state"] = wanted
            old["state"], new["state"] = current, wanted
            if wanted == "active" and row["started_at"] is None:
                sets["started_at"] = moment
            if closing:
                sets["completed_at"] = moment
            elif reopening:
                sets["completed_at"] = None
        # A milestone can always be cancelled, also without its package. Anything else is new work
        new_work = changes != {"state": "cancelled"}
        own = change_choices(current, wanted, edits=bool(edits))
        refusal = next(iter(own.refusals), None)
        if sets:  # who changes nothing is not asked for a role, so the package is not asked either
            _ask_admin(tx, actor_id, row)
            if new_work:
                lifecycle.require_started(db, "milestones")
            facts = {
                "operation": "change",
                "current": current,
                "wanted": wanted,
                "edits": bool(edits),
            }
            refusal = lifecycle.decide(
                db, tx, "milestones", str(row["project_id"]), facts, own, new_work=new_work
            )
        if refusal == "transition":
            raise ApiError(
                "validation_error",
                f"A {current} milestone cannot become {wanted}",
                {"field": "state", "reason": "transition"},
            )
        if refusal is not None:
            raise ApiError("milestone_closed", "This milestone is closed: reopen it to edit it")
        if (
            "owner_id" in sets
        ):  # an owner that was switched off since stays, until another is chosen
            _require_owner(tx, changes["owner_id"])
        if reopening:  # a closed milestone becomes open: its owner must not be an alias
            require_not_renamed(tx, changes.get("owner_id", row["owner_id"]), "ownerId")
        if not sets:
            return row
        sets["revision"] = int(row["revision"]) + 1
        sets["updated_at"] = moment
        assignments = ", ".join(f"{column} = ?" for column in sets)
        tx.execute(f"UPDATE milestones SET {assignments} WHERE id = ?", (*sets.values(), row["id"]))  # noqa: S608
        updated = get_milestone(tx, str(row["id"]))
        key = _key_of(tx, updated)
        changed = [
            f
            for f in ("title", "description", "targetDate", "ownerId", "state")
            if f in old or (f == "description" and "description_json" in sets)
        ]
        if changed and not (changed == ["state"] and closing):
            _emit(
                tx,
                "milestone.updated",
                updated,
                actor_id,
                key,
                {"changed": changed, "old": old, "new": new},
            )
        if closing:
            _emit(
                tx,
                f"milestone.{'completed' if wanted == 'done' else 'cancelled'}",
                updated,
                actor_id,
                key,
            )
    return updated


@delegated_write("milestones.move", "ref")
def move_milestone(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    revision: int,
    after_id: str | None,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """Move below `after_id` (`None` = top) among the project's unarchived milestones (an archived
    one is out of the order and never touched); renumbers when the gap runs out. Every row whose
    position changes is a write of that milestone: revision + 1, `updated_at`, and an event."""
    with write_tx(db, bus) as tx:
        row = get_active_milestone(tx, ref)
        require_human_or_project_admin(
            tx,
            actor_id,
            str(row["project_id"]),
            human_admin=False,
            owner_user_id=owner_user_id,
            authorization=authorization,
        )
        _open_for_write(tx, row, revision)
        others = tx.query(
            "SELECT id, position FROM milestones WHERE project_id = ? AND id != ?"
            " AND archived_at IS NULL ORDER BY position, id",
            (row["project_id"], row["id"]),
        )
        ids = [str(r["id"]) for r in others]
        if after_id is not None and after_id not in ids:
            raise ApiError("bad_anchor", "afterId is not another milestone of this project")
        _ask_admin(tx, actor_id, row)
        if after_id is None:
            position = float(others[0]["position"]) - POSITION_GAP if others else POSITION_GAP
        else:
            at = ids.index(after_id)
            anchor = float(others[at]["position"])
            if at + 1 == len(others):
                position = anchor + POSITION_GAP
            elif float(others[at + 1]["position"]) - anchor < MIN_GAP:
                ids.insert(at + 1, str(row["id"]))
                old_positions = {str(r["id"]): float(r["position"]) for r in others}
                moment = now_iso()
                for index, mid in enumerate(ids, start=1):
                    if mid == str(row["id"]) or old_positions[mid] == index * POSITION_GAP:
                        continue  # the moved row is written below; an unchanged row stays as it is
                    tx.execute(
                        "UPDATE milestones SET position = ?, revision = revision + 1,"
                        " updated_at = ? WHERE id = ?",
                        (index * POSITION_GAP, moment, mid),
                    )
                    renumbered = get_milestone(tx, mid)
                    _emit(
                        tx,
                        "milestone.updated",
                        renumbered,
                        actor_id,
                        _key_of(tx, renumbered),
                        {
                            "changed": ["position"],
                            "old": {"position": old_positions[mid]},
                            "new": {"position": index * POSITION_GAP},
                        },
                    )
                position = (ids.index(str(row["id"])) + 1) * POSITION_GAP
            else:
                position = (anchor + float(others[at + 1]["position"])) / 2
        tx.execute(
            "UPDATE milestones SET position = ?, revision = revision + 1, updated_at = ?"
            " WHERE id = ?",
            (position, now_iso(), row["id"]),
        )
        updated = get_milestone(tx, str(row["id"]))
        _emit(
            tx,
            "milestone.updated",
            updated,
            actor_id,
            _key_of(tx, updated),
            {"changed": ["position"], "old": {}, "new": {"position": position}},
        )
    return updated


@delegated_write("milestones.archive", "ref")
def archive_milestone(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    revision: int,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """Only `done` or `cancelled`; an archived milestone is read-only."""
    with write_tx(db, bus) as tx:
        row = get_active_milestone(tx, ref)
        require_human_or_project_admin(
            tx,
            actor_id,
            str(row["project_id"]),
            human_admin=False,
            owner_user_id=owner_user_id,
            authorization=authorization,
        )
        _open_for_write(tx, row, revision)
        if row["state"] not in _CLOSED:
            raise ApiError("milestone_open", "Only a done or cancelled milestone can be archived")
        _ask_admin(tx, actor_id, row)
        now = now_iso()
        tx.execute(
            "UPDATE milestones SET archived_at = ?, archived_by = ?, revision = revision + 1,"
            " updated_at = ? WHERE id = ?",
            (now, actor_id, now, row["id"]),
        )
        request_ends.name_removed(tx, "milestone", str(row["project_id"]), str(row["title"]))
        updated = get_milestone(tx, str(row["id"]))
        _emit(tx, "milestone.archived", updated, actor_id, _key_of(tx, updated))
    return updated


@delegated_write("milestones.restore", "ref")
def restore_milestone(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    revision: int,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """Clears `archived_at` and keeps the state."""
    with write_tx(db, bus) as tx:
        row = get_active_milestone(tx, ref)
        require_human_or_project_admin(
            tx,
            actor_id,
            str(row["project_id"]),
            human_admin=False,
            owner_user_id=owner_user_id,
            authorization=authorization,
        )
        require_active_project(tx, str(row["project_id"]))
        if int(row["revision"]) != revision:
            raise revision_conflict("milestone", int(row["revision"]))
        if row["archived_at"] is None:
            raise ApiError("conflict", "This milestone is not archived")
        _ask_admin(tx, actor_id, row)
        tx.execute(
            "UPDATE milestones SET archived_at = NULL, archived_by = NULL, revision = revision + 1,"
            " updated_at = ? WHERE id = ?",
            (now_iso(), row["id"]),
        )
        updated = get_milestone(tx, str(row["id"]))
        _emit(tx, "milestone.restored", updated, actor_id, _key_of(tx, updated))
    return updated


def delete_milestone(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    revision: int,
    owner_user_id: str | None = None,
) -> None:
    """Only a milestone with no history: no membership log row, no hand-off, no attached ticket.
    Anything else keeps its tombstone: cancel it and archive it."""
    with write_tx(db, bus) as tx:
        require_human(tx, actor_id)
        row = get_active_milestone(tx, ref)
        _open_for_write(tx, row, revision)
        mid = row["id"]
        used = (
            tx.query_one(
                "SELECT 1 FROM milestone_members_log WHERE milestone_id = ? LIMIT 1", (mid,)
            )
            or tx.query_one(
                "SELECT 1 FROM milestone_handoffs WHERE milestone_id = ? LIMIT 1", (mid,)
            )
            or tx.query_one("SELECT 1 FROM tickets WHERE milestone_id = ? LIMIT 1", (mid,))
        )
        if used is not None:
            raise ApiError(
                "milestone_has_history",
                "This milestone has history: cancel it and archive it instead",
            )
        role_asks.ask(tx, actor_id, "milestone.delete", str(row["project_id"]))
        key = _key_of(tx, row)
        tx.execute("DELETE FROM milestone_progress_days WHERE milestone_id = ?", (mid,))
        tx.execute("DELETE FROM milestones WHERE id = ?", (mid,))
        request_ends.name_removed(tx, "milestone", str(row["project_id"]), str(row["title"]))
        _emit(tx, "milestone.deleted", row, actor_id, key)
