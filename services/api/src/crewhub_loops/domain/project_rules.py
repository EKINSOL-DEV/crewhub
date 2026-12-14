"""The rules for project keys, slugs, sessions, colours and icons, shared by the API, the seed and
the importers (CL-26).

Nothing here touches the database: callers hand in what they know (the keys that exist, the reserved
ones), so the same
function serves a request, a config file and a test. Ticket keys are stored, so a project key is
immutable once the project
has had any ticket: that is the domain's rule (`update_project`), not this module's.
"""

import re
from collections.abc import Collection

from crewhub_loops.api.errors import ApiError

# CL-646: the slug rule's home is `ids`, beside PRINCIPAL_ID_RE; the name stays importable from here
from crewhub_loops.ids import (
    PROJECT_SLUG_RE as PROJECT_SLUG_RE,
)  # an explicit re-export (mypy strict)

PROJECT_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,7}$")
SESSION_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
)  # what postman accepts (clients/crewhub.py)
# Words that are literal paths under /api/projects/ (GET /projects/key-check, PUT /projects/order):
# a project with such a slug would be shadowed by them
# (`test_every_literal_project_path_is_a_reserved_slug` keeps this list in step with the router).
API_PATH_WORDS = frozenset({"key-check", "order"})
# Words that are literal segments of the web app next to a project's own page:
# `/settings/projects/new` is the New project wizard, so a project `new` would have no settings page
# (`test_web_route_words_are_reserved` reads `apps/web/src/routes.tsx`).
WEB_ROUTE_WORDS = frozenset({"new"})
# No creation path accepts them as a slug.
RESERVED_SLUGS = API_PATH_WORDS | WEB_ROUTE_WORDS
COLORS = ("coral", "tangerine", "circle", "mist", "ink")
ICONS = ("home", "inbox", "bot", "spark", "users", "star", "folder")
DESCRIPTION_MAX = 500
NAME_MAX = 80


def key_format_ok(key: str) -> bool:
    return PROJECT_KEY_RE.fullmatch(key) is not None


def validate_slug(slug: str, *, existing: bool = False) -> str:
    """`existing`: the slug of a project that may already exist (a seed file listing it). A word
    reserved LATER (the web route words) is not refused there: such a project keeps working and an
    import only skips it. The words of the API paths are refused everywhere, as they always were."""
    if PROJECT_SLUG_RE.fullmatch(slug) is None:
        raise ApiError("validation_error", "Invalid project slug", {"field": "slug"})
    if slug in (API_PATH_WORDS if existing else RESERVED_SLUGS):
        raise ApiError(
            "validation_error", "This slug is reserved", {"field": "slug", "reason": "reserved"}
        )
    return slug


def validate_session(session: str) -> str:
    if SESSION_RE.fullmatch(session) is None:
        raise ApiError("validation_error", "Invalid herdr session name", {"field": "herdrSession"})
    return session


def validate_project_key(key: str, reserved: Collection[str], existing: Collection[str]) -> str:
    """The key of a new (or renamed) project: the format (400), not a reserved Linear team key (400
    `key_reserved`),
    and not any key that exists, archived projects included (409 `exists`)."""
    if not key_format_ok(key):
        raise ApiError("validation_error", "Invalid project key", {"field": "key"})
    if key in reserved:
        raise ApiError(
            "key_reserved",
            "This key is a Linear team key and stays a Linear reference",
            {"field": "key"},
        )
    if key in existing:
        raise ApiError("exists", "A project with this key already exists", {"field": "key"})
    return key


def validate_color(color: str) -> str:
    if color not in COLORS:
        raise ApiError("validation_error", "Unknown colour", {"field": "color"})
    return color


def validate_icon(icon: str) -> str:
    if icon not in ICONS:
        raise ApiError("validation_error", "Unknown icon", {"field": "icon"})
    return icon
