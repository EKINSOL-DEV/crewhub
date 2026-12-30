"""Labels: global (`project_id` NULL) or per project; a ticket carries both kinds."""

import sqlite3
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, revision_conflict
from crewhub_loops.auth.permission_transitions import EDGE_TABLE, READY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations, request_ends, role_asks
from crewhub_loops.domain.common import Reader, strip_control
from crewhub_loops.domain.delegations import delegated_write
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.rights import (
    require_human_or_project_admin,
)
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso

# Names the system reads: `smoke` (never reaches a lane), `awaiting-deploy` (the watchdog leaves the
# ticket alone) and `release`. A project label must not borrow them: the global labels of these
# names are the only ones that count. Compared case-insensitively.
RESERVED_LABELS = frozenset({"smoke", "awaiting-deploy", "release", "tutorial"})
DEFAULT_LABEL_COLOR = "mist"  # a label made by the system (the seed, a rule template)
AWAITING_DEPLOY_ID = "lb_awaiting_deploy"  # the global label of migration 012
AWAITING_DEPLOY_NAME = "awaiting-deploy"


def is_reserved(name: str) -> bool:
    return name.strip().casefold() in RESERVED_LABELS


def global_label(reader: Reader, name: str) -> sqlite3.Row | None:
    """The global label called `name` (case-insensitive), never a project's."""
    return reader.query_one(
        "SELECT * FROM labels WHERE project_id IS NULL AND lower(name) = lower(?)", (name.strip(),)
    )


def list_labels(reader: Reader, project_id: str) -> list[sqlite3.Row]:
    """The project's labels plus the global ones."""
    return reader.query(
        "SELECT * FROM labels WHERE project_id = ? OR project_id IS NULL ORDER BY name, id",
        (project_id,),
    )


def create_label(
    db: Database, *, name: str, color: str, project_slug: str | None = None
) -> sqlite3.Row:
    """SEED ONLY (its one caller is `seed/features.py`; a label made through the API is
    `create_label_admin`: an event, another error for a reserved name). Create a project label, or
    a global one when `project_slug` is None. 409 `exists`; 400 `reserved_label` for a project
    label named like one of `RESERVED_LABELS`."""
    if project_slug is not None and is_reserved(name):
        raise ApiError(
            "validation_error",
            "This label name is reserved",
            {"name": name, "reason": "reserved_label"},
        )
    with write_tx(db) as tx:
        project_id = None if project_slug is None else str(get_project(tx, project_slug)["id"])
        label_id = new_id(PREFIXES["label"])
        try:
            tx.execute(
                "INSERT INTO labels (id, project_id, name, color, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (label_id, project_id, name, color, now_iso()),
            )
        except sqlite3.IntegrityError:
            raise ApiError("exists", "A label with this name already exists") from None
        row = tx.query_one("SELECT * FROM labels WHERE id = ?", (label_id,))
    assert row is not None
    return row


def resolve_labels(reader: Reader, project_id: str, label_ids: Iterable[str]) -> list[sqlite3.Row]:
    """The label rows for `label_ids`, each global or of `project_id`; else 400."""
    rows: list[sqlite3.Row] = []
    for label_id in dict.fromkeys(label_ids):
        row = reader.query_one("SELECT * FROM labels WHERE id = ?", (label_id,))
        if row is None or row["project_id"] not in (None, project_id):
            raise ApiError("validation_error", "Unknown label", {"labelId": label_id})
        rows.append(row)
    return rows


def ticket_label_rows(reader: Reader, ticket_id: str) -> list[sqlite3.Row]:
    return reader.query(
        "SELECT l.* FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"
        " WHERE tl.ticket_id = ? ORDER BY l.name, l.id",
        (ticket_id,),
    )


def set_awaiting_deploy(tx: Tx, ticket_id: str, actor_id: str) -> bool:
    """Put the global `awaiting-deploy` label (by id) on the ticket, with a `labels` history row;
    False when it already has it (CL-128: this is what "ready for deploy" is, on a ticket that is
    In progress)."""
    if tx.query_one(
        "SELECT 1 FROM ticket_labels WHERE ticket_id = ? AND label_id = ?",
        (ticket_id, AWAITING_DEPLOY_ID),
    ):
        return False
    before = sorted(r["name"] for r in ticket_label_rows(tx, ticket_id))
    tx.execute(
        "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, ?)",
        (ticket_id, AWAITING_DEPLOY_ID),
    )
    tx.add_history(ticket_id, actor_id, "labels", before, sorted([*before, AWAITING_DEPLOY_NAME]))
    return True


_DEPARTURES = frozenset(
    (edge.rule_key, edge.actions)
    for edge in EDGE_TABLE
    if edge.from_status == "in_progress" and edge.to_status != edge.from_status
)


@dataclass(frozen=True, slots=True)
class ReadyRemoval:
    """The checked caller's one ticket and actions. A move cannot borrow an explicit unmark."""

    ticket_id: str
    via: str  # unmark, publish or the exact transition rule key
    actions: tuple[str, ...]

    def supported(self) -> bool:
        if (
            type(self.via) is not str
            or type(self.actions) is not tuple
            or not self.actions
            or not all(type(action) is str for action in self.actions)
        ):
            return False
        if self.via == "unmark":
            return self.actions == READY
        if self.via == "publish":
            return self.actions == ("release.publish",)
        return (self.via, self.actions) in _DEPARTURES


def clear_awaiting_deploy(
    tx: Tx, ticket_id: str, actor_id: str, *, removal: ReadyRemoval | None = None
) -> bool:
    """Drop the global `awaiting-deploy` label (by id) from the ticket, with a `labels` history row;
    True when it was there. Called wherever a ticket leaves In progress."""
    if (
        tx.query_one(
            "SELECT 1 FROM ticket_labels WHERE ticket_id = ? AND label_id = ?",
            (ticket_id, AWAITING_DEPLOY_ID),
        )
        is None
    ):
        return False
    before = sorted(r["name"] for r in ticket_label_rows(tx, ticket_id))
    # Even an unsupported call needs its own empty scope. An outer scope cannot cover it.
    actions: tuple[str, ...] = ()
    entries: tuple[Entry, ...] = ()
    if (
        tx.write_journal_on
        and type(removal) is ReadyRemoval
        and type(removal.ticket_id) is str
        and removal.ticket_id == ticket_id
        and removal.supported()
    ):
        actions = removal.actions
        entries = (
            Entry(
                "ticket_labels",
                "delete",
                removal.ticket_id,
                key=AWAITING_DEPLOY_ID,
                actions=actions,
                required_actions=actions if len(actions) > 1 else None,
            ),
        )
    with authorize(tx, actions, entries):
        tx.execute(
            "DELETE FROM ticket_labels WHERE ticket_id = ? AND label_id = ?",
            (ticket_id, AWAITING_DEPLOY_ID),
        )
    tx.add_history(
        ticket_id, actor_id, "labels", before, [n for n in before if n != AWAITING_DEPLOY_NAME]
    )
    return True


# -- the label administration (CL-26 T45) --------------------------------------------------------
# An admin creates, renames, recolours and deletes labels, from a project's screen (its own labels
# only) or, for the global ones, from the global routes. Every write is one transaction with a
# compare-and-swap on `labels.revision`, an audit event (`label.created|updated|deleted`,
# `project_id` NULL for a global label, the label's id in the payload) and, for a project label,
# `require_active_project`.

LABEL_NAME_MAX = 40


def label_usage(reader: Reader, label_ids: Collection[str]) -> dict[str, int]:
    """Tickets carrying each label (archived tickets included: a delete would orphan them too)."""
    if not label_ids:
        return {}
    marks = ", ".join("?" for _ in label_ids)
    rows = reader.query(
        f"SELECT label_id, count(*) AS n FROM ticket_labels WHERE label_id IN ({marks})"  # noqa: S608
        " GROUP BY label_id",
        tuple(label_ids),
    )
    return {str(r["label_id"]): int(r["n"]) for r in rows}


def list_global_labels(reader: Reader) -> list[sqlite3.Row]:
    return reader.query("SELECT * FROM labels WHERE project_id IS NULL ORDER BY name, id")


def _clean_name(name: str) -> str:
    cleaned = strip_control(name).strip()
    if not 1 <= len(cleaned) <= LABEL_NAME_MAX:
        raise ApiError("validation_error", "Invalid label name", {"field": "name"})
    return cleaned


def _reserved(name: str) -> ApiError:
    return ApiError("label_reserved", "This label name is reserved", {"name": name})


def _scoped(tx: Tx, label_id: str, project_slug: str | None) -> tuple[sqlite3.Row, str | None]:
    """The label and its project id, when it belongs to the scope of the route: a project route only
    reaches that project's own labels and a global route only the global ones (404 otherwise)."""
    label = tx.query_one("SELECT * FROM labels WHERE id = ?", (label_id,))
    project_id: str | None = None
    if project_slug is not None:
        project = get_project(tx, project_slug)
        project_id = str(project["id"])
        if label is None or label["project_id"] != project_id:
            raise ApiError("not_found", "Label not found")
        require_active_project(tx, project_id)
    elif label is None or label["project_id"] is not None:
        raise ApiError("not_found", "Label not found")
    return label, project_id


@delegated_write("labels.create", "project_slug")
def create_label_admin(
    db: Database,
    bus: Bus | None,
    *,
    actor_id: str,
    name: str,
    color: str,
    project_slug: str | None = None,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """Create a project label (`project_slug`) or a global one. 409 `exists` (per scope, any case),
    (any case), 409 `label_reserved`, 409 `project_archived`."""
    clean = _clean_name(name)
    if is_reserved(clean):
        raise _reserved(clean)
    with write_tx(db, bus) as tx:
        project_id: str | None = None
        if project_slug is not None:
            project_id = str(get_project(tx, project_slug)["id"])
            require_active_project(tx, project_id)
        evidence = require_human_or_project_admin(
            tx, actor_id, project_id, owner_user_id=owner_user_id, authorization=authorization
        )
        label_id = new_id(PREFIXES["label"])
        try:
            tx.execute(
                "INSERT INTO labels (id, project_id, name, color, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (label_id, project_id, clean, color, now_iso()),
            )
        except sqlite3.IntegrityError:
            raise ApiError("exists", "A label with this name already exists") from None
        if project_id is not None:  # a label for all projects belongs to none
            role_asks.ask(tx, actor_id, "project.labels", project_id)
        delegations.emit(
            tx,
            "label.created",
            actor_id=actor_id,
            project_id=project_id,
            payload={
                **evidence,
                "labelId": label_id,
                "changed": ["name", "color"],
                "new": {"name": clean, "color": color},
            },
        )
        row = tx.query_one("SELECT * FROM labels WHERE id = ?", (label_id,))
    assert row is not None
    return row


@delegated_write("labels.patch", "label_id")
def update_label(
    db: Database,
    bus: Bus | None,
    *,
    actor_id: str,
    label_id: str,
    revision: int,
    name: str | None = None,
    color: str | None = None,
    project_slug: str | None = None,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> sqlite3.Row:
    """Rename and/or recolour; the id stays. Nothing to change is a no-op (no revision, no event).
    409 `version_conflict`, `exists`, and `label_reserved`: to a reserved name, and ANY change of an
    existing reserved label (the system reads it by name; it is not the admin's to edit)."""
    with write_tx(db, bus) as tx:
        label, project_id = _scoped(tx, label_id, project_slug)
        evidence = require_human_or_project_admin(
            tx, actor_id, project_id, owner_user_id=owner_user_id, authorization=authorization
        )
        if is_reserved(str(label["name"])):
            raise _reserved(str(label["name"]))
        if int(label["revision"]) != revision:
            raise revision_conflict("label", int(label["revision"]))
        sets: dict[str, Any] = {}
        if name is not None:
            clean = _clean_name(name)
            if clean != label["name"]:
                if is_reserved(clean):
                    raise _reserved(clean)
                sets["name"] = clean
        if color is not None and color != label["color"]:
            sets["color"] = color
        if not sets:
            return label
        assignments = ", ".join(f"{col} = ?" for col in sets)
        try:
            tx.execute(
                f"UPDATE labels SET {assignments}, revision = revision + 1 WHERE id = ?",  # noqa: S608
                (*sets.values(), label_id),
            )
        except sqlite3.IntegrityError:
            raise ApiError("exists", "A label with this name already exists") from None
        if project_id is not None:
            role_asks.ask(tx, actor_id, "project.labels", project_id, thing=label_id)
        delegations.emit(
            tx,
            "label.updated",
            actor_id=actor_id,
            project_id=project_id,
            payload={
                **evidence,
                "labelId": label_id,
                "changed": list(sets),
                "old": {k: label[k] for k in sets},
                "new": dict(sets),
            },
        )
        row = tx.query_one("SELECT * FROM labels WHERE id = ?", (label_id,))
    assert row is not None
    return row


@delegated_write("labels.delete", "label_id")
def delete_label(
    db: Database,
    bus: Bus | None,
    *,
    actor_id: str,
    label_id: str,
    revision: int,
    project_slug: str | None = None,
    owner_user_id: str | None = None,
    authorization: Any = None,
) -> None:
    """Delete an unused label. 409 `label_in_use {count}`, `label_reserved`, `version_conflict`."""
    with write_tx(db, bus) as tx:
        label, project_id = _scoped(tx, label_id, project_slug)
        evidence = require_human_or_project_admin(
            tx, actor_id, project_id, owner_user_id=owner_user_id, authorization=authorization
        )
        if int(label["revision"]) != revision:
            raise revision_conflict("label", int(label["revision"]))
        if is_reserved(str(label["name"])):
            raise _reserved(str(label["name"]))
        used = label_usage(tx, [label_id]).get(label_id, 0)
        if used:
            raise ApiError("label_in_use", "This label is on tickets", {"count": used})
        if project_id is not None:
            role_asks.ask(tx, actor_id, "project.labels", project_id, thing=label_id)
        tx.execute("DELETE FROM labels WHERE id = ?", (label_id,))
        request_ends.name_removed(tx, "label", project_id, str(label["name"]))
        delegations.emit(
            tx,
            "label.deleted",
            actor_id=actor_id,
            project_id=project_id,
            payload={
                **evidence,
                "labelId": label_id,
                "changed": ["name", "color"],
                "old": {"name": label["name"], "color": label["color"]},
            },
        )
