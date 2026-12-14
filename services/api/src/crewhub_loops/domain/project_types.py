"""The closed list of project types (CL-294): `config/project-types.json`, a reviewed commit and
not data an admin edits.

A type names skills (folders of `skills/`) and, in the FILE, a first ticket template that only the
seed reads (CL-369 part 2: the assignments are data in `ticket_template_assignments`, and the
store overrides `ticketTemplate`). A type whose skill does not exist, or whose entry is not plain,
is left out with ONE log line; a missing or unreadable file is an empty list. Neither ever stops
the app.
The server reads the file from its config folder (the folder above it for the generic install,
whose `config_dir` is `.../config/generic`).
"""

import json
import logging
import re
from pathlib import Path
from typing import Any

from crewhub_loops.contracts.project_types import ProjectTypeOut

logger = logging.getLogger(__name__)

TYPES_FILE = "project-types.json"
MAX_TYPES = 50
_ID = re.compile(r"[a-z][a-z0-9-]{0,31}")
_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_said: set[str] = set()  # each problem is logged once, not on every request


def _say(problem: str) -> None:
    if problem not in _said:
        _said.add(problem)
        logger.warning("project types: %s", problem)


def _read(config_dir: Path, name: str) -> Any:
    candidates = [config_dir / name]
    if config_dir.name == "generic":
        candidates.append(config_dir.parent / name)
    for path in candidates:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None


def _entry(raw: Any, skills_dir: Path) -> ProjectTypeOut | None:
    if not isinstance(raw, dict):
        return None
    ident, label, explainer = raw.get("id"), raw.get("label"), raw.get("explainer")
    skills, template = raw.get("skills", []), raw.get("ticketTemplate")
    if not isinstance(ident, str) or _ID.fullmatch(ident) is None:
        _say("an entry has no plain id; left out")
        return None
    if not (
        isinstance(label, str)
        and 0 < len(label) <= 40
        and isinstance(explainer, str)
        and 0 < len(explainer) <= 400
        and isinstance(skills, list)
        and all(isinstance(s, str) and _NAME.fullmatch(s) for s in skills)
        and isinstance(template, str)
    ):
        _say(f"{ident}: label, explainer, skills or template are not plain; left out")
        return None
    missing = [s for s in skills if not (skills_dir / s).is_dir()]
    if missing:
        _say(f"{ident}: no such skill {missing[0]!r} in skills/; left out")
        return None
    return ProjectTypeOut(
        id=ident, label=label, explainer=explainer, skills=list(skills), ticket_template=template
    )


def reserved_ids(config_dir: Path) -> frozenset[str]:
    """CL-377: EVERY id the file names, whether or not its skills are present (a built-in type with
    a missing skill is left out of `read_project_types`, but its id stays reserved: a made type may
    never take it and so never take over its template assignments)."""
    raw = _read(config_dir, TYPES_FILE)
    entries = raw.get("types") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        return frozenset()
    return frozenset(
        item["id"]
        for item in entries[:MAX_TYPES]
        if isinstance(item, dict) and isinstance(item.get("id"), str) and _ID.fullmatch(item["id"])
    )


def file_template_names_checked(config_dir: Path) -> dict[str, str] | None:
    """type id -> the `ticketTemplate` the FILE names: the seed's source of the first assignments
    (CL-369 part 2). None when the file could not be read as `{"types": [...]}`."""
    raw = _read(config_dir, TYPES_FILE)
    entries = raw.get("types") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        return None
    out: dict[str, str] = {}
    for item in entries[:MAX_TYPES]:
        if (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and _ID.fullmatch(item["id"])
            and isinstance(item.get("ticketTemplate"), str)
        ):
            out.setdefault(item["id"], item["ticketTemplate"])
    return out


def read_project_types(config_dir: Path, skills_dir: Path) -> list[ProjectTypeOut]:
    raw = _read(config_dir, TYPES_FILE)
    entries = raw.get("types") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        return []
    found = (_entry(item, skills_dir) for item in entries[:MAX_TYPES])
    seen: set[str] = set()
    out: list[ProjectTypeOut] = []
    for item in found:
        if item is not None and item.id not in seen:
            seen.add(item.id)
            out.append(item)
    return out
