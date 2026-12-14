"""Project types a person makes (CL-377 S1), next to the closed list of built-in ones.

The built-in types stay in `config/project-types.json` (`domain/project_types.py`): read-only, a
reviewed commit. A MADE type is a row of `project_types_made`: a label, an explainer and skills,
chosen ONLY from the folders of `skills/` that exist (the reviewed skills; nothing here can add
a skill). `all_types` is the one merged list every reader uses (the list route, the project's
type check).

  * a made id may not equal a file id (409 `exists`); if a later release adds a file type with
    that id, the file wins and the made one is left out of the list;
  * archiving hides a type for NEW projects only: the projects that have it, its template
    assignments and `resolve` are untouched (they read `ticket_template_assignments`);
  * a skill that disappears later stays named and the type stays listed, with the name in
    `missing_skills` (a warning, never a hidden type);
  * every change is ONE transaction: the row, the revision of the state it replaced, the audit
    entry (ids, versions and field names, never the text).
"""

import json
import re
import sqlite3
from collections.abc import Mapping
from pathlib import Path

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.project_types import ProjectTypeOut, SkillOut
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit
from crewhub_loops.domain import project_types as file_types
from crewhub_loops.domain import ticket_template_store as templates
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx, dumps, write_tx
from crewhub_loops.textsafe import BAD_CHARS
from crewhub_loops.timeutil import now_iso

MAX_SKILLS = 20
_SKILL = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


def _invalid(field: str, why: str) -> ApiError:
    return ApiError("validation_error", why, {"field": field})


def _plain(text: str, field: str, low: int, high: int) -> str:
    clean = text.strip()
    if not low <= len(clean) <= high or BAD_CHARS.search(clean) or not clean.isprintable():
        raise _invalid(field, f"Use {low} to {high} plain characters")
    return clean


def skill_names(skills_dir: Path) -> list[str]:
    """The reviewed skills that exist: the folders of `skills/` with a plain name."""
    try:
        return sorted(
            p.name for p in skills_dir.iterdir() if p.is_dir() and _SKILL.fullmatch(p.name)
        )
    except OSError:
        return []


# The one line on each reviewed skill: approved here, in code review, with the skill; never read
# from the skill's own files at request time. A skill folder that is not listed says nothing.
SKILL_SUMMARIES: Mapping[str, str] = {
    "crewhub-lead": "The crewhub lead: changes agents and projects when a person asks.",
    "crewhub-project-lead": "A project lead: plans and reports on its tickets.",
    "crewhub-plugin": "How to make a crewhub plugin.",
}


def list_skills(skills_dir: Path) -> list[SkillOut]:
    """Names of the reviewed skills (folders of `skills/`) and their approved lines. No skill file
    is read."""
    return [SkillOut(name=n, summary=SKILL_SUMMARIES.get(n, "")) for n in skill_names(skills_dir)]


def _clean_skills(skills: list[str], skills_dir: Path) -> list[str]:
    have = set(skill_names(skills_dir))
    out: list[str] = []
    for name in skills:
        if name not in have:
            raise _invalid("skills", f"No reviewed skill {name!r} on this crewhub")
        if name not in out:
            out.append(name)
    if len(out) > MAX_SKILLS:
        raise _invalid("skills", f"At most {MAX_SKILLS} skills")
    return out


def _used_by(reader: Reader, type_id: str) -> int:
    row = reader.query_one("SELECT count(*) AS n FROM projects WHERE type = ?", (type_id,))
    return int(row["n"]) if row is not None else 0


def _out(reader: Reader, row: sqlite3.Row, skills_dir: Path) -> ProjectTypeOut:
    named = json.loads(row["skills_json"])
    have = set(skill_names(skills_dir))
    found = templates.assignments(reader, str(row["id"]))
    return ProjectTypeOut(
        id=row["id"],
        label=row["label"],
        explainer=row["explainer"],
        skills=[s for s in named if s in have],
        ticket_template=found.get("*", ""),
        templates=found,
        source="made",
        archived=row["archived_at"] is not None,
        version=int(row["version"]),
        used_by=_used_by(reader, str(row["id"])),
        missing_skills=[s for s in named if s not in have],
    )


def all_types(
    reader: Reader, config_dir: Path, skills_dir: Path, *, archived: bool = False
) -> list[ProjectTypeOut]:
    """The built-in types (file order), then the made ones (by label). Archived made types only
    when asked.
    """
    built = file_types.read_project_types(config_dir, skills_dir)
    taken = set(file_types.reserved_ids(config_dir))  # every built-in id, skills present or not
    out = [
        t.model_copy(
            update={
                "templates": (found := templates.assignments(reader, t.id)),
                "ticket_template": found.get("*", ""),
                "used_by": _used_by(reader, t.id),
            }
        )
        for t in built
    ]
    rows = reader.query("SELECT * FROM project_types_made ORDER BY label COLLATE NOCASE, id")
    out += [
        _out(reader, r, skills_dir)
        for r in rows
        if r["id"] not in taken and (archived or r["archived_at"] is None)
    ]
    return out


def selectable_ids(reader: Reader, config_dir: Path, skills_dir: Path) -> frozenset[str]:
    """The ids a NEW project may take: the built-in types and the live made ones."""
    return frozenset(t.id for t in all_types(reader, config_dir, skills_dir))


def get_type(reader: Reader, config_dir: Path, skills_dir: Path, type_id: str) -> ProjectTypeOut:
    found = next(
        (t for t in all_types(reader, config_dir, skills_dir, archived=True) if t.id == type_id),
        None,
    )
    if found is None:
        raise ApiError("not_found", "Project type not found")
    return found


def _revision(tx: Tx, row: sqlite3.Row, actor_id: str) -> None:
    tx.execute(
        "INSERT INTO project_type_revisions (type_id, version, actor_id, ts, label, explainer,"
        " skills_json, archived_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            row["id"],
            row["version"],
            actor_id,
            now_iso(),
            row["label"],
            row["explainer"],
            row["skills_json"],
            row["archived_at"],  # whether the state it replaced was archived
        ),
    )


def _row(tx: Tx, type_id: str) -> sqlite3.Row:
    row = tx.query_one("SELECT * FROM project_types_made WHERE id = ?", (type_id,))
    if row is None:
        raise ApiError("not_found", "Project type not found")
    return row


def _require_made(config_dir: Path, type_id: str) -> None:
    if type_id in file_types.reserved_ids(config_dir):
        raise ApiError("builtin_type", "A built-in type is not edited: duplicate it", status=409)


def insert_made_in_tx(
    tx: Tx,
    *,
    actor_id: str,
    type_id: str,
    label: str,
    explainer: str,
    skills: list[str],
    now: str | None = None,
) -> None:
    """A NEW made type from values that are already checked, inside the caller's transaction.
    `now`: the moment the caller took (`create_type` takes it before the transaction); without it
    the moment is taken here, after the duplicate check, as the importer's calls always did."""
    if tx.query_one("SELECT 1 FROM project_types_made WHERE id = ?", (type_id,)) is not None:
        raise ApiError("exists", "A project type with this name exists", {"field": "id"})
    now = now or now_iso()
    tx.execute(
        "INSERT INTO project_types_made (id, label, explainer, skills_json, version,"
        " created_by, created_at, updated_by, updated_at) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)",
        (type_id, label, explainer, dumps(skills), actor_id, now, actor_id, now),
    )


def replace_made_in_tx(
    tx: Tx, *, actor_id: str, type_id: str, label: str, explainer: str, skills: list[str]
) -> None:
    """Replace a made type's content (checked values): the state it had is kept as a revision and
    the version goes up (an archived type is live again). No audit entry of its own."""
    _revision(tx, _row(tx, type_id), actor_id)
    tx.execute(
        "UPDATE project_types_made SET label = ?, explainer = ?, skills_json = ?,"
        " version = version + 1, archived_at = NULL, updated_by = ?, updated_at = ? WHERE id = ?",
        (label, explainer, dumps(skills), actor_id, now_iso(), type_id),
    )


def clean_fields(
    label: str, explainer: str, skills: list[str], skills_dir: Path
) -> tuple[str, str, list[str]]:
    """The checks a made type's text and skills pass, for the editor and for an import alike."""
    return (
        _plain(label, "label", 1, 40),
        _plain(explainer, "explainer", 1, 400),
        _clean_skills(skills, skills_dir),
    )


def create_type(
    db: Database,
    bus: Bus,
    *,
    actor_id: str,
    config_dir: Path,
    skills_dir: Path,
    type_id: str,
    label: str,
    explainer: str,
    skills: list[str],
    mapping: Mapping[str, str],
) -> ProjectTypeOut:
    label, explainer, named = clean_fields(label, explainer, skills, skills_dir)
    if type_id in file_types.reserved_ids(config_dir):
        raise ApiError("exists", "A built-in type has this name", {"field": "id"})
    now = now_iso()  # taken before the transaction, as the inline INSERT did
    with write_tx(db, bus) as tx:
        insert_made_in_tx(
            tx,
            actor_id=actor_id,
            type_id=type_id,
            label=label,
            explainer=explainer,
            skills=named,
            now=now,
        )
        if mapping:
            templates.assign_in_tx(tx, actor_id=actor_id, type_id=type_id, mapping=mapping)
        audit.record(
            tx,
            actor_id=actor_id,
            action="project_type.create",
            target_id=type_id,
            evidence={"id": type_id, "version": 1, "skills": named},
            outcome="created",
        )
        return _out(tx, _row(tx, type_id), skills_dir)


def update_type(
    db: Database,
    bus: Bus,
    *,
    actor_id: str,
    config_dir: Path,
    skills_dir: Path,
    type_id: str,
    version: int,
    label: str,
    explainer: str,
    skills: list[str],
) -> ProjectTypeOut:
    _require_made(config_dir, type_id)
    label = _plain(label, "label", 1, 40)
    explainer = _plain(explainer, "explainer", 1, 400)
    named = _clean_skills(skills, skills_dir)
    with write_tx(db, bus) as tx:
        old = _row(tx, type_id)
        if old["version"] != version:
            raise ApiError("version_conflict", "The type changed since it was loaded", status=409)
        changed = [
            field
            for field, before, after in (
                ("label", old["label"], label),
                ("explainer", old["explainer"], explainer),
                ("skills", json.loads(old["skills_json"]), named),
            )
            if before != after
        ]
        if not changed:
            return _out(tx, old, skills_dir)
        _revision(tx, old, actor_id)
        tx.execute(
            "UPDATE project_types_made SET label = ?, explainer = ?, skills_json = ?,"
            " version = version + 1, updated_by = ?, updated_at = ? WHERE id = ?",
            (label, explainer, dumps(named), actor_id, now_iso(), type_id),
        )
        audit.record(
            tx,
            actor_id=actor_id,
            action="project_type.update",
            target_id=type_id,
            evidence={"id": type_id, "version": old["version"] + 1, "changed": changed},
            outcome="updated",
        )
        return _out(tx, _row(tx, type_id), skills_dir)


def set_archived(
    db: Database,
    bus: Bus,
    *,
    actor_id: str,
    config_dir: Path,
    skills_dir: Path,
    type_id: str,
    archived: bool,
) -> ProjectTypeOut:
    """Archive hides a type for NEW projects; restore brings it back. Nothing else moves: the
    projects that have it, its assignments and the templates a new ticket starts from stay as
    they are.
    """
    _require_made(config_dir, type_id)
    with write_tx(db, bus) as tx:
        old = _row(tx, type_id)
        if (old["archived_at"] is not None) == archived:
            return _out(tx, old, skills_dir)
        _revision(
            tx, old, actor_id
        )  # the state it had, archived or not (undo; no text in the audit)
        tx.execute(
            "UPDATE project_types_made SET archived_at = ?, version = version + 1,"
            " updated_by = ?, updated_at = ? WHERE id = ?",
            (now_iso() if archived else None, actor_id, now_iso(), type_id),
        )  # a version raised: an edit loaded before the archive is refused (409) afterwards
        audit.record(
            tx,
            actor_id=actor_id,
            action="project_type.archive" if archived else "project_type.restore",
            target_id=type_id,
            evidence={"id": type_id, "usedBy": _used_by(tx, type_id)},
            outcome="archived" if archived else "restored",
        )
        return _out(tx, _row(tx, type_id), skills_dir)
