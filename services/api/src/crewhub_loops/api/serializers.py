"""Rows to response DTOs, batched per page (one query per relation, never one per ticket)."""

import json
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.attachments import AttachmentOut
from crewhub_loops.contracts.comments import CommentOut, Erased
from crewhub_loops.contracts.common import (
    STATUSES,
    ActorRef,
    HistoryRef,
    PrincipalRef,
    ProjectRef,
    TicketRef,
)
from crewhub_loops.contracts.deliveries import DeliveryOut
from crewhub_loops.contracts.events import Envelope
from crewhub_loops.contracts.images import image_url
from crewhub_loops.contracts.links import LinkOut
from crewhub_loops.contracts.milestones import MilestoneRef
from crewhub_loops.contracts.projects import EffectiveRoute, LabelOut, ProjectOut
from crewhub_loops.contracts.releases import ReleaseRef
from crewhub_loops.contracts.rules import RuleOverrides
from crewhub_loops.contracts.tickets import (
    ArchivedTicket,
    ChecklistAutomationRef,
    ChecklistItemOut,
    ChecklistOut,
    LinkChip,
    ParkOut,
    RelationRef,
    StallDetail,
    StallSummary,
    TemplateUse,
    Ticket,
    TicketCard,
    TicketSummary,
)
from crewhub_loops.domain import comment_erase, outside, ticket_kind
from crewhub_loops.domain.cards import CardExtras, card_extras
from crewhub_loops.domain.comments import erased_of, may_delete
from crewhub_loops.domain.common import Reader, is_off
from crewhub_loops.domain.event_visibility import reads_history, sent_payload
from crewhub_loops.domain.folders import extra_folders_of
from crewhub_loops.domain.history_names import NamesThen
from crewhub_loops.domain.milestones import milestone_key
from crewhub_loops.domain.park import PARK_STATUSES, is_parked
from crewhub_loops.domain.projects import release_target, ticket_counts
from crewhub_loops.domain.ready_for_deploy import is_ready
from crewhub_loops.domain.relations import Related, blockers_of, blocking_of
from crewhub_loops.domain.repos import Repo, release_targets, repo_counts
from crewhub_loops.domain.watchdog_read import shown, stall_detail, stall_summary
from crewhub_loops.richtext.markdown_out import doc_to_markdown
from crewhub_loops.uploads import removal


def _marks(values: Iterable[object]) -> str:
    return ", ".join("?" for _ in values)


def label_out(row: sqlite3.Row, usage: int | None = None) -> LabelOut:
    return LabelOut(
        id=row["id"],
        project_id=row["project_id"],
        name=row["name"],
        color=row["color"],
        revision=row["revision"],
        usage=usage,
    )


class Lookup:
    """Principals and projects by id, loaded once per response."""

    def __init__(self, reader: Reader, extras: CardExtras | None = None) -> None:
        self.reader = reader
        self.principals: dict[str, PrincipalRef] = {}
        self.projects: dict[str, ProjectRef] = {}
        self._off: dict[str, bool] = {}
        if extras is not None:
            for pid, row in extras.principals.items():
                self.principals[pid] = PrincipalRef(
                    id=row["id"], kind=row["kind"], display_name=row["display_name"]
                )
            for prid, prow in extras.projects.items():
                self.projects[prid] = ProjectRef(slug=prow["slug"], key=prow["key"])

    def principal(self, principal_id: str | None) -> PrincipalRef | None:
        if principal_id is None:
            return None
        if principal_id not in self.principals:
            row = self.reader.query_one(
                "SELECT id, kind, display_name FROM principals WHERE id = ?", (principal_id,)
            )
            if row is None:
                return None
            self.principals[principal_id] = PrincipalRef(
                id=row["id"], kind=row["kind"], display_name=row["display_name"]
            )
        return self.principals[principal_id]

    def require_principal(self, principal_id: str) -> PrincipalRef:
        ref = self.principal(principal_id)
        assert ref is not None, principal_id
        return ref

    def off(self, principal_id: str | None) -> bool:
        """The account is switched off."""
        if principal_id is None:
            return False
        if principal_id not in self._off:
            self._off[principal_id] = is_off(self.reader, principal_id)
        return self._off[principal_id]

    def erased(self, body_json: str | None) -> Erased | None:
        """Who erased the text of this comment for good, as a comment of a ticket or report says."""
        found = erased_of(body_json)
        if found is None:
            return None
        return Erased(**{**found, "by": self.require_principal(found["by"]).display_name})

    def then(self, principal_id: str, ts: str, names: NamesThen) -> HistoryRef:
        """Who did it, for a line of a history of `ts`."""
        ref = self.require_principal(principal_id)
        name = names.at(principal_id, ts)
        if name is None:
            return HistoryRef(id=ref.id, kind=ref.kind, display_name=ref.display_name)
        return HistoryRef(id=ref.id, kind=ref.kind, display_name=name.shown, now=name.now)

    def project(self, project_id: str) -> ProjectRef:
        if project_id not in self.projects:
            row = self.reader.query_one(
                "SELECT slug, key FROM projects WHERE id = ?", (project_id,)
            )
            assert row is not None, project_id
            self.projects[project_id] = ProjectRef(slug=row["slug"], key=row["key"])
        return self.projects[project_id]


def project_counts(reader: Reader) -> dict[str, dict[str, int]]:
    """Open + done tickets per status for every project: one `GROUP BY` for the whole list."""
    counts: dict[str, dict[str, int]] = {}
    for r in reader.query(
        "SELECT project_id, status, count(*) AS n FROM tickets"
        " WHERE archived_at IS NULL AND parent_id IS NULL GROUP BY project_id, status"
    ):
        counts.setdefault(str(r["project_id"]), dict.fromkeys(STATUSES, 0))[str(r["status"])] = int(
            r["n"]
        )
    return counts


def assignee_counts(reader: Reader, project_id: str | None = None) -> dict[str, dict[str, int]]:
    """Unarchived tickets per assignee, per project (`{project id: {principal id: n}}`); one query.
    Only principals with at least one ticket appear; the assignee filter lists exactly those."""
    where = "" if project_id is None else " AND project_id = ?"
    params: tuple[object, ...] = () if project_id is None else (project_id,)
    counts: dict[str, dict[str, int]] = {}
    for r in reader.query(
        "SELECT project_id, assignee_id, count(*) AS n FROM tickets"  # noqa: S608
        f" WHERE archived_at IS NULL AND parent_id IS NULL AND assignee_id IS NOT NULL{where}"
        " GROUP BY project_id, assignee_id",
        params,
    ):
        counts.setdefault(str(r["project_id"]), {})[str(r["assignee_id"])] = int(r["n"])
    return counts


def projects_out(reader: Reader, rows: list[sqlite3.Row]) -> list[ProjectOut]:
    lookup = Lookup(reader)
    counts = project_counts(reader)
    assignees = assignee_counts(reader)
    totals = project_totals(reader)
    sessions = lead_sessions(reader)
    targets = release_targets(reader)
    repos = repo_counts(reader)
    return [
        project_out(
            reader,
            lookup,
            r,
            counts.get(str(r["id"]), dict.fromkeys(STATUSES, 0)),
            assignees.get(str(r["id"]), {}),
            total=totals.get(str(r["id"]), 0),
            lead_session=sessions.get(str(r["lead_id"])),
            target=targets.get(str(r["id"])),
            repos=repos.get(str(r["id"]), 0),
        )
        for r in rows
    ]


def project_totals(reader: Reader) -> dict[str, int]:
    """Every ticket a project ever had (archived ones included) per project: what locks its key."""
    return {
        str(r["project_id"]): int(r["n"])
        for r in reader.query(
            "SELECT project_id, count(*) AS n FROM tickets WHERE parent_id IS NULL"
            " GROUP BY project_id"
        )
    }


def lead_sessions(reader: Reader) -> dict[str, str]:
    return {
        str(r["principal_id"]): str(r["herdr_session"])
        for r in reader.query("SELECT principal_id, herdr_session FROM agents")
        if r["herdr_session"]
    }


def route_out(
    lead_id: str, lead_session: str | None, project_session: str | None
) -> EffectiveRoute:
    """The agent's own session first, the project's fallback only when that is empty (as postman
    resolves it)."""
    if lead_session:
        return EffectiveRoute(agent=lead_id, session=lead_session, source="agent")
    if project_session:
        return EffectiveRoute(agent=lead_id, session=project_session, source="project")
    return EffectiveRoute(agent=lead_id)


def project_out(
    reader: Reader,
    lookup: Lookup,
    row: sqlite3.Row,
    counts: dict[str, int] | None = None,
    assignees: dict[str, int] | None = None,
    *,
    total: int | None = None,
    lead_session: str | None = None,
    target: Repo | None = None,
    repos: int | None = None,
) -> ProjectOut:
    """`repos` is the number of live repos; when it is not given, it and the release target are
    read here (one project), else `target` is the project's release target (a list of projects)."""
    project_id, lead_id = str(row["id"]), str(row["lead_id"])
    if repos is None:
        target = release_target(reader, row)
        repos = repo_counts(reader).get(project_id, 0)
    if total is None:
        found = reader.query_one(
            "SELECT count(*) AS n FROM tickets WHERE project_id = ? AND parent_id IS NULL",
            (project_id,),
        )
        total = int(found["n"]) if found is not None else 0
    if lead_session is None:
        agent = reader.query_one(
            "SELECT herdr_session FROM agents WHERE principal_id = ?", (lead_id,)
        )
        lead_session = (
            str(agent["herdr_session"]) if agent is not None and agent["herdr_session"] else None
        )
    return ProjectOut(
        id=row["id"],
        slug=row["slug"],
        key=row["key"],
        name=row["name"],
        lead=lookup.require_principal(lead_id),
        lead_off=lookup.off(lead_id),
        herdr_session=row["herdr_session"],
        counts=counts if counts is not None else ticket_counts(reader, project_id),  # type: ignore[arg-type]
        assignee_counts=(
            assignees
            if assignees is not None
            else assignee_counts(reader, project_id).get(project_id, {})
        ),
        release_scheme=None if target is None else target.release_scheme,  # type: ignore[arg-type]
        release_repo=None if target is None else target.full_name,
        app_note=row["app_note"],
        root_folder=row["root_folder"],
        type=row["type"],
        extra_folders=extra_folders_of(row["extra_folders"]),
        revision=row["revision"],
        color=row["color"],
        icon=row["icon"],
        image_url=image_url("project", row["slug"], row["image_id"]),
        description=row["description"],
        archived_at=row["archived_at"],
        archived_by=lookup.principal(row["archived_by"]),
        effective_route=route_out(lead_id, lead_session, row["herdr_session"]),
        repo_count=repos,
        ticket_total=total,
        key_locked=total > 0,
    )


def attachments_out(
    rows: Iterable[sqlite3.Row],
    from_outside: frozenset[str] = frozenset(),
    facts: Mapping[str, removal.FileFacts] | None = None,
) -> list[AttachmentOut]:
    known = facts or {}
    return [
        AttachmentOut(
            id=r["id"],
            filename=r["filename"],
            mime=r["mime"],
            size=r["size"],
            width=r["width"],
            height=r["height"],
            url=f"/api/attachments/{r['id']}/raw",
            from_outside=str(r["id"]) in from_outside,
            can_remove=fact.can_remove,
            deleted_comment=fact.deleted_comment,
            used_in=fact.used_in,
        )
        for r in rows
        for fact in [known.get(str(r["id"]), removal.FileFacts())]
    ]


def release_refs(reader: Reader, ticket_ids: list[str]) -> dict[str, ReleaseRef]:
    """The release each ticket is a member of (one query); tickets in no release are absent."""
    if not ticket_ids:
        return {}
    rows = reader.query(
        "SELECT rt.ticket_id, r.id, r.number, r.version, r.title, r.state, r.deleted_at"  # noqa: S608
        " FROM release_tickets rt JOIN releases r ON r.id = rt.release_id"
        f" WHERE rt.ticket_id IN ({_marks(ticket_ids)})",
        tuple(ticket_ids),
    )
    return {
        str(r["ticket_id"]): ReleaseRef(
            id=r["id"],
            number=r["number"],
            version=r["version"],
            title=r["title"],
            state=r["state"],
            deleted_at=r["deleted_at"],
        )
        for r in rows
    }


class TicketBatch:
    """Everything the ticket DTOs need for a set of rows: `card_extras` runs one query per kind."""

    def __init__(
        self, reader: Reader, rows: list[sqlite3.Row], person_id: str | None = None
    ) -> None:
        self.reader = reader
        self.rows = rows
        self.extras: CardExtras = card_extras(reader, rows, person_id)
        self.lookup = Lookup(reader, self.extras)
        self.links = self.extras.links
        self._releases: dict[str, ReleaseRef] | None = None

    def _common(self, row: sqlite3.Row) -> dict[str, Any]:
        tid = str(row["id"])
        return {
            "id": tid,
            "key": row["key"],
            "title": row["title"],
            "kind": ticket_kind.shown(row),
            "status": row["status"],
            "plugin_status": self.extras.plugin_status.get(tid),
            "resolution": row["resolution"],
            "resolution_reason": row["resolution_reason"],
            "priority": row["priority"],
            "position": row["position"],
            "version": row["version"],
            "assignee": self.lookup.principal(row["assignee_id"]),
            "waiting_on": self.lookup.principal(row["waiting_on_id"]),
            "labels": [label_out(lb) for lb in self.extras.labels[tid]],
            "comment_count": self.extras.comment_counts.get(tid, 0),
            "attachment_count": self.extras.attachment_counts.get(tid, 0),
            "agent_working": tid in self.extras.working,
            "stall": self._stall(row),
            "waiting_on_human": self._waiting_on_human(row),
            "milestone": self._milestone(row),
            "held": row["held_at"] is not None,
            "blocked": tid in self.extras.blocked,
            "from_outside": tid in self.extras.outside,
            "has_rule_overrides": tid in self.extras.overridden,
            "open_questions": self.extras.open_questions.get(tid, 0),
            "unread": tid in self.extras.unread,
            "parked": self._parked(row),
            "parent_key": self.extras.parent_keys.get(tid),
            "subtasks": self.extras.subtasks.get(tid),
            "updated_at": row["updated_at"],
            "status_changed_at": row["status_changed_at"],
        }

    def _parked(self, row: sqlite3.Row) -> ParkOut | None:
        if row["status"] not in PARK_STATUSES or row["parked_until"] is None:
            return None
        return ParkOut(
            until=row["parked_until"],
            reason=row["parked_reason"],
            by=self.lookup.principal(row["parked_by"]),
            at=row["parked_at"],
            active=is_parked(row),
            kept_for=self.lookup.principal(row["parked_kept_for"]),
            kept_at=row["parked_kept_at"],
        )

    def _stall(self, row: sqlite3.Row) -> StallSummary | None:
        watch = self.extras.stalls.get(str(row["id"]))
        return stall_summary(watch) if watch is not None and shown(row) else None

    def _milestone(self, row: sqlite3.Row) -> MilestoneRef | None:
        found = self.extras.milestones.get(str(row["milestone_id"]))
        if found is None:
            return None
        return MilestoneRef(
            id=found["id"],
            key=milestone_key(str(found["project_key"]), int(found["number"])),
            number=found["number"],
            title=found["title"],
            state=found["state"],
        )

    def _waiting_on_human(self, row: sqlite3.Row) -> bool:
        waiting = self.extras.principals.get(str(row["waiting_on_id"]))
        return row["status"] == "in_progress" and waiting is not None and waiting["kind"] == "user"

    def stall_detail(self, row: sqlite3.Row) -> StallDetail | None:
        watch = self.extras.stalls.get(str(row["id"]))
        return stall_detail(watch) if watch is not None and shown(row) else None

    def _chips(self, row: sqlite3.Row) -> list[LinkChip]:
        return [
            LinkChip(type=ln["type"], ref=ln["ref"], title=ln["title"], status=ln["status"])
            for ln in self.links[str(row["id"])]
        ]

    def card(self, row: sqlite3.Row) -> TicketCard:
        return TicketCard(**self._common(row), links=self._chips(row))

    def summary(self, row: sqlite3.Row) -> TicketSummary:
        return TicketSummary(
            **self._common(row),
            links=self._chips(row),
            project=self.lookup.project(row["project_id"]),
            created_at=row["created_at"],
            closed_at=row["closed_at"],
        )

    def archived(self, row: sqlite3.Row) -> ArchivedTicket:
        if self._releases is None:  # only the Archive list needs them
            self._releases = release_refs(self.reader, [str(r["id"]) for r in self.rows])
        return ArchivedTicket(
            **self.summary(row).model_dump(),
            archived_at=row["archived_at"],
            release=self._releases.get(str(row["id"])),
        )

    def cards(self) -> list[TicketCard]:
        return [self.card(r) for r in self.rows]

    def summaries(self) -> list[TicketSummary]:
        return [self.summary(r) for r in self.rows]


def body_out(body_json: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """(envelope, markdown) of a stored body; both `None` for an empty one."""
    if body_json is None:
        return None, None
    envelope: dict[str, Any] = json.loads(body_json)
    return envelope, doc_to_markdown(envelope.get("doc"))


def rule_overrides_out(reader: Reader, ticket_id: str) -> RuleOverrides | None:
    """CL-115: the badge of a ticket that runs with overrides (None = the project's rules)."""
    from crewhub_loops.domain import rules  # noqa: PLC0415

    row = rules.get_overrides(reader, ticket_id)
    if row is None:
        return None
    keys = sorted(rules.loaded_overrides(row))
    return RuleOverrides(
        count=len(keys),
        keys=keys,
        by=row["set_by"],
        at=row["set_at"],
        revision=int(row["revision"]),
    )


def checklists_out(reader: Reader, lookup: Lookup, ticket_id: str) -> list[ChecklistOut]:
    """CL-373 b: the lists automations put on the ticket (oldest first), each with its lines."""
    out: list[ChecklistOut] = []
    for lst in reader.query(
        "SELECT c.id, c.title, c.created_at, c.automation_id, a.name AS automation_name"
        " FROM ticket_checklists c JOIN automations a ON a.id = c.automation_id"
        " WHERE c.ticket_id = ? ORDER BY c.created_at, c.id",
        (ticket_id,),
    ):
        items = reader.query(
            "SELECT id, text, done, done_by, done_at FROM ticket_checklist_items"
            " WHERE checklist_id = ? ORDER BY position",
            (lst["id"],),
        )
        out.append(
            ChecklistOut(
                id=lst["id"],
                title=lst["title"],
                automation=ChecklistAutomationRef(
                    id=lst["automation_id"], name=lst["automation_name"]
                ),
                created_at=lst["created_at"],
                items=[
                    ChecklistItemOut(
                        id=i["id"],
                        text=i["text"],
                        done=bool(i["done"]),
                        done_by=lookup.require_principal(i["done_by"]) if i["done_by"] else None,
                        done_at=i["done_at"],
                    )
                    for i in items
                ],
            )
        )
    return out


def _relations(reader: Reader, related: list[Related]) -> list[RelationRef]:
    marked = outside.tickets(reader, (r.id for r in related))
    return [RelationRef(**r.__dict__, from_outside=r.id in marked) for r in related]


def ticket_detail(reader: Reader, row: sqlite3.Row, principal: Principal | None = None) -> Ticket:
    # CL-312 S4: a write's response shows the COMMITTED ticket, including what the automations
    # did in the same transaction after the caller's row was read (version, assignee, wait,
    # labels): one place for every route that answers with a ticket
    row = reader.query_one("SELECT * FROM tickets WHERE id = ?", (row["id"],)) or row
    batch = TicketBatch(reader, [row])
    tid = str(row["id"])
    envelope, markdown = body_out(row["body_json"])
    attachments = reader.query(
        "SELECT * FROM attachments WHERE ticket_id = ? AND deleted_at IS NULL ORDER BY rowid",
        (tid,),
    )
    links = [
        LinkOut(
            id=ln["id"],
            ticket_id=tid,
            type=ln["type"],
            ref=ln["ref"],
            url=ln["url"],
            title=ln["title"],
            status=ln["status"],
            fetched_at=ln["fetched_at"],
            fetch_error=ln["fetch_error"],
            added_by=batch.lookup.require_principal(ln["added_by"]),
            created_at=ln["created_at"],
        )
        for ln in batch.links[tid]
    ]
    used = reader.query_one(
        "SELECT template_name, template_version FROM ticket_template_use WHERE ticket_id = ?",
        (tid,),
    )
    return Ticket(
        **batch._common(row),
        checklists=checklists_out(reader, batch.lookup, tid),
        template=None
        if used is None
        else TemplateUse(name=used["template_name"], version=used["template_version"]),
        links=links,
        project=batch.lookup.project(row["project_id"]),
        created_at=row["created_at"],
        closed_at=row["closed_at"],
        body=envelope,  # type: ignore[arg-type]
        body_markdown=markdown,
        attachments=attachments_out(
            attachments,
            outside.written(
                reader, ((a["id"], tid, a["uploader_id"], a["created_at"]) for a in attachments)
            ),
            removal.facts(reader, attachments, _who(principal)),
        ),
        stall_detail=batch.stall_detail(row),
        created_by=batch.lookup.require_principal(row["created_by"]),
        seed_id=row["seed_id"],
        archived_at=row["archived_at"],
        ready_for_deploy=is_ready(reader, row),
        release=release_refs(reader, [tid]).get(tid),
        blocked_by=_relations(reader, blockers_of(reader, tid)),
        blocking=_relations(reader, blocking_of(reader, row)),
        rule_overrides=rule_overrides_out(reader, tid),
    )


def _who(principal: Principal | None) -> removal.Who | None:
    return None if principal is None else removal.who_of(principal)


def _in_archived_projects(reader: Reader, ticket_ids: set[str]) -> set[str]:
    if not ticket_ids:
        return set()
    ids = sorted(ticket_ids)
    rows = reader.query(
        "SELECT t.id FROM tickets t JOIN projects p ON p.id = t.project_id"  # noqa: S608
        f" WHERE p.archived_at IS NOT NULL AND t.id IN ({_marks(ids)})",
        tuple(ids),
    )
    return {str(r["id"]) for r in rows}


def _of_a_question_card(reader: Reader, comment_ids: list[str]) -> set[str]:
    """A question, an answer, or the comment crewhub makes of both. The card and these comments
    repeat each other's words, so deleting one would not take the words away: the page has no
    button for it (CL-966). The route has no such rule."""
    if not comment_ids:
        return set()
    marks = _marks(comment_ids)
    rows = reader.query(
        f"SELECT question_comment_id AS id FROM ticket_grill WHERE question_comment_id IN ({marks})"  # noqa: S608
        f" UNION SELECT answer_comment_id FROM ticket_grill WHERE answer_comment_id IN ({marks})"
        f" UNION SELECT comment_id FROM grill_summaries WHERE comment_id IN ({marks})",
        (*comment_ids, *comment_ids, *comment_ids),
    )
    return {str(r["id"]) for r in rows}


def comments_out(
    reader: Reader, rows: list[sqlite3.Row], principal: Principal | None = None
) -> list[CommentOut]:
    lookup = Lookup(reader)
    who = _who(principal)
    archived = _in_archived_projects(reader, {str(r["ticket_id"]) for r in rows})
    of_a_card = _of_a_question_card(reader, [str(r["id"]) for r in rows])
    by_comment: dict[str, list[sqlite3.Row]] = {}
    if rows:
        ids = [str(r["id"]) for r in rows]
        for att in reader.query(
            f"SELECT * FROM attachments WHERE comment_id IN ({_marks(ids)})"  # noqa: S608
            " AND deleted_at IS NULL ORDER BY rowid",
            tuple(ids),
        ):
            by_comment.setdefault(str(att["comment_id"]), []).append(att)
    texts = outside.written(
        reader,
        (
            (r["id"], r["ticket_id"], r["author_id"], r["edited_at"] or r["created_at"])
            for r in rows
        ),
    )
    files = outside.written(
        reader,
        (
            (a["id"], r["ticket_id"], a["uploader_id"], a["created_at"])
            for r in rows
            for a in by_comment.get(str(r["id"]), [])
        ),
    )
    facts = removal.facts(reader, [a for r in by_comment.values() for a in r], who)
    can_erase = (
        comment_erase.offered(reader, rows)
        if principal is not None and comment_erase.may(principal)
        else {}
    )
    out: list[CommentOut] = []
    for row in rows:
        body: dict[str, Any] | None = None
        markdown: str | None = None
        erased = lookup.erased(row["body_json"])
        if row["deleted_at"] is None and row["body_json"] is not None and erased is None:
            body = json.loads(row["body_json"])
            if row["kind"] == "normal" and body is not None:
                markdown = doc_to_markdown(body.get("doc"))
        out.append(
            CommentOut(
                id=row["id"],
                ticket_id=row["ticket_id"],
                parent_id=row["parent_id"],
                root_id=row["root_id"],
                author=lookup.require_principal(row["author_id"]),
                kind=row["kind"],
                system_code=row["system_code"],
                delivery_id=row["delivery_id"],
                body=body,  # type: ignore[arg-type]
                body_markdown=markdown,
                from_outside=str(row["id"]) in texts,
                attachments=attachments_out(by_comment.get(str(row["id"]), []), files, facts),
                created_at=row["created_at"],
                edited_at=row["edited_at"],
                deleted_at=row["deleted_at"],
                seq=row["seq"] if "seq" in row.keys() else None,  # noqa: SIM118 (a sqlite3.Row)
                can_delete=who is not None
                and row["deleted_at"] is None
                and erased is None
                and str(row["ticket_id"]) not in archived
                and str(row["id"]) not in of_a_card
                and may_delete(row, who.id, who.is_admin),
                erased=erased,
                can_erase=None
                if str(row["ticket_id"]) in archived
                else can_erase.get(str(row["id"])),
            )
        )
    return out


def envelopes(
    reader: Reader, rows: Iterable[sqlite3.Row], public_url: str, *, viewer_id: str
) -> list[Envelope]:
    """`events` rows to wire envelopes, as this reader gets them; recipients come from the event's
    deliveries."""
    rows = list(rows)
    lookup = Lookup(reader)
    recipients: dict[int, list[str]] = {}
    if rows:
        seqs = [r["seq"] for r in rows]
        for d in reader.query(
            f"SELECT event_seq, recipient_id FROM deliveries WHERE event_seq IN ({_marks(seqs)})"  # noqa: S608
            " ORDER BY created_at",
            tuple(seqs),
        ):
            recipients.setdefault(int(d["event_seq"]), []).append(str(d["recipient_id"]))
    tickets: Mapping[str, sqlite3.Row] = {}
    ticket_ids = sorted({str(r["ticket_id"]) for r in rows if r["ticket_id"] is not None})
    if ticket_ids:
        tickets = {
            str(t["id"]): t
            for t in reader.query(
                f"SELECT id, key, title FROM tickets WHERE id IN ({_marks(ticket_ids)})",  # noqa: S608
                tuple(ticket_ids),
            )
        }
    marked = outside.tickets(reader, ticket_ids)
    history = reads_history(reader, viewer_id)
    out: list[Envelope] = []
    for row in rows:
        payload = sent_payload(row, history=history)
        ticket = tickets.get(str(row["ticket_id"])) if row["ticket_id"] is not None else None
        if ticket is not None and "commentId" in payload:
            payload["url"] = f"{public_url.rstrip('/')}/t/{ticket['key']}#c-{payload['commentId']}"
        actor = lookup.require_principal(row["actor_id"])
        out.append(
            Envelope(
                seq=row["seq"],
                ts=row["ts"],
                type=row["type"],
                project=None if row["project_id"] is None else lookup.project(row["project_id"]),
                ticket=None
                if ticket is None
                else TicketRef(
                    id=ticket["id"],
                    key=ticket["key"],
                    title=ticket["title"],
                    from_outside=str(ticket["id"]) in marked,
                ),
                actor=ActorRef(id=actor.id, kind=actor.kind),
                recipient_ids=recipients.get(int(row["seq"]), []),
                payload=payload,
            )
        )
    return out


def delivery_out(row: sqlite3.Row) -> DeliveryOut:
    return DeliveryOut(
        id=row["id"],
        event_seq=row["event_seq"],
        recipient_id=row["recipient_id"],
        ticket_id=row["ticket_id"],
        dm_message_id=row["dm_message_id"],
        lane_alert_id=row["lane_alert_id"],
        report_id=row["report_id"],
        report_comment_id=row["report_comment_id"],
        scheduled_run_id=row["scheduled_run_id"],
        comment_id=row["comment_id"],
        reason=row["reason"],
        state=row["state"],
        attempts=row["attempts"],
        attempt_id=row["attempt_id"],
        attempted_session=row["attempted_session"],
        lease_until=row["lease_until"],
        next_attempt_at=row["next_attempt_at"],
        last_error=row["last_error"],
        seen_at=row["seen_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
