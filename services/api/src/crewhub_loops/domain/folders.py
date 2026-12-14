"""Project folders (CL-43): the root folder a project's agents launch in, plus extra folders.

The API runs in a container that does not see the host's files, so it checks the **format** only
and stores the path. Whether the folder exists, is a directory, belongs to the user and is not
reached through a symlink is checked on the host, by `crewhub project show` (`clients/crewhub.py`).

The format is strict because the path ends up in a launch command: an absolute, already normalised
path of plain components. Nothing is rewritten: a path that would need normalising is refused.
"""

import json
import re

from crewhub_loops.api.errors import ApiError

FOLDER_MAX = 512
EXTRA_FOLDERS_MAX = 10
# A component: ASCII letters, digits and `._@+-`, spaces inside only, never a leading hyphen (it
# would read as an option), never `.` or `..`.
_COMPONENT_RE = re.compile(r"[A-Za-z0-9._@+](?:[A-Za-z0-9._@+ -]*[A-Za-z0-9._@+-])?", re.ASCII)


def folder_ok(path: str) -> bool:
    if not 2 <= len(path) <= FOLDER_MAX or not path.startswith("/"):
        return False
    return all(
        _COMPONENT_RE.fullmatch(part) is not None and part not in (".", "..")
        for part in path[1:].split("/")
    )


def validate_folder(path: str, field: str = "rootFolder") -> str:
    """The path, or 400 `validation_error` naming the field. Absolute, no `.`/`..`/empty component
    (so no `//` and no trailing slash), no control or shell character, not `/` itself."""
    if not folder_ok(path):
        raise ApiError(
            "validation_error",
            "A folder is an absolute path of plain names, like /home/me/work/project",
            {"field": field, "reason": "bad_folder"},
        )
    return path


def validate_extra_folders(paths: list[str], root: str | None) -> list[str]:
    """Up to ten distinct folders, none of them the root folder. The order is kept."""
    if len(paths) > EXTRA_FOLDERS_MAX:
        raise ApiError(
            "validation_error",
            f"At most {EXTRA_FOLDERS_MAX} extra folders",
            {"field": "extraFolders", "reason": "too_many"},
        )
    for path in paths:
        validate_folder(path, "extraFolders")
    if len(set(paths)) != len(paths) or (root is not None and root in paths):
        raise ApiError(
            "validation_error",
            "Every folder is listed once",
            {"field": "extraFolders", "reason": "duplicate"},
        )
    return paths


def extra_folders_of(stored: object) -> list[str]:
    """The `projects.extra_folders` column (a JSON array) as a list; anything else is no folders."""
    try:
        found = json.loads(stored) if isinstance(stored, str) else []
    except ValueError:
        return []
    return [p for p in found if isinstance(p, str)] if isinstance(found, list) else []
