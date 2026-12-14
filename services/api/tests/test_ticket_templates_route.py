"""CL-293: the ticket templates (config/ticket-templates.json) as GET /api/ticket-templates serves them (the route is `require_user` and walked by
test_every_get_route): the five sections of `feature`, only plain entries, nothing else of the file, an empty list when the file is missing or odd."""

import json
from pathlib import Path

from crewhub_loops.domain.ticket_templates import read_templates

ROOT = Path(__file__).resolve().parents[3]
ODD = {
    "note": "must not leave",
    "templates": [
        {
            "name": "x",
            "kinds": ["bug", "bash"],
            "secret": "no",
            "sections": [
                {"id": "a", "title": "A", "hint": "h", "extra": 1},
                {"id": "A!", "title": "bad id"},
            ],
        },
        {"name": "Bad Name", "sections": [{"id": "a", "title": "A"}]},  # not a plain name: left out
        {"name": "empty", "sections": []},  # no section: left out
    ],
}


def test_development_has_the_five_sections_and_only_plain_entries_leave(tmp_path: Path) -> None:
    development, *others = read_templates(ROOT / "config")
    assert [t.name for t in others] == [
        "bug",
        "task",
        "spike",
        "refactor",
        "release",
        "marketing",
        "personal",
    ]  # the starter set (CL-369) and the project types' templates (CL-294)
    assert development.name == "feature" and development.label == "Feature"
    assert development.kinds == ["task", "feature"]
    assert [s.title for s in development.sections] == [
        "Context",
        "Acceptance criteria",
        "Technical notes",
        "Design and assets",
        "Testing",
    ]
    assert all(s.hint for s in development.sections)
    config = tmp_path / "config"
    generic = config / "generic"  # the generic install: its file is the folder above
    generic.mkdir(parents=True)
    (config / "ticket-templates.json").write_text(json.dumps(ODD))
    assert [t.model_dump() for t in read_templates(generic)] == [
        {
            "name": "x",
            "label": "x",
            "kinds": ["bug"],
            "sections": [{"id": "a", "title": "A", "hint": "h"}],
            "archived": False,
            "version": 1,
            "used_by": [],
        }
    ]
    (config / "ticket-templates.json").write_text("{not json")
    assert read_templates(generic) == []  # unreadable: an empty list, never a 500
    (config / "ticket-templates.json").unlink()
    assert read_templates(generic) == []
