"""CL-646: the shape of an agent's name and of a project slug is written ONCE (`ids.PRINCIPAL_ID_RE` and `ids.PROJECT_SLUG_RE`). Every consumer takes the pattern from there, so the
OpenAPI schema is unchanged (proved byte for byte in the PR) and a copy cannot drift again (the picture routes had a copy that did: a digit first was refused)."""

from pathlib import Path

from pydantic import TypeAdapter

from crewhub_loops import ids, settings
from crewhub_loops.api.routers import owner_requests as owner_requests_router
from crewhub_loops.contracts.common import PrincipalId
from crewhub_loops.contracts.projects import ProjectSlug
from crewhub_loops.domain import project_rules
from crewhub_loops.uploads import gate

AGENT_NAME = r"^[a-z0-9][a-z0-9-]{1,31}$"
PROJECT_SLUG = r"^[a-z0-9][a-z0-9-]{0,63}$"
SOURCE = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops"
# The places that still hold the SHAPE of a name as text, and why: its single home, a part of a larger pattern, an error sentence, and two rules that are other entities that happen to look alike.
ALLOWED = {
    "ids.py": "the one home of an agent's name and of a project slug",
    "domain/routing.py": "a mention: part of a larger pattern",
    "domain/waits.py": "a question line: part of a larger pattern",
    "auth/setup.py": "an error sentence",
    "auth/service.py": "an error sentence",
    "service_keys.py": "the name of a service key (not a project)",
}
FRAGMENTS = ("[a-z0-9][a-z0-9-]{1,31}", "[a-z0-9][a-z0-9-]{0,63}")


def _pattern(annotated: object) -> str:
    return str(TypeAdapter(annotated).json_schema()["pattern"])  # what the OpenAPI schema carries


def test_the_two_shapes_are_what_they_were_and_every_consumer_takes_them_from_their_home() -> None:
    assert ids.PRINCIPAL_ID_RE.pattern == AGENT_NAME
    assert project_rules.PROJECT_SLUG_RE.pattern == PROJECT_SLUG
    assert _pattern(PrincipalId) == AGENT_NAME and _pattern(ProjectSlug) == PROJECT_SLUG
    assert settings.LEAD_NAME_PATTERN == AGENT_NAME
    assert owner_requests_router._NAME == AGENT_NAME  # noqa: SLF001  (a route parameter)
    assert (
        settings.Settings.model_json_schema()["properties"]["owner_user_id"]["pattern"]
        == AGENT_NAME
    )
    # the upload gate's route match is built from both, without their anchors
    assert gate._IMAGE_ROUTE.pattern == (  # noqa: SLF001
        "/api/(projects/[a-z0-9][a-z0-9-]{0,63}|agents/[a-z0-9][a-z0-9-]{1,31})/image"
    )


def test_no_other_source_file_writes_either_shape_again() -> None:
    found = []
    for path in SOURCE.rglob("*.py"):
        text = path.read_text()
        if any(fragment in text for fragment in FRAGMENTS):
            found.append(str(path.relative_to(SOURCE)))
    assert sorted(found) == sorted(ALLOWED), sorted(set(found) ^ set(ALLOWED))
