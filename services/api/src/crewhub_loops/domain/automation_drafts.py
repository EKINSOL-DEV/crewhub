"""CL-312 step 7: the DRAFT rules per project type (`config/automation-drafts.json`).

Nothing here runs a rule. An owner installs the set of the project's type with one click; each draft
is created through the ONE validator in state `draft`, and the project's automations switch stays as
it is (OFF until a person turns it on): a rule fires only when a person has switched the project AND
the rule on. Installing twice adds nothing (a draft is matched by name); a draft the validator
refuses (a label this project does not have, ...) is reported with its sentence and the others are
still installed. CL-492: a label a draft names that the project does not have is made first, in
the same transaction, so a fresh project gets every draft; the response lists them
(`labels_created`)."""

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automations, delegations, role_asks
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.labels import DEFAULT_LABEL_COLOR, LABEL_NAME_MAX, is_reserved
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)
FILE = "automation-drafts.json"
MALFORMED = "this draft could not be installed (it is malformed)"


def read(config_dir: Path) -> dict[str, Any]:
    """The `types` object of the file; an unreadable file is an empty set (one log line).
    CL-783: read from the config folder, else (the generic install, whose `config_dir` is
    `.../config/generic`) from the folder above it, like models, project types and templates."""
    candidates = [config_dir / FILE]
    if config_dir.name == "generic":
        candidates.append(config_dir.parent / FILE)
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            types = data["types"]
            return types if isinstance(types, dict) else {}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    log.warning("automation drafts: %s could not be read; no drafts offered", FILE)
    return {}


def for_type(config_dir: Path, kind: str | None) -> dict[str, Any]:
    """CL-437: the draft set of a TYPE, before any project of it exists (the New project wizard
    asks "use the rule template?"): the same shape as `for_project`, nothing installed. A type
    without drafts (or no type) has an empty list."""
    return _shape(kind, set(), config_dir)


def for_project(
    reader: Reader, config_dir: Path, project: Any, skills_dir: Path | None = None
) -> dict[str, Any]:
    """{type, drafts: [{name, when, filters, actions, why, installed}], applies: [...]}. With
    `skills_dir` (CL-489) every draft that is not installed also carries `refused`: the sentence
    the install would refuse it with right now (None = it would be installed)."""
    names = {a["name"] for a in automations.list_automations(reader, project)}
    shaped = _shape(project["type"], names, config_dir)
    if skills_dir is not None:
        for draft in shaped["drafts"]:
            draft["refused"] = (
                None if draft["installed"] else _refusal(reader, project, draft, skills_dir)
            )
    return shaped


def _shape(kind: str | None, names: set[str], config_dir: Path) -> dict[str, Any]:
    entry = read(config_dir).get(kind, {}) if kind else {}
    # a draft without a name is not a draft (it is left out); every other missing part is an empty
    # one, which the validator then refuses with its own sentence (CL-437, the outside review)
    entry = {
        **entry,
        "drafts": [
            {
                **d,
                "when": d["when"] if isinstance(d.get("when"), dict) else {},
                "filters": d["filters"] if isinstance(d.get("filters"), dict) else {},
                "actions": d["actions"] if isinstance(d.get("actions"), list) else [],
                "why": d["why"] if isinstance(d.get("why"), str) else "",
            }
            for d in entry.get("drafts", [])
            if isinstance(d, dict) and isinstance(d.get("name"), str)
        ],
    }
    return {
        "type": kind,
        "drafts": [
            {
                "name": d["name"],
                "when": d["when"],
                "filters": d.get("filters", {}),
                "actions": d["actions"],
                "why": d.get("why", ""),
                "installed": d["name"] in names,
            }
            for d in entry.get("drafts", [])
        ],
        "applies": entry.get("applies", []),
    }


def install(
    db: Database,
    bus: Bus | None,
    *,
    principal: Principal,
    slug: str,
    config_dir: Path,
    skills_dir: Path,
) -> dict[str, Any]:
    """Create the missing drafts of the project's type (state `draft`). `created` = names added,
    `skipped` = [{name, reason}] (already there, refused by the validator, or malformed),
    `labels_created` = names of the labels made for the drafts that were added."""
    # ONE write transaction (BEGIN IMMEDIATE): the existence check and every insert happen under the
    # same lock, so two overlapping installs cannot both see a draft as missing (the outside review
    # r1).
    with write_tx(db, bus) as tx:
        done = install_in_tx(
            tx, principal=principal, slug=slug, config_dir=config_dir, skills_dir=skills_dir
        )
        if done["created"]:
            project = automations.get_project(tx, slug)
            role_asks.ask(tx, principal.id, "project.automations", str(project["id"]))
        return done


def install_in_tx(
    tx: Tx,
    *,
    principal: Principal,
    slug: str,
    config_dir: Path,
    skills_dir: Path,
    drafts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The body of `install`, in the CALLER's transaction (CL-437b: the desktop wizard's click makes
    the project, its lead and the type's drafts in ONE transaction). The same rights, the same
    validator, the same draft state, one savepoint per draft; the project's automations switch is
    never touched. `drafts` = a snapshot the caller already read and checked (CL-437b: the plan's
    digest covers it); the file is then not read again."""
    if not principal.is_admin:
        raise ApiError("forbidden", "Admin only")
    created: list[str] = []
    skipped: list[dict[str, str]] = []
    labels_created: list[str] = []
    project = automations.get_project(tx, slug)
    require_active_project(tx, str(project["id"]))
    if not project["type"]:
        raise ApiError("conflict", "Choose a project type first: the draft rules belong to a type")
    if drafts is None:
        listed = for_project(tx, config_dir, project)["drafts"]
    else:
        names = {a["name"] for a in automations.list_automations(tx, project)}
        listed = [{**d, "installed": d["name"] in names} for d in drafts]
    for draft in listed:
        if draft["installed"]:
            skipped.append({"name": draft["name"], "reason": "already there"})
            continue
        tx.execute("SAVEPOINT automation_draft")
        try:
            # inside the draft's savepoint: a draft that is refused or malformed leaves no label
            made, spelled = _make_missing_labels(tx, principal, project, draft)
            body = {
                "name": draft["name"],
                "state": "draft",
                "when": draft["when"],
                "filters": _respell_filters(draft["filters"], spelled),
                "actions": _respell_actions(draft["actions"], spelled),
            }
            checked = automations.validate(tx, project, body, skills_dir)
            if checked.problems:
                tx.execute("ROLLBACK TO SAVEPOINT automation_draft")
                tx.execute("RELEASE SAVEPOINT automation_draft")
                reason = "; ".join(p.message for p in checked.problems)
                skipped.append({"name": draft["name"], "reason": reason})
                continue
            automations.insert_checked(tx, principal, project, slug, checked.body)
            tx.execute("RELEASE SAVEPOINT automation_draft")
        except Exception:
            # ONE bad draft never costs the others or the project: it is named with a fixed
            # sentence (never the exception text) and what it wrote is rolled back
            log.exception("automation drafts: %s could not be installed", draft["name"])
            tx.execute("ROLLBACK TO SAVEPOINT automation_draft")
            tx.execute("RELEASE SAVEPOINT automation_draft")
            skipped.append({"name": draft["name"], "reason": MALFORMED})
            continue
        created.append(draft["name"])
        labels_created.extend(made)
    return {"created": created, "skipped": skipped, "labels_created": labels_created}


def _refusal(reader: Reader, project: Any, draft: dict[str, Any], skills_dir: Path) -> str | None:
    """CL-489: what `install_in_tx` would answer for this draft, from a read alone: the same
    validator and the same sentence, the labels the install would make first counted as there
    (the same rule as `_make_missing_labels`: found in any case, spelled as found; otherwise made
    unless unusable or reserved). Nothing is written."""
    would_make: set[str] = set()
    spelled: dict[str, str] = {}
    for name in _label_names(draft):
        if not 1 <= len(name) <= LABEL_NAME_MAX or not name.isprintable() or is_reserved(name):
            continue
        found = reader.query_one(
            "SELECT name FROM labels WHERE lower(name) = lower(?)"
            " AND (project_id = ? OR project_id IS NULL)"
            " ORDER BY name = ? DESC, project_id IS NULL LIMIT 1",
            (name, project["id"], name),
        )
        if found is not None:
            if found["name"] != name:
                spelled[name] = str(found["name"])
        else:
            same = next((m for m in would_make if m.lower() == name.lower()), None)
            if same is not None:
                spelled[name] = same
            else:
                would_make.add(name)
    try:
        checked = automations.validate(
            reader,
            project,
            {
                "name": draft["name"],
                "state": "draft",
                "when": draft["when"],
                "filters": _respell_filters(draft["filters"], spelled),
                "actions": _respell_actions(draft["actions"], spelled),
            },
            skills_dir,
        )
    except Exception:
        log.exception("automation drafts: %s could not be checked", draft["name"])
        return MALFORMED
    made = {automations.label_unknown_message(n) for n in would_make}
    problems = [p.message for p in checked.problems if p.message not in made]
    return "; ".join(problems) if problems else None


def _label_names(draft: dict[str, Any]) -> list[str]:
    """The labels a draft names: its `add_label` actions and its `label` filter, in order, once."""
    raw: list[Any] = [
        a.get("label")
        for a in draft.get("actions", [])
        if isinstance(a, dict) and a.get("type") == "add_label"
    ]
    filters = draft.get("filters")
    if isinstance(filters, dict):
        raw.append(filters.get("label"))
    names = [n for n in raw if isinstance(n, str)]
    return list(dict.fromkeys(names))


def _respell_filters(filters: Any, spelled: dict[str, str]) -> Any:
    if isinstance(filters, dict) and filters.get("label") in spelled:
        return {**filters, "label": spelled[filters["label"]]}
    return filters


def _respell_actions(actions: Any, spelled: dict[str, str]) -> Any:
    if not isinstance(actions, list):
        return actions
    return [
        {**a, "label": spelled[a["label"]]}
        if isinstance(a, dict) and a.get("type") == "add_label" and a.get("label") in spelled
        else a
        for a in actions
    ]


def _make_missing_labels(
    tx: Tx, principal: Principal, project: Any, draft: dict[str, Any]
) -> tuple[list[str], dict[str, str]]:
    """Create, as project labels, the labels of `draft` the project lacks (a project label or a
    global one counts as there, found in any case). Never a reserved name, never an unusable one
    (the validator then refuses the draft as today); an existing label is never renamed or
    recoloured. A label that exists differing only in case is not made again: `spelled` maps the
    draft's name to the existing label's exact name, which the draft then uses."""
    made: list[str] = []
    spelled: dict[str, str] = {}
    for name in _label_names(draft):
        if not 1 <= len(name) <= LABEL_NAME_MAX or not name.isprintable() or is_reserved(name):
            continue
        found = tx.query_one(
            "SELECT name FROM labels WHERE lower(name) = lower(?)"
            " AND (project_id = ? OR project_id IS NULL)"
            " ORDER BY name = ? DESC, project_id IS NULL LIMIT 1",
            (name, project["id"], name),
        )
        if found is not None:
            if found["name"] != name:
                spelled[name] = str(found["name"])
            continue
        label_id = new_id(PREFIXES["label"])
        try:
            tx.execute("SAVEPOINT automation_label")
            tx.execute(
                "INSERT INTO labels (id, project_id, name, color, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (label_id, project["id"], name, DEFAULT_LABEL_COLOR, now_iso()),
            )
            tx.execute("RELEASE SAVEPOINT automation_label")
        except sqlite3.IntegrityError:
            # the same name in another case: not made; the validator refuses the draft as before
            tx.execute("ROLLBACK TO SAVEPOINT automation_label")
            tx.execute("RELEASE SAVEPOINT automation_label")
            continue
        delegations.emit(
            tx,
            "label.created",
            actor_id=principal.id,
            project_id=str(project["id"]),
            payload={
                "labelId": label_id,
                "changed": ["name", "color"],
                "new": {"name": name, "color": DEFAULT_LABEL_COLOR},
                "via": "rule template",
            },
        )
        made.append(name)
    return made, spelled
