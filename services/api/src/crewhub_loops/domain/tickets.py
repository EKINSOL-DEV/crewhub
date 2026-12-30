"""Tickets: keys, lookup by `tk_` id or key, create, patch, list, quick-ask, waiting-on."""

import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Set
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, version_conflict
from crewhub_loops.auth.permission_transitions import INTAKE, actions_for_create
from crewhub_loops.contracts.common import STATUSES, HistoryField
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    lifecycle,
    project_access,
    role_asks,
    status_rules,
    subtasks,
    table_sort,
    ticket_kind,
)
from crewhub_loops.domain.common import (
    NOT_DELIVERED,
    CheckTyped,
    Reader,
    create_deliveries,
    decode_cursor,
    encode_cursor,
    is_project_lead,
    is_tutorial_project,
    judged_last,
    load_party,
    require_assignable,
    require_human_party_in_tutorial,
    require_party,
    snippet,
)
from crewhub_loops.domain.features import MILESTONES, require_feature
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID, resolve_labels, ticket_label_rows
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.routing import (
    extract_mention_handles,
    route_assignment,
    route_ticket_created,
)
from crewhub_loops.domain.ticket_write import TicketChange, change_ticket
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.domain.write_journal import Entry, authorize, names, note_unsupported
from crewhub_loops.ids import new_ticket_id, parse_ticket_ref
from crewhub_loops.timeutil import now_iso, to_iso

POSITION_GAP = 1024.0
# The subquery that keeps an archived project out of a list across projects.
ACTIVE_PROJECTS = "SELECT id FROM projects WHERE archived_at IS NULL"
TicketHook = Callable[[Tx, sqlite3.Row], None]
CreationRoad = Literal[
    "intake.admit", "release.draft", "milestone.members", "tutorial", "feature_seed"
]
FEATURE_SEED_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,79}$"

_SIMPLE_FIELDS: dict[str, HistoryField] = {"title": "title", "kind": "kind", "priority": "priority"}
_PRINCIPAL_FIELDS: dict[str, HistoryField] = {
    "assignee_id": "assignee",
    "waiting_on_id": "waiting_on",
}


def _doc_of(body_json: str | None) -> object:
    try:
        parsed = json.loads(body_json) if body_json else None
    except ValueError:
        return None
    return parsed.get("doc") if isinstance(parsed, dict) else None


def _handles(text: str, body: object) -> list[str]:
    doc = body.get("doc") if isinstance(body, dict) else body
    return extract_mention_handles(text, doc)


def get_ticket(reader: Reader, ref: str) -> sqlite3.Row:
    """Lookup by global `tk_…` id or by display key (`AP-12`, case-insensitive); else 404."""
    parsed = parse_ticket_ref(ref)
    if parsed is None:
        raise ApiError("not_found", "Ticket not found")
    column = "id" if parsed[0] == "id" else "key"
    row = reader.query_one(f"SELECT * FROM tickets WHERE {column} = ?", (parsed[1],))  # noqa: S608
    if row is None:
        raise ApiError("not_found", "Ticket not found")
    return row


def require_active(ticket: sqlite3.Row) -> None:
    """An archived ticket takes no action that would wake a lane: move, assignee, waiting-on,
    progress. Comments and edits of title, labels, priority, kind and body stay open."""
    if ticket["archived_at"] is not None:
        raise ApiError("ticket_archived", "This ticket is archived")


def require_human_for_done(reader: Reader, actor_id: str, status: str) -> None:
    """Only a person sets Done (also by creating a ticket there). No exception for any agent."""
    if status != "done":
        return
    actor = load_party(reader, actor_id)
    if actor is not None and actor.kind == "agent":
        raise ApiError("human_only_done", "Only a person can set a ticket to Done")


def plain_doc(text: str) -> dict[str, Any]:
    """A minimal `ticket`-profile body envelope with one paragraph per non-empty line."""
    paragraphs = [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]}
        for line in text.splitlines()
        if line.strip()
    ] or [{"type": "paragraph"}]
    return {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": paragraphs}}


def _check_title(title: str) -> None:
    if not 1 <= len(title) <= 200:
        raise ApiError("validation_error", "Title must be 1-200 characters", {"field": "title"})


def top_position(
    reader: Reader, project_id: str, status: str, parent_id: str | None = None
) -> float:
    """The position above a column's top; a subtask is ordered among its parent's (`parent_id`)."""
    if parent_id is None:
        row = reader.query_one(
            "SELECT min(position) AS lo FROM tickets WHERE project_id = ? AND status = ?"
            " AND archived_at IS NULL",
            (project_id, status),
        )
    else:
        row = reader.query_one(
            "SELECT min(position) AS lo FROM tickets WHERE project_id = ? AND status = ?"
            " AND archived_at IS NULL AND parent_id = ?",
            (project_id, status, parent_id),
        )
    return 0.0 if row is None or row["lo"] is None else float(row["lo"]) - POSITION_GAP


def template_version_of(tx: Tx, name: str) -> int:
    """The version of a LIVE ticket template, or 400: a name that is not found (or is archived)
    is never trusted and never recorded."""
    row = tx.query_one("SELECT version, archived_at FROM ticket_templates WHERE name = ?", (name,))
    if row is None or row["archived_at"] is not None:
        raise ApiError(
            "validation_error", "No such ticket template", {"field": "template", "name": name}
        )
    return int(row["version"])


@dataclass(frozen=True, slots=True)
class _Creation:
    """Facts already checked by the writer that distinguish the creation routes."""

    actor_id: str
    status: str
    road: CreationRoad | None
    kind: str
    assignee: str | None
    routed: bool
    quick: bool
    subtask: bool
    held: bool
    overrides: bool
    seed_id: str | None
    has_extra: bool
    has_template: bool
    has_wait: bool

    @property
    def has_template_or_wait(self) -> bool:
        return self.has_template or self.has_wait

    def system_seed(self, actor: str | None) -> bool:
        return (
            actor == "system"
            and self.actor_id == "system"
            and self.seed_id is not None
            and self.routed
            and self.assignee is None
            and not (
                self.quick
                or self.held
                or self.subtask
                or self.overrides
                or self.has_template_or_wait
            )
        )

    def feature_seed(self, actor: str | None) -> bool:
        return (
            self.road == "feature_seed"
            and self.system_seed(actor)
            and not self.has_extra
            and self.status in STATUSES
            and isinstance(self.seed_id, str)
            and re.fullmatch(FEATURE_SEED_PATTERN, self.seed_id) is not None
        )

    def base_action(
        self, actor: str | None, project: sqlite3.Row, labels: list[sqlite3.Row]
    ) -> str | None:
        """A conflicting combination of routes has no action, regardless of precedence."""
        if actor not in ("user", "agent") or self.seed_id is not None:
            return None
        if self.road is None and not self.quick:
            return "ticket.create_done" if self.status == "done" else "ticket.create"
        if self.subtask or self.overrides or self.has_template_or_wait:
            return None
        if self.road == "intake.admit":
            return (
                "intake.admit"
                if (
                    actor == "user"
                    and self.status in ("backlog", "planned")
                    and self.kind == "task"
                    and self.routed
                    and not self.held
                    and self.assignee is None
                    and not (self.quick or self.has_extra or labels)
                    and INTAKE.get(f"admit_{self.status}") == ("intake.admit",)
                )
                else None
            )
        if self.road == "milestone.members":
            # Held creation has already checked Backlog and the organiser's standing.
            valid = self.held and not self.quick and self.assignee is None
            return "milestone.members" if valid else None
        if actor != "user" or self.assignee != project["lead_id"] or self.held:
            return None
        if self.quick:
            valid = (
                self.road is None
                and self.status == "backlog"
                and self.kind == "question"
                and self.routed
                and not labels
            )
            return "ticket.quick_ask" if valid else None
        if (
            self.road == "release.draft"
            and self.status == "in_progress"
            and self.kind == "task"
            and not self.routed
            and len(labels) == 1
            and labels[0]["project_id"] is None
            and labels[0]["name"] == "release"
        ):
            return "release.draft"
        return None

    def actions(self, base: str | None) -> tuple[str, ...]:
        """Check the complete status mapping against the expected creation and transition."""
        if base is None:
            return ()
        if self.road is not None or self.quick:
            return (base,)
        expected: tuple[str, ...] = (base,)
        if self.status == "planned":
            expected += ("ticket.move_plan",)
        elif self.status in ("in_progress", "review"):
            expected += ("ticket.move_work",)
        try:
            actions = actions_for_create(self.status)
        except KeyError:
            actions = ()
        if actions != expected:
            note_unsupported("ticket creation")
            return ()
        if self.subtask:
            actions += ("ticket.subtask",)
        if self.held:
            actions += ("milestone.members",)
        if self.overrides:
            actions += ("ticket.create_override_rules",)
        return actions


def _ticket_actor_kind(tx: Tx, actor_id: str) -> str | None:
    """Every system principal, including legacy imports, is outside the user routes."""

    def kind() -> str | None:
        row = tx.query_one("SELECT kind FROM principals WHERE id = ?", (actor_id,))
        return None if row is None else str(row["kind"])

    return names(tx, "ticket actor", kind, None)


def _tutorial_label_ids(tx: Tx) -> set[str]:
    # Migration 040 inserts these global labels even without explicit labels. Existing
    # installations can have different IDs from the defaults in migrations 017 and 040.
    def ids() -> set[str]:
        rows = tx.query(
            "SELECT id FROM labels WHERE project_id IS NULL"
            " AND lower(name) IN ('smoke', 'tutorial')"
        )
        return {str(row["id"]) for row in rows}

    return names(tx, "tutorial labels", ids, set())


def _feature_seed_effects(
    ticket_id: str, status: str, labels: list[sqlite3.Row]
) -> tuple[tuple[str, ...], tuple[Entry, ...]]:
    """Record the importer's own effects without claiming a person's creation or Ready rights."""
    seed = ("seed_feature",)
    ready = (*seed, "seed_feature_ready")
    entries = [Entry("tickets", "insert", ticket_id, value=status, required_actions=seed)]
    keys = {str(label["id"]) for label in labels}
    for key in sorted(keys):
        required = ready if key == AWAITING_DEPLOY_ID else seed
        entries.append(
            Entry("ticket_labels", "insert", ticket_id, key=key, required_actions=required)
        )
    return (ready if AWAITING_DEPLOY_ID in keys else seed), tuple(entries)


def _creation_effects(
    tx: Tx,
    ticket_id: str,
    project: sqlite3.Row,
    labels: list[sqlite3.Row],
    creation: _Creation,
) -> tuple[tuple[str, ...], tuple[Entry, ...], bool]:
    """One new ticket in its initial status and only its resolved label keys. The tutorial
    setup route is own state. A system seed outside that route has no human action to borrow."""
    if not tx.write_journal_on:
        return (), (), False
    tutorial = is_tutorial_project(project)
    actor = _ticket_actor_kind(tx, creation.actor_id)
    if not tutorial and creation.feature_seed(actor):
        seed_actions, seed_entries = _feature_seed_effects(ticket_id, creation.status, labels)
        return seed_actions, seed_entries, False
    own = tutorial and not labels and creation.road == "tutorial" and creation.system_seed(actor)
    base = creation.base_action(actor, project, labels)
    actions = creation.actions(base)
    # Entry.actions matches any one action. A move, override or label alone never covers a ticket.
    needed: tuple[str, ...] | None = None if own else ()
    if base is not None and actions:
        needed = (base,)
    if base is not None and actions and creation.has_wait and creation.status != "done":
        actions += ("ticket.set_wait",)
    # A compound insert needs every action on the ticket itself. Ready belongs to
    # a separate label row and is added to the scope only after this entry is built.
    required = actions if len(actions) > 1 else None
    entries = [
        Entry(
            "tickets",
            "insert",
            ticket_id,
            value=creation.status,
            actions=needed,
            required_actions=required,
        )
    ]
    keys = {str(label["id"]) for label in labels}
    if tutorial:
        keys.update(_tutorial_label_ids(tx))
    for key in sorted(keys):
        label_actions = needed
        if key == AWAITING_DEPLOY_ID and actions:
            label_actions = ("ticket.mark_ready",)
            actions += label_actions
        entries.append(Entry("ticket_labels", "insert", ticket_id, key=key, actions=label_actions))
    return actions, tuple(entries), own


def create_ticket_in_tx(
    tx: Tx,
    *,
    actor_id: str,
    project: str,
    title: str,
    body: dict[str, Any] | None = None,
    body_text: str = "",
    kind: str = "task",
    priority: str = "normal",
    assignee_id: str | None = None,
    waiting_on_id: str | None = None,
    label_ids: Iterable[str] = (),
    status: str = "backlog",
    seed_id: str | None = None,
    quick_ask: bool = False,
    route: bool = True,
    creation_road: CreationRoad | None = None,
    intake_request: str | None = None,
    extra: TicketHook | None = None,
    milestone_id: str | None = None,
    held: bool | None = None,
    parent: str | None = None,
    rule_overrides: Mapping[str, Any] | None = None,
    template: str | None = None,
) -> sqlite3.Row:
    """Create a ticket at the top of its column inside the caller's transaction.

    `template` (CL-373 a) is the create route's alone: the NAME of the ticket template the body was
    started from. It must be a live template (else 400 `validation_error` on `template`, nothing is
    created); its name and CURRENT version are remembered in `ticket_template_use`. A ticket made
    without one writes no row. No other caller passes it.

    `rule_overrides` (CL-115) is the create route's alone, and only a person's: the rules for this
    ticket (`domain/rules.py` refuses a non-person in this transaction). No other caller passes it.

    `parent` (a ticket key or id) makes it a subtask (CL-111): one level deep, in the parent's
    project, key `<parent key>.<n>`, no milestone; see `domain/subtasks.py`.

    `milestone_id` + `held=True` prepares it under a milestone (M2b): Backlog, no delivery, held
    until a person releases it.

    Intake consumes the verified reservation from the terminal decision in this transaction.
    New root tickets otherwise use `projects.next_number`. `route=False` writes no deliveries
    (the caller adds its own, e.g. a release's carrier ticket). `extra` runs with the new row (link
    creation, attachment binding). Rows, history and the `ticket.created` event are those of
    `create_ticket`. A caller that raises rolls all of them back with its own writes.
    `creation_road` identifies a dedicated caller for the journal independently of routing.
    """
    _check_title(title)
    template_version = None if template is None else template_version_of(tx, template)
    require_human_for_done(tx, actor_id, status)
    project_row = get_project(tx, project)
    require_active_project(tx, str(project_row["id"]))
    require_assignable(tx, assignee_id, "assigneeId")
    require_assignable(tx, waiting_on_id, "waitingOnId")
    require_human_party_in_tutorial(tx, project_row, assignee_id, "assigneeId")
    require_human_party_in_tutorial(tx, project_row, waiting_on_id, "waitingOnId")
    labels = resolve_labels(tx, str(project_row["id"]), label_ids)
    parent_row: sqlite3.Row | None = None
    if parent is not None:
        parent_row = get_ticket(tx, parent)
        subtasks.check_parent(
            tx, parent_row, str(project_row["id"]), milestone_id=milestone_id, held=held
        )
        subtasks.require_may_manage(tx, actor_id, parent_row)
        subtasks.require_assignee_in_project(tx, assignee_id, str(project_row["id"]))
        subtasks.require_within_limits(tx, parent_row, actor_id, status)
    held_under = None
    if milestone_id is not None or held:
        from crewhub_loops.domain import (
            milestone_members as members,  # noqa: PLC0415 - import cycle
        )

        held_under = members.check_held_creation(
            tx, actor_id, project_row, milestone_id, held, status
        )
        route = False  # a held ticket wakes nobody: no delivery from its creation
    creation = _Creation(
        actor_id=actor_id,
        status=status,
        road=creation_road,
        kind=kind,
        assignee=assignee_id,
        routed=route,
        quick=quick_ask,
        subtask=parent_row is not None,
        held=held_under is not None,
        overrides=bool(rule_overrides),
        seed_id=seed_id,
        has_extra=extra is not None or milestone_id is not None or held is not None,
        has_template=template is not None,
        has_wait=waiting_on_id is not None,
    )
    sub_number: int | None = None
    admitted_id = None
    if intake_request is not None or creation_road == "intake.admit":
        from crewhub_loops.domain import intake_store

        project_id = str(project_row["id"])
        if (
            intake_request is None
            or creation_road != "intake.admit"
            or priority != "normal"
            or creation.base_action(_ticket_actor_kind(tx, actor_id), project_row, labels)
            != "intake.admit"
        ):
            raise ApiError("conflict", "Invalid Intake admission")
        reserved = intake_store.reserved_number(tx, project_id, intake_request)
        events = intake_store.history(tx, project_id, intake_request)
        if (
            reserved is None
            or not events
            or events[0].kind != "submit"
            or events[0].payload.get("title") != title
            or events[0].payload.get("body") != body_text
            or body != plain_doc(body_text)
            or events[-1].kind != "accept"
            or events[-1].actor_id != actor_id
            or events[-1].payload.get("destination") != status
            or any(e.kind in intake_store.ENDINGS for e in events[:-1])
            or not isinstance(events[-1].payload.get("ticket_id"), str)
        ):
            raise ApiError("conflict", "Missing or stale Intake admission")
        admitted_id = str(events[-1].payload["ticket_id"])
        number = reserved
        key = f"{project_row['key']}-{number}"
    elif (
        parent_row is not None
    ):  # a subtask: the parent's key and a counter, a negative internal number
        sub_number = subtasks.next_sub_number(tx, str(parent_row["id"]))
        number = subtasks.subtask_number(parent_row, sub_number)
        key = subtasks.subtask_key(parent_row, sub_number)
    else:
        number = int(project_row["next_number"])
        key = f"{project_row['key']}-{number}"
        tx.execute(
            "UPDATE projects SET next_number = ? WHERE id = ?", (number + 1, project_row["id"])
        )
    ticket_id = admitted_id if admitted_id is not None else new_ticket_id()
    now = now_iso()
    db_kind, grill = ticket_kind.to_db(kind)  # a grill is stored as a `question` with grill = 1
    # a plain ticket leaves the two subtask columns out (NULL): it works before migration 042 too
    subtask_columns = "" if parent_row is None else ", parent_id, sub_number"
    subtask_marks = "" if parent_row is None else ", ?, ?"
    actions, entries, own = _creation_effects(tx, ticket_id, project_row, labels, creation)
    with authorize(tx, actions, entries, own_state=own):
        tx.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, body_json, body_text, kind,"  # noqa: S608
            " status, priority, assignee_id, waiting_on_id, position, seed_id, created_by,"
            " created_at, updated_at, status_changed_at, closed_at, milestone_id, held_at, grill"
            f"{subtask_columns})"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?"
            f"{subtask_marks})",
            (
                ticket_id,
                key,
                project_row["id"],
                number,
                title,
                None if body is None else dumps(body),
                body_text,
                db_kind,
                status,
                priority,
                assignee_id,
                None if status == "done" else waiting_on_id,  # Done waits on nobody (CL-28)
                top_position(
                    tx,
                    str(project_row["id"]),
                    status,
                    None if parent_row is None else str(parent_row["id"]),
                ),
                seed_id,
                actor_id,
                now,
                now,
                now,
                now if status == "done" else None,
                None if held_under is None else held_under["id"],
                None if held_under is None else now,
                grill,
                *(() if parent_row is None else (parent_row["id"], sub_number)),
            ),
        )
        for label in labels:
            tx.execute(
                "INSERT OR IGNORE INTO ticket_labels (ticket_id, label_id) VALUES (?, ?)",
                (ticket_id, label["id"]),
            )
    if template is not None:
        tx.execute(
            "INSERT INTO ticket_template_use (ticket_id, template_name, template_version,"
            " made_by, made_at) VALUES (?, ?, ?, ?, ?)",
            (ticket_id, template, template_version, actor_id, now),
        )
    if rule_overrides:
        from crewhub_loops.domain import rules  # noqa: PLC0415 - rules reads tickets

        rules.set_overrides_on_new_ticket(tx, actor_id, ticket_id, rule_overrides)
    seq = tx.emit(
        "ticket.created",
        actor_id=actor_id,
        ticket_id=ticket_id,
        payload={
            "kind": kind,
            "status": status,
            "assigneeId": assignee_id,
            **({} if parent_row is None else {"parentKey": parent_row["key"]}),
        },
    )
    if held_under is not None:
        members.record_creation(tx, ticket_id, actor_id, held_under)
    if parent_row is not None:
        subtasks.note_change(tx, actor_id, str(parent_row["id"]), key, "created", new=title)
    if route:
        routes = route_ticket_created(
            actor=require_party(tx, actor_id),
            assignee=load_party(tx, assignee_id),
            lead=load_party(tx, str(project_row["lead_id"])),
            quick_ask=quick_ask,
        )
        create_deliveries(tx, seq, ticket_id, routes)
    row = get_ticket(tx, ticket_id)
    if extra is not None:
        extra(tx, row)
    return row


def create_ticket(
    db: Database,
    bus: Bus | None,
    *,
    actor_id: str,
    project: str,
    title: str,
    body: dict[str, Any] | None = None,
    body_text: str = "",
    kind: str = "task",
    priority: str = "normal",
    assignee_id: str | None = None,
    waiting_on_id: str | None = None,
    label_ids: Iterable[str] = (),
    deploy_unavailable: lifecycle.Blocked = False,
    status: str = "backlog",
    seed_id: str | None = None,
    quick_ask: bool = False,
    extra: TicketHook | None = None,
    milestone_id: str | None = None,
    held: bool | None = None,
    parent: str | None = None,
    rule_overrides: Mapping[str, Any] | None = None,
    template: str | None = None,
    check_typed: CheckTyped | None = None,
) -> sqlite3.Row:
    """Create a ticket in its own transaction and route it (`new_ticket` / `quick_ask`).

    `check_typed` (CL-624 step 3): only a route that takes TYPED text passes it, an automatic
    writer never. It runs LAST in this transaction (`judged_last`): every answer of today comes
    first, and a refusal rolls the whole transaction back."""
    with write_tx(db, bus) as tx, judged_last(check_typed):
        ticket = create_ticket_in_tx(
            tx,
            actor_id=actor_id,
            project=project,
            title=title,
            body=body,
            body_text=body_text,
            kind=kind,
            priority=priority,
            assignee_id=assignee_id,
            waiting_on_id=waiting_on_id,
            label_ids=label_ids,
            status=status,
            seed_id=seed_id,
            quick_ask=quick_ask,
            extra=extra,
            milestone_id=milestone_id,
            held=held,
            parent=parent,
            rule_overrides=rule_overrides,
            template=template,
        )
        status_rules.require_create(tx, actor_id, ticket)
        _ask_create(tx, actor_id, ticket, quick_ask=quick_ask, overrides=bool(rule_overrides))
        note_ready_at_creation(tx, actor_id, ticket, label_ids, deploy_unavailable)
        role_asks.note_new_wait(tx, actor_id, ticket)
        if milestone_id is not None:  # last, and nothing is committed yet
            lifecycle.require_started(db, "milestones")
        return ticket


def note_ready_at_creation(
    tx: Tx,
    actor_id: str,
    ticket: sqlite3.Row,
    label_ids: Iterable[str],
    deploy_unavailable: lifecycle.Blocked,
) -> None:
    """A new ticket that starts with the Ready for Deploy label: counted apart, and it waits while
    Deploy is paused. After the roles: who may not make it hears that."""
    if label_ids and any(
        r["id"] == AWAITING_DEPLOY_ID for r in ticket_label_rows(tx, str(ticket["id"]))
    ):
        lifecycle.require_available("deploy", deploy_unavailable)
        role_asks.note_ready_label(tx, actor_id, str(ticket["project_id"]), on=True)


def _ask_create(
    tx: Tx, actor_id: str, ticket: sqlite3.Row, *, quick_ask: bool, overrides: bool
) -> None:
    """The roles, for a ticket that somebody makes (`_Creation.actions` names the same actions).
    Making it in another column than Backlog is the project's status rule, not asked here."""
    project_id = str(ticket["project_id"])
    if quick_ask:
        role_asks.ask(tx, actor_id, "ticket.quick_ask", project_id)
        return
    if ticket["status"] == "done":
        role_asks.ask(tx, actor_id, "ticket.create_done", project_id)
    else:
        role_asks.ask(tx, actor_id, "ticket.create", project_id)
    if ticket["parent_id"] is not None:
        role_asks.ask(tx, actor_id, "ticket.subtask", project_id)
    if ticket["held_at"] is not None:
        role_asks.ask(tx, actor_id, "milestone.members", project_id)
    if overrides:
        role_asks.ask(tx, actor_id, "ticket.create_override_rules", project_id)


def _ask_update(
    tx: Tx,
    actor_id: str,
    ticket: sqlite3.Row,
    changed: Set[str],
    *,
    claimed: bool,
    emptied: Set[str] = frozenset(),
) -> None:
    """The roles, for the fields that really change (`_patch_effects` names the same actions). The
    lead that takes an unassigned ticket by setting a wait assigns nothing. `emptied`: the fields
    that hold nothing after this. Taking somebody off a ticket, or a ticket out of its milestone,
    is never held back by the check of a plugin."""
    project_id, on = str(ticket["project_id"]), ("ticket", str(ticket["id"]))
    if changed & {"title", "body"}:
        role_asks.ask(tx, actor_id, "ticket.edit_text", project_id, on=on)
    if changed & {"kind", "priority", "labels"}:
        role_asks.ask(tx, actor_id, "ticket.set_fields", project_id, on=on)
    if "assignee_id" in changed and not claimed:
        off = "assignee_id" in emptied
        role_asks.ask(tx, actor_id, "ticket.assign", project_id, on=on, takes_back=off)
        if subtasks.is_subtask(ticket):
            role_asks.ask(tx, actor_id, "ticket.subtask", project_id, on=on, takes_back=off)
    if "waiting_on_id" in changed:
        role_asks.ask(tx, actor_id, "ticket.set_wait", project_id, on=on)
    if "milestone_id" in changed:
        off = "milestone_id" in emptied
        role_asks.ask(tx, actor_id, "ticket.milestone", project_id, takes_back=off)
    if "held_at" in changed:
        role_asks.ask(tx, actor_id, "ticket.release_held", project_id)


def require_may_edit_text(tx: Tx, ticket: sqlite3.Row, actor_id: str) -> None:
    """CL-319 (the coordinator, 10/10): who may change a ticket's DESCRIPTION or TITLE.

    People: as before, every signed-in person (the route is `require_user`; no role is asked, so
    a member who is not an admin may too). A system write has the actor `system` (not an agent) and
    never meets this. An AGENT key: the ticket's creator, its assignee, the project's lead, or an
    operator (the flag `agents.is_operator`, never a name). Anyone else is refused in a sentence
    that says who may. The other fields of the same PATCH keep their own rules."""
    agent = tx.query_one(
        "SELECT a.is_operator FROM agents a JOIN principals p ON p.id = a.principal_id"
        " WHERE a.principal_id = ? AND p.kind = 'agent'",
        (actor_id,),
    )
    if agent is None:  # a person or the system
        return
    if (
        bool(agent["is_operator"])
        or ticket["created_by"] == actor_id
        or ticket["assignee_id"] == actor_id
        or is_project_lead(tx, ticket, actor_id)
    ):
        return
    raise ApiError(
        "forbidden",
        "Only the ticket's creator, its assignee, the project's lead or an operator may change"
        " its description or title: write a comment instead",
        {"field": "body"},
        status=403,
    )


def _write_labels(
    tx: Tx, ticket_id: str, wanted: list[str], *, known_patch: bool
) -> tuple[str, ...]:
    """CL-853 S4 (§2.7 item 1, case 3): the label set changes by DIFFERENCE, so an unchanged row
    (the Ready for Deploy label of a ticket whose ordinary labels are edited) is never written, and
    the journal shows only what changed. Adding or removing Ready itself is `ticket.mark_ready`'s
    change, any other label `ticket.set_fields`'s."""
    have = {
        str(r["label_id"])
        for r in tx.query("SELECT label_id FROM ticket_labels WHERE ticket_id = ?", (ticket_id,))
    }
    want = set(wanted)

    def entry(operation: str, label_id: str) -> Entry:
        needed = "ticket.mark_ready" if label_id == AWAITING_DEPLOY_ID else "ticket.set_fields"
        return Entry("ticket_labels", operation, ticket_id, key=label_id, actions=(needed,))

    entries = [entry("delete", i) for i in sorted(have - want)]
    entries += [entry("insert", i) for i in sorted(want - have)]
    actions = tuple(sorted({a for e in entries for a in (e.actions or ())}))
    with authorize(tx, actions if known_patch else (), tuple(entries)):
        for label_id in sorted(have - want):
            tx.execute(
                "DELETE FROM ticket_labels WHERE ticket_id = ? AND label_id = ?",
                (ticket_id, label_id),
            )
        for label_id in sorted(want - have):
            tx.execute(
                "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, ?)",
                (ticket_id, label_id),
            )
    return actions


_PATCH_FIELDS = {
    "title": ("text", "ticket.edit_text"),
    "body_json": ("text", "ticket.edit_text"),
    "body_text": ("text", "ticket.edit_text"),
    "kind": ("fields", "ticket.set_fields"),
    "grill": ("fields", "ticket.set_fields"),
    "priority": ("fields", "ticket.set_fields"),
    "waiting_on_id": ("wait", "ticket.set_wait"),
    "milestone_id": ("structure", "ticket.milestone"),
    "held_at": ("structure", "ticket.release_held"),
}
_KEPT = frozenset({"parked_kept_at", "parked_kept_for"})
_CLEARED = _KEPT | {"parked_until", "parked_reason", "parked_by", "parked_at"}


@dataclass(frozen=True)
class _Patch:
    """Only fields that actually change. Labels are written separately, before the version."""

    actions: tuple[str, ...]
    groups: frozenset[str]


def _store_patch(
    tx: Tx,
    ticket: sqlite3.Row,
    sets: Mapping[str, Any],
    patch: _Patch | None,
    *,
    actor_id: str,
    claimed: bool,
) -> None:
    """The one statement of `update_ticket`. It always says which actions it needs and what it
    writes. With a combination nobody knows it names no action, and the journal shows it; while the
    roles are on it is refused, but for what crewhub writes itself. That does not hang on the
    journal: without one no patch is made, and an ordinary change still goes through."""
    if (
        patch is None
        and _ticket_actor_kind(tx, actor_id) != "system"  # one that cannot be looked up is refused
        and project_access.position_for(tx, actor_id) == "on"
        and _known_patch(tx, ticket, actor_id, sets, claimed=claimed) is None
    ):
        # a fault of crewhub itself, so it answers and logs like one; names of columns, no values
        raise RuntimeError(f"no known right for this change of a ticket: {', '.join(sorted(sets))}")
    actions = patch.actions if patch is not None else ()
    entry = Entry(
        "tickets",
        "update",
        str(ticket["id"]),
        columns=patch.groups if patch is not None else frozenset(),
        value=str(ticket["status"]),
        required_actions=actions,
    )
    assignments = ", ".join(f"{col} = ?" for col in sets)
    with authorize(tx, actions, (entry,)):
        tx.execute(
            f"UPDATE tickets SET {assignments} WHERE id = ?",  # noqa: S608
            (*sets.values(), ticket["id"]),
        )


def _patch_effects(
    tx: Tx, ticket: sqlite3.Row, actor_id: str, sets: Mapping[str, Any], *, claimed: bool
) -> _Patch | None:
    """For the journal: an unknown combination leaves both statements uncovered."""
    if not tx.write_journal_on:
        return None
    return _known_patch(tx, ticket, actor_id, sets, claimed=claimed)


def _known_patch(
    tx: Tx, ticket: sqlite3.Row, actor_id: str, sets: Mapping[str, Any], *, claimed: bool
) -> _Patch | None:
    """One statement can write the text and the fields together. Determine every required action
    from the final SQL columns first. None: a combination nobody knows."""
    actor = _ticket_actor_kind(tx, actor_id)
    if actor not in ("user", "agent"):
        return None
    if ("body_json" in sets) != ("body_text" in sets) or ("kind" in sets) != ("grill" in sets):
        return None
    if "held_at" in sets and (sets["held_at"] is not None or actor != "user"):
        return None
    actions, groups = set(), set()
    for name in sets.keys() & _PATCH_FIELDS.keys():
        group, action = _PATCH_FIELDS[name]
        groups.add(group)
        actions.add(action)
    extra = sets.keys() - _PATCH_FIELDS.keys()
    if "assignee_id" in extra:
        extra.remove("assignee_id")
        groups.add("assign")
        assignee = sets["assignee_id"]
        if claimed:
            # The lead taking an unassigned ticket on setting a wait is part of that wait.
            if (
                sets.get("waiting_on_id") is None
                or assignee != actor_id
                or ticket["assignee_id"] is not None
            ):
                return None
        else:
            actions.add("ticket.assign")
            if subtasks.is_subtask(ticket):
                actions.add("ticket.subtask")
        to_parker = assignee is not None and assignee == ticket["parked_by"]
        if extra:
            if ticket["parked_until"] is None:
                return None
            if to_parker:
                if extra != _CLEARED or any(sets[k] is not None for k in extra):
                    return None
            elif (
                extra != _KEPT
                or sets["parked_kept_for"] != assignee
                or sets["parked_kept_at"] is None
            ):
                return None
            groups.add("park")
        elif to_parker and ticket["parked_until"] is not None:
            # Migration 050 clears even an expired park on return to its parker.
            groups.add("park")
    elif extra or claimed:
        return None
    return _Patch(tuple(sorted(actions)), frozenset(groups))


def update_ticket(
    db: Database,
    bus: Bus | None,
    ref: str,
    *,
    actor_id: str,
    version: int,
    changes: Mapping[str, Any],
    deploy_unavailable: lifecycle.Blocked = False,
    before: TicketHook | None = None,
    extra: TicketHook | None = None,
    check_typed: CheckTyped | None = None,
) -> sqlite3.Row:
    """Apply the fields present in `changes` (absent = untouched, `None` = clear where nullable).

    Keys: `title`, `kind`, `priority`, `assignee_id`, `waiting_on_id`, `labels` (label ids,
    replaces the set), `body` + `body_text`, and (M2b) `milestone_id` (a milestone attaches or
    transfers, `None` clears) and `held` (`False` releases a prepared ticket: a person's action).
    A stale `version` is 409; nothing changed = no write. Every changed field gets a history row;
    an assignee that becomes an agent gets an `assigned` delivery, unless the ticket is held: a
    held ticket wakes nobody.

    `before` sees the ticket with the description that is about to be replaced (CL-966).

    `check_typed` (CL-624 step 3): only a route that takes TYPED text passes it, an automatic
    writer never. It runs LAST in this transaction (`judged_last`): every answer of today comes
    first, and a refusal rolls the whole transaction back. Only the fields SENT are judged (the
    route builds it from them): a move or an assign judges nothing; a sent field equal to the
    stored one is judged, also on the "nothing changed" return."""
    if changes.get("title") is not None:
        _check_title(str(changes["title"]))
    with write_tx(db, bus) as tx, judged_last(check_typed):
        ticket = get_ticket(tx, ref)
        require_active_project(tx, str(ticket["project_id"]))
        if int(ticket["version"]) != version:
            raise version_conflict(int(ticket["version"]))
        ticket_id = str(ticket["id"])
        if (changes.get("title") is not None and changes["title"] != ticket["title"]) or (
            "body" in changes
            and (None if changes["body"] is None else dumps(changes["body"])) != ticket["body_json"]
        ):
            require_may_edit_text(tx, ticket, actor_id)  # a change of the text, by an agent
        if any(name in changes and changes[name] != ticket[name] for name in _PRINCIPAL_FIELDS):
            require_active(ticket)  # both wake a lane
        sets: dict[str, Any] = {}
        put_on_record = False  # an agent put a person-wait on the ticket: its asker is recorded
        asker_intent = None
        history: list[tuple[HistoryField, Any, Any]] = []

        for name, history_field in _SIMPLE_FIELDS.items():
            current = ticket_kind.shown(ticket) if name == "kind" else ticket[name]
            if name in changes and changes[name] is not None and changes[name] != current:
                if name == "kind":  # the API's kind, mapped to its two columns
                    sets["kind"], sets["grill"] = ticket_kind.to_db(changes[name])
                else:
                    sets[name] = changes[name]
                history.append((history_field, current, changes[name]))
        for name, history_field in _PRINCIPAL_FIELDS.items():
            if name in changes and changes[name] != ticket[name]:
                if (
                    name == "waiting_on_id"
                    and changes[name] is not None
                    and ticket["status"] == "done"
                ):
                    raise ApiError(
                        "waiting_on_done",
                        "A ticket in Done waits on nobody",
                        {"field": "waitingOnId"},
                    )
                require_assignable(tx, changes[name], name)
                if name == "waiting_on_id":  # an agent's change of a wait follows `waits` (CL-134)
                    from crewhub_loops.domain import waits  # noqa: PLC0415 - import cycle

                    target = changes[name]
                    put_on_record = waits.check_agent_wait_change(tx, actor_id, ticket, target)
                    if tx.write_journal_on and put_on_record:
                        asker_intent = waits.AskerIntent(
                            ticket_id, actor_id, target, "ticket.set_wait"
                        )
                if name == "assignee_id" and subtasks.is_subtask(ticket):
                    # assigning a subtask is as restricted as creating one (CL-111)
                    parent_row = tx.query_one(
                        "SELECT * FROM tickets WHERE id = ?", (ticket["parent_id"],)
                    )
                    if parent_row is not None:
                        subtasks.require_may_manage(tx, actor_id, parent_row)
                    subtasks.require_assignee_in_project(
                        tx, changes[name], str(ticket["project_id"])
                    )
                require_human_party_in_tutorial(
                    tx,
                    tx.query_one("SELECT * FROM projects WHERE id = ?", (ticket["project_id"],)),  # type: ignore[arg-type]
                    changes[name],
                    name,
                )
                sets[name] = changes[name]
                history.append((history_field, ticket[name], changes[name]))
        new_mentions: list[str] = []
        body_revision = False
        if "body" in changes:
            new_text = str(changes.get("body_text", ""))
            new_json = None if changes["body"] is None else dumps(changes["body"])
            if new_json != ticket["body_json"]:
                if before is not None:
                    before(tx, ticket)
                body_revision = True  # the previous text is kept below, in this transaction
                sets["body_json"] = new_json
                sets["body_text"] = new_text
                history.append(("body", snippet(ticket["body_text"]), snippet(new_text)))
                new_mentions = [
                    h
                    for h in _handles(new_text, changes["body"])
                    if h not in _handles(str(ticket["body_text"]), _doc_of(ticket["body_json"]))
                ]
        label_change: list[sqlite3.Row] | None = None
        if "labels" in changes and changes["labels"] is not None:
            wanted = resolve_labels(tx, str(ticket["project_id"]), changes["labels"])
            current = ticket_label_rows(tx, ticket_id)
            wanted_ids = {str(r["id"]) for r in wanted}
            if any(
                str(r["name"]).casefold() == "tutorial" for r in current
            ):  # a tutorial ticket (O8a)
                if any(
                    str(r["name"]).casefold() in ("smoke", "tutorial")
                    and str(r["id"]) not in wanted_ids
                    for r in current
                ):
                    raise ApiError(
                        "tutorial_locked", "A tutorial ticket keeps its smoke and tutorial labels"
                    )
            changed_ids = wanted_ids ^ {str(r["id"]) for r in current}
            if changed_ids:
                label_change = wanted
                history.append(
                    (
                        "labels",
                        sorted(r["name"] for r in current),
                        sorted(r["name"] for r in wanted),
                    )
                )
        member_ops: list[Any] = []
        releasing = False
        if "milestone_id" in changes or "held" in changes:
            from crewhub_loops.domain import milestone_members as members  # noqa: PLC0415 - cycle

            # membership and release are writes of the project: an archived one takes none
            require_active_project(tx, str(ticket["project_id"]))
            if "milestone_id" in changes:
                member_ops = members.plan(
                    tx, ticket, changes["milestone_id"], actor_id, detach_reason="cleared"
                )
            if changes.get("held") is False:
                if not members.release_allowed(tx, actor_id):
                    raise ApiError("forbidden", "Only a person releases a prepared ticket")
                require_feature(tx, str(ticket["project_id"]), MILESTONES)
                releasing = ticket["held_at"] is not None
        if not history and not member_ops and not releasing:
            return ticket
        claimed = False
        if (
            sets.get("waiting_on_id") is not None  # clearing the wait claims nothing
            and "assignee_id" not in changes  # an explicit assignee (even null) wins
            and ticket["assignee_id"] is None
            and ticket["archived_at"] is None
            and is_project_lead(tx, ticket, actor_id)
        ):
            claimed = True
            sets["assignee_id"] = actor_id  # the lead that parks a ticket on someone holds it
            history.append(("assignee", None, actor_id))

        if (
            "assignee_id" in sets
        ):  # a park in force outlives a change of assignee, and says so (CL-159)
            from crewhub_loops.domain import park  # noqa: PLC0415 - import cycle

            history.extend(park.note_reassigned(tx, ticket, actor_id, sets["assignee_id"], sets))
        now = now_iso()
        if member_ops:
            sets["milestone_id"] = member_ops[-1].new
        if releasing:
            sets["held_at"] = None
            history.append(("held", True, False))
        changed = {"body" if f == "body_json" else f for f in sets}
        if label_change is not None:
            changed.add("labels")
        emptied = {f for f in ("assignee_id", "milestone_id") if f in sets and sets[f] is None}
        _ask_update(tx, actor_id, ticket, changed, claimed=claimed, emptied=emptied)
        if member_ops and changes["milestone_id"] is not None:
            lifecycle.require_started(db, "milestones")
        if label_change is not None and AWAITING_DEPLOY_ID in changed_ids:
            if AWAITING_DEPLOY_ID in wanted_ids:
                lifecycle.require_available("deploy", deploy_unavailable)
            role_asks.note_ready_label(
                tx, actor_id, str(ticket["project_id"]), on=AWAITING_DEPLOY_ID in wanted_ids
            )
        patch = _patch_effects(tx, ticket, actor_id, sets, claimed=claimed)
        if sets:
            _store_patch(tx, ticket, sets, patch, actor_id=actor_id, claimed=claimed)
            if put_on_record and "waiting_on_id" in sets:
                from crewhub_loops.domain import waits  # noqa: PLC0415 - import cycle

                if (
                    patch is None
                    or "wait" not in patch.groups
                    or "ticket.set_wait" not in patch.actions
                ):
                    asker_intent = None
                waits.record_asker(
                    tx, ticket_id, actor_id, person_id=sets["waiting_on_id"], intent=asker_intent
                )
        label_actions: tuple[str, ...] = ()
        if label_change is not None:
            label_actions = _write_labels(
                tx,
                ticket_id,
                [str(label["id"]) for label in label_change],
                known_patch=patch is not None,
            )
        version_intent = None
        if patch is not None:
            actions = tuple(sorted(set(patch.actions).union(label_actions)))
            bookkeeping = Entry(
                "tickets",
                "update",
                str(ticket["id"]),
                columns=frozenset({"bookkeeping"}),
                value=str(ticket["status"]),
                required_actions=actions,
            )
            version_intent = TicketChange(tx.write_identity, bookkeeping, now=now)
        change_ticket(tx, ticket_id, now=now, intent=version_intent)
        if body_revision:
            from crewhub_loops.domain import body_revisions  # noqa: PLC0415 - import cycle

            body_revisions.keep(tx, ticket, actor_id)  # the text it was, only the text (CL-319)
        for history_field, old, new in history:
            tx.add_history(ticket_id, actor_id, history_field, old, new)
        if member_ops:
            members.record(tx, ticket_id, actor_id, member_ops)
        assigned = next((h for h in history if h[0] == "assignee"), None)
        seq = tx.emit(
            "ticket.updated",
            actor_id=actor_id,
            ticket_id=ticket_id,
            payload={
                "changed": [h[0] for h in history] + (["milestone"] if member_ops else []),
                # CL-312 7c: who the ticket was assigned to now (the trigger "a ticket is assigned")
                **({"assignee": {"old": assigned[1], "new": assigned[2]}} if assigned else {}),
                **({"newMentions": new_mentions} if new_mentions else {}),
                **(
                    {"milestone": {"old": ticket["milestone_id"], "new": member_ops[-1].new}}
                    if member_ops
                    else {}
                ),
            },
        )
        if member_ops:
            members.emit_changes(tx, actor_id, {ticket_id: member_ops})
        if "assignee_id" in sets and subtasks.is_subtask(ticket):
            subtasks.note_change(
                tx,
                actor_id,
                str(ticket["parent_id"]),
                str(ticket["key"]),
                "assigned",
                ticket["assignee_id"],
                sets["assignee_id"],
            )
        held_now = ticket["held_at"] is not None and not releasing
        if "assignee_id" in sets and not held_now and not releasing:
            routes = route_assignment(
                actor=require_party(tx, actor_id), new_assignee=load_party(tx, sets["assignee_id"])
            )
            create_deliveries(tx, seq, ticket_id, routes)
        if releasing:  # released: it routes like a new ticket now, once
            project = tx.query_one(
                "SELECT lead_id FROM projects WHERE id = ?", (ticket["project_id"],)
            )
            routes = route_ticket_created(
                actor=require_party(tx, actor_id),
                assignee=load_party(tx, sets.get("assignee_id", ticket["assignee_id"])),
                lead=load_party(tx, None if project is None else str(project["lead_id"])),
            )
            create_deliveries(tx, seq, ticket_id, routes)
        row = get_ticket(tx, ticket_id)
        if extra is not None:
            extra(tx, row)
    return row


@dataclass
class TicketFilter:
    """`GET /api/tickets` filters; `assignee` = handles or `"none"`, `waiting_on` = handle or
    `"none"` (`me` resolved upstream)."""

    project_id: str | None = None
    status: list[str] = field(default_factory=list)
    assignee: list[str] = field(default_factory=list)
    label: list[str] = field(default_factory=list)  # label ids or names
    priority: list[str] = field(default_factory=list)
    kind: list[str] = field(default_factory=list)
    waiting_on: str | None = None
    q: str | None = None
    closed_since: datetime | None = None
    updated_since: datetime | None = None
    include_archived: bool = False
    archived_only: bool = False  # the Archive list; wins over `include_archived`
    state: list[str] = field(
        default_factory=list
    )  # stalled | attention | waiting | deploy | blocked (any of)
    milestone: list[str] = field(default_factory=list)  # ms_… ids and/or "none" (any of)
    resolution: list[str] = field(default_factory=list)  # "rejected" and/or "none" (CL-89, any of)
    # Subtasks (CL-111): a list hides them (`hide`), shows them with the tickets (`include`) or
    # only them (`only`); `parent_id` lists the subtasks of one ticket whatever `subtasks` says.
    subtasks: str = "hide"
    parent_id: str | None = None
    # CL-854: the clause of `plugin_status.filter_clause` and its values
    plugin_status: tuple[str, list[str]] | None = None


def _in(column: str, values: list[str], params: list[object]) -> str:
    params.extend(values)
    return f"{column} IN ({', '.join('?' for _ in values)})"


def _state_clause(states: list[str], a: str) -> str:
    """`state=` (any of): stalled/attention/waiting need In progress, as the cards do; `deploy` is
    the global `awaiting-deploy` label, matched by id; `blocked` has an active blocker (T64)."""
    parts = []
    for name in dict.fromkeys(states):
        if name in ("stalled", "attention"):
            parts.append(
                f"({a}status = 'in_progress' AND {a}archived_at IS NULL"  # noqa: S608
                f" AND EXISTS (SELECT 1 FROM ticket_watch w"
                f" WHERE w.ticket_id = {a}id AND w.state = '{name}'))"
            )
        elif name == "waiting":
            parts.append(
                f"({a}status = 'in_progress' AND EXISTS (SELECT 1 FROM principals p"  # noqa: S608
                f" WHERE p.id = {a}waiting_on_id AND p.kind = 'user'))"
            )
        elif name == "blocked":
            parts.append(
                f"({a}status != 'done' AND EXISTS (SELECT 1 FROM ticket_relations r"  # noqa: S608
                f" JOIN tickets b ON b.id = r.blocker_id WHERE r.blocked_id = {a}id"
                f" AND {NOT_DELIVERED}))"
            )
        elif name == "deploy":
            parts.append(
                f"EXISTS (SELECT 1 FROM ticket_labels dl WHERE dl.ticket_id = {a}id"  # noqa: S608
                f" AND dl.label_id = '{AWAITING_DEPLOY_ID}')"
            )
        else:
            raise ValueError(f"unknown state filter {name!r}")
    return "(" + " OR ".join(parts) + ")"


SEARCH_WORDS_MAX = 8


def search_words(q: str | None) -> list[str]:
    """The words of a `q` search: a ticket matches when every word is in its title, text or key, in
    any order (one word is the search it always was). At most `SEARCH_WORDS_MAX` parts, so the
    statement stays small: from the eighth different word on, the rest is one phrase."""
    words = list({w.lower(): w for w in (q or "").split()}.values())  # each word once
    if len(words) <= SEARCH_WORDS_MAX:
        return words
    return [*words[: SEARCH_WORDS_MAX - 1], " ".join(words[SEARCH_WORDS_MAX - 1 :])]


def filter_clauses(flt: TicketFilter, params: list[object], alias: str = "t") -> list[str]:
    a = alias + "."
    out: list[str] = []
    if flt.archived_only:
        out.append(f"{a}archived_at IS NOT NULL")
    elif not flt.include_archived:
        out.append(f"{a}archived_at IS NULL")
    if flt.project_id:
        out.append(f"{a}project_id = ?")
        params.append(flt.project_id)
    else:
        # A list across projects leaves archived projects out, whatever else it filters on. Only
        # a list that names its project is a read of that project, which stays readable once
        # archived.
        out.append(f"{a}project_id IN ({ACTIVE_PROJECTS})")
    if flt.parent_id:
        out.append(f"{a}parent_id = ?")
        params.append(flt.parent_id)
    elif flt.subtasks == "only":
        out.append(f"{a}parent_id IS NOT NULL")
    elif flt.subtasks == "hide":
        out.append(f"{a}parent_id IS NULL")
    if flt.status:
        out.append(_in(f"{a}status", flt.status, params))
    if flt.plugin_status is not None:
        clause, values = flt.plugin_status
        out.append(clause.format(ticket_id=f"{a}id"))
        params.extend(values)
    if flt.resolution:
        want = []
        if "rejected" in flt.resolution:
            want.append(f"{a}resolution = 'rejected'")
        if "none" in flt.resolution:
            want.append(f"{a}resolution IS NULL")
        out.append(f"({' OR '.join(want)})")
    if flt.priority:
        out.append(_in(f"{a}priority", flt.priority, params))
    if flt.kind:
        out.append(ticket_kind.filter_sql(f"{a}kind", f"{a}grill", flt.kind, params))
    if flt.assignee:
        named = [h for h in flt.assignee if h != "none"]
        parts = []
        if named:
            parts.append(_in(f"{a}assignee_id", named, params))
        if "none" in flt.assignee:
            parts.append(f"{a}assignee_id IS NULL")
        out.append("(" + " OR ".join(parts) + ")")
    if flt.label:
        marks = ", ".join("?" for _ in flt.label)
        out.append(
            f"EXISTS (SELECT 1 FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"  # noqa: S608
            f" WHERE tl.ticket_id = {a}id AND (l.id IN ({marks}) OR l.name IN ({marks})))"
        )
        params.extend(flt.label)
        params.extend(flt.label)
    if flt.waiting_on == "none":
        out.append(f"{a}waiting_on_id IS NULL")
    elif flt.waiting_on:
        out.append(f"{a}waiting_on_id = ?")
        params.append(flt.waiting_on)
    if flt.state:
        out.append(_state_clause(flt.state, a))
    if flt.milestone:
        parts = []
        wanted = [m for m in dict.fromkeys(flt.milestone) if m != "none"]
        if wanted:
            parts.append(_in(f"{a}milestone_id", wanted, params))
        if "none" in flt.milestone:
            parts.append(f"{a}milestone_id IS NULL")
        out.append("(" + " OR ".join(parts) + ")")
    for word in search_words(flt.q):
        like = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        out.append(
            f"({a}title LIKE ? ESCAPE '\\' OR {a}body_text LIKE ? ESCAPE '\\'"
            f" OR {a}key LIKE ? ESCAPE '\\')"
        )
        params.extend([like, like, like])
    if flt.closed_since:
        out.append(f"{a}closed_at >= ?")
        params.append(to_iso(flt.closed_since))
    if flt.updated_since:
        out.append(f"{a}updated_at >= ?")
        params.append(to_iso(flt.updated_since))
    return out


_LIST_SORT = {
    "priority": (
        "CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END"
    ),
    "key": "t.number",
    "title": "lower(t.title)",
    "status": (
        "CASE t.status WHEN 'backlog' THEN 0 WHEN 'planned' THEN 1 WHEN 'in_progress' THEN 2"
        " WHEN 'review' THEN 3 ELSE 4 END"
    ),
    "assignee": (
        "COALESCE((SELECT lower(p.display_name) FROM principals p WHERE p.id = t.assignee_id),"  # noqa: S608
        f" {table_sort.LAST_TEXT})"
    ),
    "updated": "t.updated_at",
}


def list_tickets(
    reader: Reader,
    flt: TicketFilter,
    *,
    limit: int = 50,
    cursor: str | None = None,
    sort: table_sort.Sort | None = None,
) -> tuple[list[sqlite3.Row], str | None]:
    """Newest update first; the cursor is the (updated_at, id) of the last row.

    `sort` (CL-277, the List's column headers): a column from the fixed `_LIST_SORT`, ties by id."""
    params: list[object] = []
    clauses = filter_clauses(flt, params)
    if sort is not None:
        return _list_sorted(reader, clauses, params, sort, limit, cursor)
    after = decode_cursor(cursor, 2)
    if after is not None:
        clauses.append("(t.updated_at < ? OR (t.updated_at = ? AND t.id < ?))")
        params += [after[0], after[0], after[1]]
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = reader.query(
        f"SELECT t.* FROM tickets t{where} ORDER BY t.updated_at DESC, t.id DESC LIMIT ?",  # noqa: S608
        (*params, limit + 1),
    )
    page = rows[:limit]
    more = len(rows) > limit
    return page, encode_cursor([page[-1]["updated_at"], page[-1]["id"]]) if more else None


def _list_sorted(
    reader: Reader,
    clauses: list[str],
    params: list[object],
    sort: table_sort.Sort,
    limit: int,
    cursor: str | None,
) -> tuple[list[sqlite3.Row], str | None]:
    expr = table_sort.expression(sort, _LIST_SORT)
    keyset = table_sort.keyset_clause(sort, expr, "t.id", cursor, params)
    if keyset is not None:
        clauses.append(keyset)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = reader.query(
        f"SELECT t.*, {expr} AS sort_value FROM tickets t{where}"  # noqa: S608
        f"{table_sort.order_by(sort, expr, 't.id')} LIMIT ?",
        (*params, limit + 1),
    )
    page = rows[:limit]
    if len(rows) <= limit:
        return page, None
    return page, table_sort.next_cursor(sort, page[-1]["sort_value"], page[-1]["id"])


LOOKUP_MAX = 50
LOOKUP_KEY_MAX = (
    22  # `ABCDEFGH-999999999.999`: an 8-letter project key, nine digits, a subtask counter
)
LOOKUP_QUERY_MAX = LOOKUP_MAX * (
    LOOKUP_KEY_MAX + 1
)  # fifty maximal keys and their commas, with a comma to spare


def lookup_keys(reader: Reader, keys: Iterable[str]) -> list[sqlite3.Row]:
    """The tickets behind the first `LOOKUP_MAX` valid, distinct display keys (CL-114), one query.
    A key that is not a ticket key, that does not exist or that the caller may not read is simply
    absent: the answer cannot tell which. Keys beyond the cap are left out, not an error. Rows are
    the card and nothing else: never a body, a comment or a person."""
    wanted: list[str] = []
    for raw in keys:
        parsed = parse_ticket_ref(raw)
        if parsed is not None and parsed[0] == "key" and parsed[1] not in wanted:
            wanted.append(parsed[1])
            if len(wanted) == LOOKUP_MAX:
                break
    if not wanted:
        return []
    marks = ", ".join("?" for _ in wanted)
    return reader.query(
        "SELECT t.id, t.key, t.title, t.status, t.resolution, t.priority, t.archived_at"  # noqa: S608
        f" FROM tickets t WHERE t.key IN ({marks}) ORDER BY t.key",
        tuple(wanted),
    )


def waiting_for(reader: Reader, principal_id: str) -> list[sqlite3.Row]:
    """Open tickets with `waitingOn = principal` (`GET /api/me/waiting`), the NEWEST wait first
    (CL-707; it was the longest wait first, CL-134); an archived project's tickets are left out
    (their `waiting_on_id` stays, so a restore brings them back), and so is the Backlog: nobody
    waits on a ticket parked there (CL-490; its `waiting_on_id` stays too, so moving it out of the
    Backlog brings it back)."""
    return reader.query(
        "SELECT t.* FROM tickets t WHERE t.waiting_on_id = ?"  # noqa: S608
        " AND t.status NOT IN ('done', 'backlog')"
        f" AND t.archived_at IS NULL AND t.project_id IN ({ACTIVE_PROJECTS})"
        # newest wait first (CL-707): since the last history row that put the wait on this
        # person (a ticket created already waiting has none: its creation); ties by id
        " ORDER BY COALESCE((SELECT max(h.ts) FROM ticket_history h WHERE h.ticket_id = t.id"
        " AND h.field = 'waiting_on' AND json_extract(h.new, '$') = t.waiting_on_id),"
        " t.created_at) DESC, t.id",
        (principal_id,),
    )


def labels_by_ticket(reader: Reader, ticket_ids: list[str]) -> dict[str, list[sqlite3.Row]]:
    out: dict[str, list[sqlite3.Row]] = {tid: [] for tid in ticket_ids}
    if not ticket_ids:
        return out
    marks = ", ".join("?" for _ in ticket_ids)
    for row in reader.query(
        f"SELECT tl.ticket_id, l.* FROM ticket_labels tl JOIN labels l ON l.id = tl.label_id"  # noqa: S608
        f" WHERE tl.ticket_id IN ({marks}) ORDER BY l.name, l.id",
        tuple(ticket_ids),
    ):
        out[str(row["ticket_id"])].append(row)
    return out
