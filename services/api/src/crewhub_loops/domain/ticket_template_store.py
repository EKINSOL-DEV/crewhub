"""The ticket templates as data (CL-369 part 2): the store, the seed and the resolve.

`config/ticket-templates.json` is only the STARTER SET: it is read (a) once, by the seed on the
first start after migration 068 (a `meta` flag), and (b) by "Add starter templates", which inserts
the ones whose name is missing and never overwrites an edited one. It is never read at request time.
`config/project-types.json` stays a closed file (a type carries skills, which are code); only its
template ASSIGNMENTS are data (`ticket_template_assignments`).

A template body is the ticket editor's own envelope, sanitised by the ticket profile (no attachment,
64 KiB), with 1 to 12 level-2 headings (the sections), unique and plain. A hint belongs to a live
heading; the others are dropped on save. Every change is ONE transaction: the row, the revision of
the state it replaced, the audit entry (names and versions, never the body).
"""

import json
import logging
import re
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.richtext import RichBody
from crewhub_loops.contracts.ticket_templates import (
    TemplateRevisionOut,
    TemplateSectionOut,
    TicketTemplateFull,
    TicketTemplateOut,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit
from crewhub_loops.domain import ticket_templates as starter_file
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.richtext.profiles import BODY_KINDS, TICKET
from crewhub_loops.richtext.sanitize import (
    RichTextError,
    refuse_attachments,
    sanitize_envelope,
    to_api_error,
)
from crewhub_loops.timeutil import now_iso

logger = logging.getLogger(__name__)
SEEDED_KEY = "ticket_templates_seeded"
KINDS = ("task", "feature", "bug", "question", "grill")
MAX_SECTIONS = 12
TITLE_MAX = 60
HINT_MAX = 160
TEMPLATE_KIND = BODY_KINDS["ticket_template"]
_SYSTEM = "system"


_REFUSE_ATTACHMENTS = refuse_attachments(TEMPLATE_KIND)


def _invalid(field: str, why: str) -> ApiError:
    return ApiError("validation_error", why, {"field": field})


def _slug(title: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:23].strip("-") or "section"
    if not base[0].isalpha():
        base = "s-" + base
    found, n = base, 2
    while found in taken:
        found, n = f"{base[: 23 - len(str(n)) - 1]}-{n}", n + 1
    taken.add(found)
    return found


def headings(doc: Mapping[str, Any]) -> list[str]:
    """The text of the level-2 headings at the top of a document: the sections."""
    found: list[str] = []
    for node in doc.get("content") or []:
        if node.get("type") == "heading" and (node.get("attrs") or {}).get("level") == 2:
            found.append("".join(c.get("text", "") for c in node.get("content") or []).strip())
    return found


def has_nested_heading(doc: Mapping[str, Any]) -> bool:
    """A heading anywhere BELOW the top level (in a quote, a list, a table ...): it would be a
    section that the checks and the CLI's sections never see, so it is refused outright."""
    stack = [c for node in doc.get("content") or [] for c in node.get("content") or []]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if node.get("type") == "heading":
            return True
        stack.extend(node.get("content") or [])
    return False


def clean(
    body: RichBody, hints: Mapping[str, str], kinds: list[str]
) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """The sanitised envelope, the hints of the LIVE headings and the kinds in their fixed order."""
    try:
        result = sanitize_envelope(
            body.model_dump(mode="json"),
            hook=_REFUSE_ATTACHMENTS,
            profile=TEMPLATE_KIND.profile,
        )
    except RichTextError as exc:
        raise to_api_error(exc) from exc
    envelope = result.envelope
    if envelope is None:
        raise _invalid("body", "A template has at least one section")
    if has_nested_heading(envelope["doc"]):
        raise _invalid(
            "body", "A heading belongs at the top level: not inside a list, a quote or a table"
        )
    titles = headings(envelope["doc"])
    if not 1 <= len(titles) <= MAX_SECTIONS:
        raise _invalid("body", f"A template has 1 to {MAX_SECTIONS} sections (level 2 headings)")
    if any(not t or len(t) > TITLE_MAX or not t.isprintable() for t in titles):
        raise _invalid("body", f"A section title is 1 to {TITLE_MAX} plain characters")
    if len(set(titles)) != len(titles):
        raise _invalid("body", "Two sections have the same title")
    kept: dict[str, str] = {}
    for heading, hint in hints.items():
        if heading not in titles:
            continue  # a hint of a heading that is gone is dropped
        if not hint or len(hint) > HINT_MAX or not hint.isprintable():
            raise _invalid("hints", f"A hint is 1 to {HINT_MAX} plain characters")
        kept[heading] = hint
    return envelope, kept, [k for k in KINDS if k in kinds]


def _sections(envelope: Mapping[str, Any], hints: Mapping[str, str]) -> list[TemplateSectionOut]:
    taken: set[str] = set()
    return [
        TemplateSectionOut(id=_slug(t, taken), title=t, hint=hints.get(t))
        for t in headings(envelope["doc"])
    ]


def _used_by(reader: Any, name: str) -> list[str]:
    rows = reader.query(
        "SELECT DISTINCT project_type FROM ticket_template_assignments WHERE template_name = ?"
        " AND project_type <> '' ORDER BY project_type",
        (name,),
    )
    return [r["project_type"] for r in rows]


def _out(reader: Any, row: sqlite3.Row) -> TicketTemplateOut:
    envelope, hints = json.loads(row["body_json"]), json.loads(row["hints_json"])
    return TicketTemplateOut(
        name=row["name"],
        label=row["label"],
        sections=_sections(envelope, hints),
        kinds=json.loads(row["kinds_json"]),
        archived=row["archived_at"] is not None,
        version=row["version"],
        used_by=_used_by(reader, row["name"]),
    )


def _full(reader: Any, row: sqlite3.Row) -> TicketTemplateFull:
    out = _out(reader, row)
    revisions = reader.query(
        "SELECT version, actor_id, ts FROM ticket_template_revisions WHERE template_name = ?"
        " ORDER BY id DESC",
        (row["name"],),
    )
    return TicketTemplateFull(
        **out.model_dump(),
        body=RichBody.model_validate(json.loads(row["body_json"])),
        hints=json.loads(row["hints_json"]),
        revisions=[
            TemplateRevisionOut(version=r["version"], actor_id=r["actor_id"], ts=r["ts"])
            for r in revisions
        ],
    )


def _row(reader: Any, name: str) -> sqlite3.Row:
    row = reader.query_one("SELECT * FROM ticket_templates WHERE name = ?", (name,))
    if row is None:
        raise ApiError("not_found", "Ticket template not found")
    return row  # type: ignore[no-any-return]


def list_templates(db: Database, *, archived: bool = False) -> list[TicketTemplateOut]:
    where = "" if archived else " WHERE archived_at IS NULL"
    rows = db.query(f"SELECT * FROM ticket_templates{where} ORDER BY rowid")  # noqa: S608
    return [_out(db, r) for r in rows]


def get_template(db: Database, name: str) -> TicketTemplateFull:
    return _full(db, _row(db, name))


def _revision(tx: Tx, row: sqlite3.Row, actor_id: str) -> None:
    tx.execute(
        "INSERT INTO ticket_template_revisions (template_name, version, actor_id, ts, label,"
        " kinds_json, body_json, hints_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            row["name"],
            row["version"],
            actor_id,
            now_iso(),
            row["label"],
            row["kinds_json"],
            row["body_json"],
            row["hints_json"],
        ),
    )


def _insert(
    tx: Tx,
    name: str,
    label: str,
    kinds: list[str],
    envelope: dict[str, Any],
    hints: dict[str, str],
    actor_id: str,
) -> None:
    now = now_iso()
    tx.execute(
        "INSERT INTO ticket_templates (name, label, kinds_json, body_json, hints_json, version,"
        " created_by, created_at, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
        (name, label, dumps(kinds), dumps(envelope), dumps(hints), actor_id, now, actor_id, now),
    )


def insert_clean_in_tx(
    tx: Tx,
    *,
    actor_id: str,
    name: str,
    label: str,
    kinds: list[str],
    envelope: dict[str, Any],
    hints: dict[str, str],
) -> None:
    """A NEW template from a body that `clean` already checked, inside the caller's transaction (the
    import of a file). No audit entry of its own: the caller writes the one for the whole step."""
    if tx.query_one("SELECT 1 FROM ticket_templates WHERE name = ?", (name,)) is not None:
        raise ApiError("exists", "A template with this name exists", {"field": "name"})
    _insert(tx, name, label, kinds, envelope, hints, actor_id)


def replace_clean_in_tx(
    tx: Tx,
    *,
    actor_id: str,
    name: str,
    label: str,
    kinds: list[str],
    envelope: dict[str, Any],
    hints: dict[str, str],
) -> None:
    """Replace an existing template with a body that `clean` already checked (an archived one comes
    back): the old state is kept as a revision, the version goes up. No audit entry of its own."""
    old = _row(tx, name)
    _revision(tx, old, actor_id)
    tx.execute(
        "UPDATE ticket_templates SET label = ?, kinds_json = ?, body_json = ?, hints_json = ?,"
        " version = version + 1, archived_at = NULL, updated_by = ?, updated_at = ? WHERE name = ?",
        (label, dumps(kinds), dumps(envelope), dumps(hints), actor_id, now_iso(), name),
    )


def create_template(
    db: Database,
    bus: Bus,
    *,
    actor_id: str,
    name: str,
    label: str,
    kinds: list[str],
    body: RichBody,
    hints: Mapping[str, str],
) -> TicketTemplateFull:
    envelope, kept, ordered = clean(body, hints, kinds)
    with write_tx(db, bus) as tx:
        if tx.query_one("SELECT 1 FROM ticket_templates WHERE name = ?", (name,)) is not None:
            raise ApiError("exists", "A template with this name exists", {"field": "name"})
        _insert(tx, name, label, ordered, envelope, kept, actor_id)
        audit.record(
            tx,
            actor_id=actor_id,
            action="ticket_template.create",
            target_id=name,
            evidence={"name": name, "version": 1},
            outcome="created",
        )
        return _full(tx, _row(tx, name))


def update_template(
    db: Database,
    bus: Bus,
    *,
    actor_id: str,
    name: str,
    version: int,
    label: str,
    kinds: list[str],
    body: RichBody,
    hints: Mapping[str, str],
) -> TicketTemplateFull:
    envelope, kept, ordered = clean(body, hints, kinds)
    with write_tx(db, bus) as tx:
        old = _row(tx, name)
        if old["version"] != version:
            raise ApiError(
                "version_conflict", "The template changed since it was loaded", status=409
            )
        changed = [
            field
            for field, before, after in (
                ("label", old["label"], label),
                ("kinds", json.loads(old["kinds_json"]), ordered),
                ("body", json.loads(old["body_json"]), envelope),
                ("hints", json.loads(old["hints_json"]), kept),
            )
            if before != after
        ]
        if not changed:
            return _full(tx, old)
        _revision(tx, old, actor_id)
        tx.execute(
            "UPDATE ticket_templates SET label = ?, kinds_json = ?, body_json = ?, hints_json = ?,"
            " version = version + 1, updated_by = ?, updated_at = ? WHERE name = ?",
            (label, dumps(ordered), dumps(envelope), dumps(kept), actor_id, now_iso(), name),
        )
        audit.record(
            tx,
            actor_id=actor_id,
            action="ticket_template.update",
            target_id=name,
            evidence={"name": name, "version": old["version"] + 1, "changed": changed},
            outcome="updated",
        )
        return _full(tx, _row(tx, name))


def archive_template(db: Database, bus: Bus, *, actor_id: str, name: str) -> TicketTemplateFull:
    with write_tx(db, bus) as tx:
        old = _row(tx, name)
        if old["archived_at"] is not None:
            return _full(tx, old)
        types = _used_by(tx, name)
        if types:
            raise ApiError(
                "template_assigned",
                "The template is assigned to a project type: assign another one first",
                {"types": types},
                status=409,
            )
        _revision(tx, old, actor_id)
        tx.execute(
            "UPDATE ticket_templates SET archived_at = ?, version = version + 1, updated_by = ?,"
            " updated_at = ? WHERE name = ?",
            (now_iso(), actor_id, now_iso(), name),
        )
        audit.record(
            tx,
            actor_id=actor_id,
            action="ticket_template.archive",
            target_id=name,
            evidence={"name": name, "version": old["version"] + 1},
            outcome="archived",
        )
        return _full(tx, _row(tx, name))


def restore_template(db: Database, bus: Bus, *, actor_id: str, name: str) -> TicketTemplateFull:
    with write_tx(db, bus) as tx:
        old = _row(tx, name)
        if old["archived_at"] is None:
            return _full(tx, old)
        _revision(tx, old, actor_id)
        tx.execute(
            "UPDATE ticket_templates SET archived_at = NULL, version = version + 1, updated_by = ?,"
            " updated_at = ? WHERE name = ?",
            (actor_id, now_iso(), name),
        )
        audit.record(
            tx,
            actor_id=actor_id,
            action="ticket_template.restore",
            target_id=name,
            evidence={"name": name, "version": old["version"] + 1},
            outcome="restored",
        )
        return _full(tx, _row(tx, name))


def _starter_body(template: Any) -> tuple[dict[str, Any], dict[str, str]]:
    """The envelope and the hints of a starter (file) template: a heading and an empty bullet per
    section."""
    content: list[dict[str, Any]] = []
    hints: dict[str, str] = {}
    for s in template.sections:
        content.append(
            {
                "type": "heading",
                "attrs": {"level": 2},
                "content": [{"type": "text", "text": s.title}],
            }
        )
        content.append(
            {
                "type": "bulletList",
                "content": [{"type": "listItem", "content": [{"type": "paragraph"}]}],
            }
        )
        if s.hint:
            hints[s.title] = s.hint
    return {"v": 1, "profile": TICKET.name, "doc": {"type": "doc", "content": content}}, hints


def _restore_assignments(tx: Tx, file_names: Mapping[str, str]) -> int:
    """For every type of the project-types file that has NO assignment at all: its `ticketTemplate`
    as the default and one row for every kind that template fits (a live template only). A type
    that has any row was set by a person (or seeded), and a type a person has set at all (even
    to nothing: `ticket_template_type_marks`, CL-374) is never touched."""
    made = 0
    for ident, name in file_names.items():
        if tx.query_one(
            "SELECT 1 FROM ticket_template_assignments WHERE project_type = ?", (ident,)
        ) or tx.query_one(
            "SELECT 1 FROM ticket_template_type_marks WHERE project_type = ?", (ident,)
        ):
            continue
        row = tx.query_one(
            "SELECT kinds_json FROM ticket_templates WHERE name = ? AND archived_at IS NULL",
            (name,),
        )
        if row is None:
            continue
        for kind in ["*", *json.loads(row["kinds_json"])]:
            made += tx.execute(
                "INSERT OR IGNORE INTO ticket_template_assignments"
                " (project_type, kind, template_name) VALUES (?, ?, ?)",
                (ident, kind, name),
            ).rowcount
    return made


def _add_starters(
    tx: Tx,
    *,
    actor_id: str,
    starters: Mapping[str, Any],
    file_names: Mapping[str, str],
) -> tuple[list[str], list[str]]:
    added: list[str] = []
    kept: list[str] = []
    for name, template in starters.items():
        if tx.query_one("SELECT 1 FROM ticket_templates WHERE name = ?", (name,)) is not None:
            kept.append(name)
            continue
        envelope, hints = _starter_body(template)
        _insert(tx, name, template.label, list(template.kinds), envelope, hints, actor_id)
        added.append(name)
    assigned = _restore_assignments(tx, file_names)
    if added or assigned:
        audit.record(
            tx,
            actor_id=actor_id,
            action="ticket_template.starters",
            target_id="ticket-templates",
            evidence={"added": added, "assigned": assigned},
            outcome="added",
        )
    return added, kept


def _sources(config_dir: Path) -> tuple[dict[str, Any], dict[str, str]] | None:
    """BOTH starter sources, read: the templates and the project types' assignments. None when
    either could not be read (a missing or damaged file), so nothing is half done."""
    from crewhub_loops.domain import project_types as types_file

    templates = starter_file.read_templates_checked(config_dir)
    names = types_file.file_template_names_checked(config_dir)
    if not templates or names is None:
        return None
    return {t.name: t for t in templates}, names


def add_starters(
    db: Database, bus: Bus | None, *, actor_id: str, config_dir: Path
) -> tuple[list[str], list[str]]:
    """ "Add starter templates": insert the starter templates whose name is missing, and the
    assignments of a project type that has none. An existing template (edited or archived) and an
    existing assignment are never touched. Returns (added, kept). 409 when a file cannot be read."""
    sources = _sources(config_dir)
    if sources is None:
        raise ApiError(
            "starters_unreadable",
            "The starter files could not be read: nothing was added",
            status=409,
        )
    with write_tx(db, bus) as tx:
        return _add_starters(tx, actor_id=actor_id, starters=sources[0], file_names=sources[1])


def seed(db: Database, bus: Bus | None, config_dir: Path) -> bool:
    """The first start after migration 068: the file's templates and the types' assignments, ONCE.
    The `meta` flag is written in the same transaction as the inserts and checked inside it, and
    ONLY when BOTH files were read (a damaged file leaves the flag unset, so a repaired file seeds
    on the next start). Never again afterwards: an edit or an archive is never undone by a
    restart. True when it ran."""
    if db.query_one("SELECT 1 FROM meta WHERE key = ?", (SEEDED_KEY,)) is not None:
        return False
    sources = _sources(config_dir)
    if sources is None:
        logger.error("ticket template seed: a starter file could not be read; nothing seeded")
        return False
    with write_tx(db, bus) as tx:
        if tx.query_one("SELECT 1 FROM meta WHERE key = ?", (SEEDED_KEY,)) is not None:
            return False
        _add_starters(tx, actor_id=_SYSTEM, starters=sources[0], file_names=sources[1])
        tx.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES (?, '1', ?)", (SEEDED_KEY, now_iso())
        )
        return True


# -- the assignments of a project type -----------------------------------------------------------


def assignments(reader: Any, type_id: str) -> dict[str, str]:
    rows = reader.query(
        "SELECT kind, template_name FROM ticket_template_assignments WHERE project_type = ?"
        " ORDER BY kind",
        (type_id,),
    )
    return {r["kind"]: r["template_name"] for r in rows}


def assign_in_tx(
    tx: Tx, *, actor_id: str, type_id: str, mapping: Mapping[str, str], audited: bool = True
) -> dict[str, str]:
    """`assign` inside the caller's transaction (a made project type is created together with its
    assignments).
    """
    for kind in mapping:
        if kind != "*" and kind not in KINDS:
            raise _invalid("templates", f"{kind!r} is not a ticket kind or '*'")
    for name in mapping.values():
        row = tx.query_one("SELECT archived_at FROM ticket_templates WHERE name = ?", (name,))
        if row is None:
            raise _invalid("templates", f"No ticket template {name!r}")
        if row["archived_at"] is not None:
            raise ApiError(
                "template_archived",
                f"The template {name!r} is archived",
                {"name": name},
                status=409,
            )
    # a person has now said what this type uses, an empty answer included: 'starters' never
    # decides it again
    tx.execute(
        "INSERT INTO ticket_template_type_marks (project_type, set_by, set_at)"
        " VALUES (?, ?, ?) ON CONFLICT(project_type)"
        " DO UPDATE SET set_by = excluded.set_by, set_at = excluded.set_at",
        (type_id, actor_id, now_iso()),
    )
    before = assignments(tx, type_id)
    if before == dict(mapping):
        return before
    tx.execute("DELETE FROM ticket_template_assignments WHERE project_type = ?", (type_id,))
    for kind, name in mapping.items():
        tx.execute(
            "INSERT INTO ticket_template_assignments (project_type, kind, template_name)"
            " VALUES (?, ?, ?)",
            (type_id, kind, name),
        )
    if audited:
        audit.record(
            tx,
            actor_id=actor_id,
            action="ticket_template.assign",
            target_id=f"type-{type_id}",
            evidence={"projectType": type_id, "before": before, "after": dict(mapping)},
            outcome="assigned",
        )
    return dict(mapping)


def assign(
    db: Database, bus: Bus, *, actor_id: str, type_id: str, mapping: Mapping[str, str]
) -> dict[str, str]:
    """Replace ALL of one type's assignments in one transaction. `"*"` is the default, a ticket
    kind is
    for that kind. A template must be live (exists, not archived)."""
    with write_tx(db, bus) as tx:
        return assign_in_tx(tx, actor_id=actor_id, type_id=type_id, mapping=mapping)


def resolve(
    db: Database, type_id: str | None, kind: str
) -> tuple[TicketTemplateFull | None, str | None]:
    """The template a new ticket of `kind` in a project of `type_id` starts from: (type, kind), else
    (type, '*'), else none. An archived template is never offered."""
    if not type_id:
        return None, None
    for key, via in ((kind, "kind"), ("*", "default")):
        row = db.query_one(
            "SELECT t.* FROM ticket_template_assignments a JOIN ticket_templates t"
            " ON t.name = a.template_name WHERE a.project_type = ? AND a.kind = ?"
            " AND t.archived_at IS NULL",
            (type_id, key),
        )
        if row is not None:
            return _full(db, row), via
    return None, None
