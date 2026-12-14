"""CL-610.9 (project types and ticket templates): the 12 WRITE routes of `/api/project-types` and `/api/ticket-templates` that no test sent through the real door,
with `real_door` (nothing overridden) and `door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes or domain
functions (no SQL row), how it is called, who it is open to, the real code of each class it refuses and what a success is; `door_checks.check_route` reads it
in the halves `keys`, `refused`, `owner`, `member` and `another admin`: no credential is 401; every class the route is not open to is 403 with its real code;
every class it IS open to gets the route's own success, each on a state of its own.

Who each is open to (docs/route-access.txt: `require_admin` and the write boundary `person-only`; the domain adds nothing): a human ADMIN, the owner or another
admin. A member, every agent (the crewhub lead's admin-scope key too: not on the allowlist) and every key class are `forbidden`.

State is made by the product: a template by `POST /api/ticket-templates`, a type by `POST /api/project-types`, an archive by the `DELETE` routes. An import
file is built IN THE TEST from the product's own export of a type (`GET /api/project-types/{id}/export`, in memory) with another id, so it is new; its plan
digest comes from the domain's own `plan` (the route's preview is paced per person, 10 a minute, and a state must not spend it). Nothing reads a repo or home
path. The shared door guard (`_door_guard`, tests/nothing_starts.py) and the live-path guard apply to this module by themselves. No secret is in an asserted
expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import json

import pytest

from crewhub_loops.api.routers.skills import skills_dir
from crewhub_loops.domain import project_type_import
from door_checks import EXTRA_KEYS, Route, check_route, denied, door_cases, half_door

HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
TYPES = "/api/project-types"
TEMPLATES = "/api/ticket-templates"
JSON = {"content-type": "application/json"}


def _body(*titles: str) -> dict[str, object]:
    """A ticket template's body: a TipTap envelope with one heading and an empty list per title."""
    content: list[dict[str, object]] = []
    for title in titles:
        content.append(
            {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": title}]}
        )
        content.append(
            {
                "type": "bulletList",
                "content": [{"type": "listItem", "content": [{"type": "paragraph"}]}],
            }
        )
    return {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": content}}


def _template_json(name: str, label: str = "Door") -> dict[str, object]:
    return {
        "name": name,
        "label": label,
        "kinds": ["task"],
        "body": _body("What", "Why"),
        "hints": {},
    }


def _type_json(type_id: str, label: str = "Door") -> dict[str, object]:
    return {
        "id": type_id,
        "label": label,
        "explainer": "Made by a door test",
        "skills": [],
        "templates": {},
    }


def _names(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{"tag": f"n{i}"} for i in range(n)]


def _nothing(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{} for _ in range(n)]


def _templates(door, owner, o, n, archived=False):  # type: ignore[no-untyped-def]
    """n templates made by the product's `POST /api/ticket-templates` (their version as it answers), archived by its `DELETE` when asked."""
    states = []
    for i in range(n):
        made = owner.post(TEMPLATES, json=_template_json(f"door-t{i}"), headers=o)
        assert made.status_code == 201, (made.status_code, made.text[:200])
        state = {"name": f"door-t{i}", "version": made.json()["template"]["version"]}
        if archived:
            done = owner.delete(f"{TEMPLATES}/{state['name']}", headers=o)
            assert done.status_code == 200, (done.status_code, done.text[:200])
        states.append(state)
    return states


def _archived_templates(door, owner, o, n):  # type: ignore[no-untyped-def]
    return _templates(door, owner, o, n, archived=True)


def _types(door, owner, o, n, archived=False):  # type: ignore[no-untyped-def]
    """n made types, by the product's `POST /api/project-types` (their version as it answers), archived by its `DELETE` when asked."""
    states = []
    for i in range(n):
        made = owner.post(TYPES, json=_type_json(f"door-y{i}"), headers=o)
        assert made.status_code == 201, (made.status_code, made.text[:200])
        state = {"id": f"door-y{i}", "version": made.json()["type"]["version"]}
        if archived:
            done = owner.delete(f"{TYPES}/{state['id']}", headers=o)
            assert done.status_code == 200, (done.status_code, done.text[:200])
        states.append(state)
    return states


def _archived_types(door, owner, o, n):  # type: ignore[no-untyped-def]
    return _types(door, owner, o, n, archived=True)


def _types_with_templates(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n made types and, for each, a live template to assign to it."""
    states = _types(door, owner, o, n)
    for state, template in zip(states, _templates(door, owner, o, n), strict=True):
        state["template"] = template["name"]
    return states


def _files(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n import files, each the product's own export of a made type under a NEW id, with the plan digest the domain's `plan` gives for it."""
    states = []
    for i in range(n):
        made = owner.post(TYPES, json=_type_json(f"door-src{i}"), headers=o)
        assert made.status_code == 201, (made.status_code, made.text[:200])
        file = owner.get(f"{TYPES}/door-src{i}/export").json()
        file["types"][0]["id"] = (
            f"door-file{i}"  # an id the world does not have: the plan says `new`
        )
        raw = json.dumps(file)
        plan = project_type_import.plan(
            door.db, raw.encode(), door.state.settings.config_dir, skills_dir()
        )
        states.append({"file": file, "raw": raw, "digest": plan.plan_digest, "id": f"door-file{i}"})
        owner.delete(
            f"{TYPES}/door-src{i}", headers=o
        )  # the source type is not part of what the test shows
    return states


def _type_ids(owner) -> list[str]:  # type: ignore[no-untyped-def]
    return [t["id"] for t in owner.get(TYPES, params={"archived": "1"}).json()["types"]]


def _template_names(owner) -> list[str]:  # type: ignore[no-untyped-def]
    return [t["name"] for t in owner.get(TEMPLATES, params={"archived": "1"}).json()["templates"]]


ROUTES: dict[str, Route] = {
    "template-create": Route(
        _names,
        lambda c, o, s: c.post(TEMPLATES, json=_template_json(f"door-{s['tag']}"), headers=o),
        success=201,
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: f"door-{s['tag']}" in _template_names(owner),
    ),
    "template-update": Route(
        _templates,
        lambda c, o, s: c.put(
            f"{TEMPLATES}/{s['name']}",
            json={
                "version": s["version"],
                "label": "Renamed",
                "kinds": ["task"],
                "body": _body("What", "Why"),
                "hints": {},
            },
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: (
            owner.get(f"{TEMPLATES}/{s['name']}").json()["template"]["label"] == "Renamed"
        ),
    ),
    "template-archive": Route(
        _templates,
        lambda c, o, s: c.delete(f"{TEMPLATES}/{s['name']}", headers=o),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: (
            s["name"] not in [t["name"] for t in owner.get(TEMPLATES).json()["templates"]]
        ),
    ),
    "template-restore": Route(
        _archived_templates,
        lambda c, o, s: c.post(f"{TEMPLATES}/{s['name']}/restore", headers=o),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: (
            s["name"] in [t["name"] for t in owner.get(TEMPLATES).json()["templates"]]
        ),
    ),
    "template-starters": Route(  # adds the starter templates that are missing: an edited one is never touched
        _nothing,
        lambda c, o, s: c.post(f"{TEMPLATES}/starters", headers=o),
        open_to=HUMAN_ADMINS,
    ),
    "type-create": Route(
        _names,
        lambda c, o, s: c.post(TYPES, json=_type_json(f"door-{s['tag']}"), headers=o),
        success=201,
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: f"door-{s['tag']}" in _type_ids(owner),
    ),
    "type-update": Route(
        _types,
        lambda c, o, s: c.put(
            f"{TYPES}/{s['id']}",
            json={
                "version": s["version"],
                "label": "Renamed",
                "explainer": "Edited by a door test",
                "skills": [],
            },
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: any(
            t["id"] == s["id"] and t["label"] == "Renamed" for t in owner.get(TYPES).json()["types"]
        ),
    ),
    "type-archive": Route(
        _types,
        lambda c, o, s: c.delete(f"{TYPES}/{s['id']}", headers=o),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: s["id"] not in [t["id"] for t in owner.get(TYPES).json()["types"]],
    ),
    "type-restore": Route(
        _archived_types,
        lambda c, o, s: c.post(f"{TYPES}/{s['id']}/restore", headers=o),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: s["id"] in [t["id"] for t in owner.get(TYPES).json()["types"]],
    ),
    "type-templates": Route(  # replaces ALL of one type's assignments at once
        _types_with_templates,
        lambda c, o, s: c.put(
            f"{TYPES}/{s['id']}/templates", json={"templates": {"*": s["template"]}}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: any(
            t["id"] == s["id"] and t["ticketTemplate"] == s["template"]
            for t in owner.get(TYPES).json()["types"]
        ),
    ),
    "import-preview": Route(  # a file in, the plan out; nothing is written
        _files,
        lambda c, o, s: c.post(f"{TYPES}/import/preview", content=s["raw"], headers={**o, **JSON}),
        open_to=HUMAN_ADMINS,
        check=lambda response: response.json()["planDigest"] != "",
        after=lambda owner, s: s["id"] not in _type_ids(owner),
    ),
    "import-apply": Route(
        _files,
        lambda c, o, s: c.post(
            f"{TYPES}/import",
            content=json.dumps(
                {
                    "file": s["file"],
                    "fileName": "door.json",
                    "choices": {},
                    "planDigest": s["digest"],
                }
            ),
            headers={**o, **JSON},
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: s["id"] in _type_ids(owner),
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_type_or_template_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


@pytest.mark.parametrize("name", list(ROUTES))
def test_no_agent_has_a_door_into_these_writes(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """The writes are a human admin's: the project's lead (`loop-lead`, an operator by seed), the crewhub lead's ordinary key, an operator and an agent that holds
    the project-administration right are all `forbidden` (403): an agent never changes a type or a template."""
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    identities = {
        "crewhub lead key": EXTRA_KEYS["crewhub lead key"](real_door, owner, origin),
        "operator key": EXTRA_KEYS["operator key"](real_door, owner, origin),
        "project admin key": EXTRA_KEYS["project admin key"](real_door, owner, origin),
        "project lead key": EXTRA_KEYS["project lead key"](real_door, owner, origin),
    }
    states = route.make(real_door, owner, origin, len(identities))
    for (who, client), state in zip(identities.items(), states, strict=True):
        denied(
            lambda c, s=state: route.send(c, origin, s),
            {who: client},
            403,
            "forbidden",
            "forbidden",
        )
