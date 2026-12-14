"""Export of project types and their templates to a FILE (CL-377 S3).

The file is built from a closed model (`contracts/project_type_file.py`), field by field from the
same reads the editor uses: never a row dump, so nothing not listed there can leave. A type's
file carries the templates its assignments use (so it stands alone on another crewhub); a
templates-only file has no types. Skills go in by NAME. The model is checked again on its way out
(the file must read back as the model), the lesson of `domain/export.py`.
"""

import json
import re
from pathlib import Path

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.project_type_file import (
    FORMAT,
    VERSION,
    FileTemplate,
    FileType,
    ProjectTypesFile,
)
from crewhub_loops.contracts.richtext import RichBody
from crewhub_loops.domain import project_type_store as type_store
from crewhub_loops.domain import ticket_template_store as templates
from crewhub_loops.domain.common import Reader
from crewhub_loops.timeutil import now_iso

MAX_NAMES = 60
_NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")


def _template(reader: Reader, name: str) -> FileTemplate:
    row = templates._row(reader, name)  # noqa: SLF001 (the store's own read: a missing name is 404)
    return FileTemplate(
        name=row["name"],
        label=row["label"],
        kinds=json.loads(row["kinds_json"]),
        body=RichBody.model_validate(json.loads(row["body_json"])),
        hints=json.loads(row["hints_json"]),
    )


def _file(types: list[FileType], items: list[FileTemplate]) -> ProjectTypesFile:
    made = ProjectTypesFile(
        format=FORMAT, version=VERSION, exported_at=now_iso(), types=types, templates=items
    )
    # the file must read back as the model: what is checked here is what leaves
    return ProjectTypesFile.model_validate(made.model_dump(mode="json", by_alias=True))


def export_type(
    reader: Reader, config_dir: Path, skills_dir: Path, type_id: str
) -> ProjectTypesFile:
    """One type (built in or made, archived too) with the templates its assignments use."""
    found = type_store.get_type(reader, config_dir, skills_dir, type_id)
    names = sorted({n for n in found.templates.values() if n})
    entry = FileType(
        id=found.id,
        label=found.label,
        explainer=found.explainer,
        skills=list(found.skills),
        templates=dict(found.templates),
    )
    return _file([entry], [_template(reader, n) for n in names])


def export_templates(reader: Reader, names: list[str]) -> ProjectTypesFile:
    """Chosen templates alone (no type)."""
    if not names or len(names) > MAX_NAMES or len(set(names)) != len(names):
        raise ApiError("validation_error", f"Name 1 to {MAX_NAMES} different templates")
    if any(not _NAME.fullmatch(n) for n in names):
        raise ApiError("validation_error", "A template name is lowercase letters, digits, hyphens")
    return _file([], [_template(reader, n) for n in names])
