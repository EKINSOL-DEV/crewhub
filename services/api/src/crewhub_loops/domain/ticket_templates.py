"""The named ticket templates (CL-293): the `templates` array of `config/ticket-templates.json`.

Read like the model list (domain/models.py): the server reads it from its config folder, the folder
above it for the generic install (`config_dir` is `.../config/generic`). A missing, unreadable or
odd file is an empty list, never an error; a template or a section that is not plain is left
out. Only `name`, `label`, `kinds` and each section's `id`, `title` and `hint` leave, nothing else.
"""

import json
import re
from pathlib import Path
from typing import Any

from crewhub_loops.contracts.ticket_templates import TemplateSectionOut, TicketTemplateOut

FILE = "ticket-templates.json"
KINDS = ("task", "feature", "bug", "question", "grill")
MAX_TEMPLATES = 20
MAX_SECTIONS = 12
_NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
_ID = re.compile(r"[a-z][a-z0-9-]{0,23}")


def _text(value: Any, limit: int) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= limit and value.isprintable():
        return value
    return None


def _section(raw: Any) -> TemplateSectionOut | None:
    if not isinstance(raw, dict):
        return None
    section_id, title = raw.get("id"), _text(raw.get("title"), 60)
    if not isinstance(section_id, str) or _ID.fullmatch(section_id) is None or title is None:
        return None
    return TemplateSectionOut(id=section_id, title=title, hint=_text(raw.get("hint"), 160))


def _template(raw: Any) -> TicketTemplateOut | None:
    if not isinstance(raw, dict):
        return None
    name, sections, kinds = raw.get("name"), raw.get("sections"), raw.get("kinds", [])
    if not isinstance(name, str) or _NAME.fullmatch(name) is None:
        return None
    if not isinstance(sections, list) or not isinstance(kinds, list):
        return None
    found = [s for s in (_section(item) for item in sections[:MAX_SECTIONS]) if s is not None]
    if not found or len({s.id for s in found}) != len(found):
        return None
    return TicketTemplateOut(
        name=name,
        label=_text(raw.get("label"), 40) or name,
        sections=found,
        kinds=[k for k in KINDS if k in kinds],  # type: ignore[misc]
    )


def read_templates(config_dir: Path) -> list[TicketTemplateOut]:
    return read_templates_checked(config_dir) or []


def read_templates_checked(config_dir: Path) -> list[TicketTemplateOut] | None:
    """The templates of the file, or None when no candidate file could be read as
    `{"templates": [...]}`
    (missing, unreadable, not JSON): the seed must tell that from an empty list."""
    candidates = [config_dir / FILE]
    if config_dir.name == "generic":
        candidates.append(config_dir.parent / FILE)
    for path in candidates:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entries = raw.get("templates") if isinstance(raw, dict) else None
        if not isinstance(entries, list):
            continue
        found = (_template(item) for item in entries[:MAX_TEMPLATES])
        return [item for item in found if item is not None]
    return None
