"""Import of a project types FILE (CL-377 S4). The file is UNTRUSTED input: data, never executed.

Reading it: at most `MAX_FILE_BYTES` (checked before it is parsed), JSON with no key twice, a
closed model (`contracts/project_type_file.py`: a key that is not listed is refused), `format`
and `version` looked at first (a newer version is a sentence, not a guess), at most 20 types and
60 templates, no name or id twice. Every field then passes the SAME checks the editor uses: a
template's body goes through the ticket sanitizer (`ticket_template_store.clean`), a type's text
and skills through `project_type_store.clean_fields`. A skill that does not exist here is shown
and dropped, never installed; the file's text is only ever data (a name is matched, a label is
shown as plain text).

`plan` says, per template and per type, `new`, `same`, `clash` (the same name with other
content) or `invalid` (left out, with OUR sentence). `apply` takes a choice for EVERY clash
(keep mine, replace mine, import as copy; a built-in id only as a copy), recomputes the plan
INSIDE the write transaction and refuses (409 `stale`) when it is not the one that was
previewed, then does everything in that one transaction with ONE audit entry (ids and counts,
never a body). Replacing keeps the old state as a revision. An import never changes a built-in
type.
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.project_type_file import (
    FORMAT,
    VERSION,
    FileTemplate,
    FileType,
    ImportItemOut,
    ImportPlanOut,
    ImportResultOut,
    ProjectTypesFile,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit
from crewhub_loops.domain import project_type_store as type_store
from crewhub_loops.domain import project_types as file_types
from crewhub_loops.domain import ticket_template_store as templates
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.textsafe import BAD_CHARS

MAX_FILE_BYTES = 1_000_000
MAX_TYPES = 20
MAX_TEMPLATES = 60
COPY_TEXT = " (copy)"


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("a key appears twice")
    return dict(pairs)


def parse_json(raw: bytes, cap: int = MAX_FILE_BYTES) -> Any:
    """The bytes as JSON: the size first, then no key twice (a repeated key would let two readers
    see two files)."""
    if len(raw) > cap:
        raise ApiError("payload_too_large", "The file is too big to import", status=413)
    try:
        return json.loads(raw, object_pairs_hook=_no_duplicate_keys)
    except (ValueError, RecursionError):
        raise ApiError(
            "file_damaged", "The file is damaged: it is not valid JSON or repeats a key", status=400
        ) from None


def parse_file(data: Any) -> ProjectTypesFile:
    """The closed model, with the sentence of each way a file can be wrong."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ApiError("not_a_crewhub_file", "This is not a crewhub project types file", status=400)
    version = data.get("version")
    if isinstance(version, int) and not isinstance(version, bool) and version > VERSION:
        raise ApiError(
            "file_too_new",
            "This file is from a newer crewhub: update this one to read it",
            status=400,
        )
    try:
        file = ProjectTypesFile.model_validate(data)
    except ValidationError:
        raise ApiError(
            "file_damaged",
            "The file is damaged or has a part this crewhub does not know",
            status=400,
        ) from None
    names = [t.name for t in file.templates]
    ids = [t.id for t in file.types]
    if (
        len(ids) > MAX_TYPES
        or len(names) > MAX_TEMPLATES
        or len(set(ids)) != len(ids)
        or len(set(names)) != len(names)
    ):
        raise ApiError("file_damaged", "The file has too many parts, or one twice", status=400)
    return file


def _fingerprint(*parts: Any) -> str:
    return hashlib.sha256(
        json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@dataclass
class _Template:
    item: ImportItemOut
    label: str = ""
    kinds: list[str] = field(default_factory=list)
    envelope: dict[str, Any] = field(default_factory=dict)
    hints: dict[str, str] = field(default_factory=dict)
    fingerprint: str = ""


@dataclass
class _Type:
    item: ImportItemOut
    label: str = ""
    explainer: str = ""
    skills: list[str] = field(default_factory=list)
    mapping: dict[str, str] = field(default_factory=dict)  # the file's own names
    fingerprint: str = ""


@dataclass
class Plan:
    templates: list[_Template]
    types: list[_Type]
    digest: str

    def out(self) -> ImportPlanOut:
        return ImportPlanOut(
            items=[t.item for t in self.templates] + [t.item for t in self.types],
            plan_digest=self.digest,
        )


def _template_plan(reader: Reader, item: FileTemplate) -> _Template:
    out = ImportItemOut(kind="template", key=item.name, label=item.label, status="new")
    planned = _Template(item=out)
    try:
        label = item.label.strip()
        if not label or BAD_CHARS.search(label) or not label.isprintable():
            raise ApiError("validation_error", "A template's name has 1 to 40 plain characters")
        envelope, hints, kinds = templates.clean(item.body, item.hints, list(item.kinds))
    except ApiError as exc:
        out.status, out.problem = "invalid", exc.message
        return planned
    planned.label, planned.kinds, planned.envelope, planned.hints = label, kinds, envelope, hints
    planned.fingerprint = _fingerprint("template", item.name, label, kinds, envelope, hints)
    row = reader.query_one("SELECT * FROM ticket_templates WHERE name = ?", (item.name,))
    if row is None:
        return planned
    archived = row["archived_at"] is not None
    # the EXISTING row joins the fingerprint: a local edit after the preview changes the digest
    planned.fingerprint = _fingerprint(planned.fingerprint, "existing", row["version"], archived)
    same = (
        not archived
        and row["label"] == label
        and json.loads(row["kinds_json"]) == kinds
        and json.loads(row["body_json"]) == envelope
        and json.loads(row["hints_json"]) == hints
    )
    out.status = "same" if same else "clash"
    if not same:
        out.choices = ["keep", "replace", "copy"]
        out.reason = "archived" if archived else None
    return planned


def _live_template(reader: Reader, name: str) -> bool:
    row = reader.query_one("SELECT archived_at FROM ticket_templates WHERE name = ?", (name,))
    return row is not None and row["archived_at"] is None


def _type_plan(
    reader: Reader,
    item: FileType,
    valid: set[str],
    clashing: set[str],
    config_dir: Path,
    skills_dir: Path,
) -> _Type:
    out = ImportItemOut(kind="type", key=item.id, label=item.label, status="new")
    planned = _Type(item=out)
    have = set(type_store.skill_names(skills_dir))
    kept = [s for s in dict.fromkeys(item.skills) if s in have]
    out.left_out = [f"skill:{s}" for s in dict.fromkeys(item.skills) if s not in have]
    try:
        label, explainer, skills = type_store.clean_fields(
            item.label, item.explainer, kept, skills_dir
        )
    except ApiError as exc:
        out.status, out.problem = "invalid", exc.message
        return planned
    mapping: dict[str, str] = {}
    for kind, name in item.templates.items():
        if (kind == "*" or kind in templates.KINDS) and (
            name in valid or _live_template(reader, name)
        ):
            mapping[kind] = name
        else:
            # the file's own key text is never echoed: only a real kind or `*` is named
            out.left_out.append(
                f"assignment:{kind if kind == '*' or kind in templates.KINDS else 'unknown'}"
            )
    planned.label, planned.explainer, planned.skills, planned.mapping = (
        label,
        explainer,
        skills,
        mapping,
    )
    planned.fingerprint = _fingerprint("type", item.id, label, explainer, skills, mapping)
    if item.id in file_types.reserved_ids(config_dir):
        out.status, out.choices, out.reason = "clash", ["copy"], "builtin"
        return planned
    row = reader.query_one("SELECT * FROM project_types_made WHERE id = ?", (item.id,))
    if row is None:
        return planned
    archived = row["archived_at"] is not None
    existing = templates.assignments(reader, item.id)
    planned.fingerprint = _fingerprint(
        planned.fingerprint, "existing", row["version"], archived, existing
    )
    same = (
        not archived
        and row["label"] == label
        and row["explainer"] == explainer
        and json.loads(row["skills_json"]) == skills
        and existing == mapping
        and not any(name in clashing for name in mapping.values())
    )  # a type whose template clashes is a clash too: what it points at depends on that choice
    out.status = "same" if same else "clash"
    if not same:
        out.choices = ["keep", "replace", "copy"]
        out.reason = "archived" if archived else None
    return planned


def build_plan(reader: Reader, file: ProjectTypesFile, config_dir: Path, skills_dir: Path) -> Plan:
    found = [_template_plan(reader, t) for t in file.templates]
    valid = {t.item.key for t in found if t.item.status != "invalid"}
    clashing = {t.item.key for t in found if t.item.status == "clash"}
    kinds = [_type_plan(reader, t, valid, clashing, config_dir, skills_dir) for t in file.types]
    parts: list[_Template | _Type] = [*found, *kinds]
    seen = [
        [p.item.kind, p.item.key, p.item.status, p.item.choices, p.item.left_out, p.fingerprint]
        for p in parts
    ]
    whole = file.model_dump(mode="json", by_alias=True)  # the whole file, `exportedAt` included
    return Plan(templates=found, types=kinds, digest=_fingerprint("plan", whole, seen))


def plan(db: Database, raw: bytes, config_dir: Path, skills_dir: Path) -> ImportPlanOut:
    return build_plan(db, parse_file(parse_json(raw)), config_dir, skills_dir).out()


def _free(tx: Tx, table: str, column: str, base: str, limit: int, taken: set[str]) -> str:
    """The next free `base-2`, `base-3` ... (within `limit` characters): not in the table and not
    in `taken` (every built-in id, every name the file brings, every copy made so far)."""
    n = 2
    while True:
        tail = f"-{n}"
        candidate = base[: limit - len(tail)].rstrip("-") + tail
        found = tx.query_one(f"SELECT 1 FROM {table} WHERE {column} = ?", (candidate,))  # noqa: S608
        if found is None and candidate not in taken:
            taken.add(candidate)
            return candidate
        n += 1


def _assign(
    tx: Tx, builtin: set[str], *, actor_id: str, type_id: str, mapping: Mapping[str, str]
) -> None:
    """The assignments of a type THIS import made or replaced: never a built-in's (an import does
    not change a built-in type, whatever id a copy would have taken)."""
    if type_id in builtin:
        raise ApiError("builtin_type", "An import does not change a built-in type", status=409)
    templates.assign_in_tx(tx, actor_id=actor_id, type_id=type_id, mapping=mapping, audited=False)


def _file_name(name: str | None) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    clean = "".join(c for c in base if c.isprintable() and not BAD_CHARS.search(c))
    return clean[:80]


def apply(
    db: Database,
    bus: Bus,
    *,
    actor_id: str,
    config_dir: Path,
    skills_dir: Path,
    file: ProjectTypesFile,
    file_name: str | None,
    choices: Mapping[str, str],
    plan_digest: str,
) -> ImportResultOut:
    with write_tx(db, bus) as tx:
        current = build_plan(tx, file, config_dir, skills_dir)
        if current.digest != plan_digest:
            raise ApiError(
                "stale", "Something changed since the preview: look at it again", status=409
            )
        every: list[_Template | _Type] = [*current.templates, *current.types]
        wanted = {f"{p.item.kind}:{p.item.key}": p.item for p in every if p.item.status == "clash"}
        extra = set(choices) - set(wanted)
        if extra:
            raise ApiError(
                "validation_error",
                "A choice is for something that has no clash",
                {"field": "choices"},
            )
        for key, item in wanted.items():
            if key not in choices:
                raise ApiError(
                    "choice_missing", "Every clash needs a choice", {"key": key}, status=422
                )
            if choices[key] not in item.choices:
                raise ApiError("validation_error", "That choice is not offered here", {"key": key})
        result = ImportResultOut()
        builtin = set(file_types.reserved_ids(config_dir))
        taken_templates = {t.name for t in file.templates}  # every incoming name is reserved first
        taken_types = builtin | {t.id for t in file.types}
        final: dict[str, str] = {}  # template name in the file -> the name it has on this crewhub
        for tpl in current.templates:
            name, status = tpl.item.key, tpl.item.status
            if status == "invalid":
                result.left_out.append(f"template:{name}")
                continue
            choice = choices.get(f"template:{name}")
            final[name] = name
            if status == "new":
                templates.insert_clean_in_tx(
                    tx,
                    actor_id=actor_id,
                    name=name,
                    label=tpl.label,
                    kinds=tpl.kinds,
                    envelope=tpl.envelope,
                    hints=tpl.hints,
                )
                result.added.append(f"template:{name}")
            elif status == "same" or choice == "keep":
                result.kept.append(f"template:{name}")
            elif choice == "replace":
                templates.replace_clean_in_tx(
                    tx,
                    actor_id=actor_id,
                    name=name,
                    label=tpl.label,
                    kinds=tpl.kinds,
                    envelope=tpl.envelope,
                    hints=tpl.hints,
                )
                result.replaced.append(f"template:{name}")
            else:  # copy
                copy = _free(tx, "ticket_templates", "name", name, 40, taken_templates)
                label = tpl.label[: 40 - len(COPY_TEXT)] + COPY_TEXT
                templates.insert_clean_in_tx(
                    tx,
                    actor_id=actor_id,
                    name=copy,
                    label=label,
                    kinds=tpl.kinds,
                    envelope=tpl.envelope,
                    hints=tpl.hints,
                )
                final[name] = copy
                result.copied.append(f"template:{copy}")
        for typ in current.types:
            key, status = typ.item.key, typ.item.status
            result.left_out += [f"{key}:{x}" for x in typ.item.left_out]
            if status == "invalid":
                result.left_out.append(f"type:{key}")
                continue
            choice = choices.get(f"type:{key}")
            mapping = {k: final.get(n, n) for k, n in typ.mapping.items()}
            if status == "same" or choice == "keep":
                result.kept.append(f"type:{key}")
            elif status == "new":
                type_store.insert_made_in_tx(
                    tx,
                    actor_id=actor_id,
                    type_id=key,
                    label=typ.label,
                    explainer=typ.explainer,
                    skills=typ.skills,
                )
                _assign(tx, builtin, actor_id=actor_id, type_id=key, mapping=mapping)
                result.added.append(f"type:{key}")
            elif choice == "replace":
                type_store.replace_made_in_tx(
                    tx,
                    actor_id=actor_id,
                    type_id=key,
                    label=typ.label,
                    explainer=typ.explainer,
                    skills=typ.skills,
                )
                _assign(tx, builtin, actor_id=actor_id, type_id=key, mapping=mapping)
                result.replaced.append(f"type:{key}")
            else:  # copy (the only choice for a built-in id)
                copy = _free(tx, "project_types_made", "id", key, 32, taken_types)
                label = typ.label[: 40 - len(COPY_TEXT)] + COPY_TEXT
                type_store.insert_made_in_tx(
                    tx,
                    actor_id=actor_id,
                    type_id=copy,
                    label=label,
                    explainer=typ.explainer,
                    skills=typ.skills,
                )
                _assign(tx, builtin, actor_id=actor_id, type_id=copy, mapping=mapping)
                result.copied.append(f"type:{copy}")
        audit.record(
            tx,
            actor_id=actor_id,
            action="project_type.import",
            target_id="import",
            evidence={
                "file": _file_name(file_name),
                "added": result.added,
                "replaced": result.replaced,
                "copied": result.copied,
                "kept": result.kept,
                "leftOut": result.left_out,
            },
            outcome="imported",
        )
        return result
