"""CL-610.9 (projects, part C): the 10 WRITE routes of a project's labels, links and repos that no test sent through the real door, with `real_door` (nothing
overridden) and `door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes (no SQL row), how it is called, who it
is open to, the real code of each class it refuses and what a success is; `door_checks.check_route` reads it in the halves `keys`, `refused`, `owner`,
`member` and `another admin`: no credential is 401; every class the route is not open to is 403 with its real code; every class it IS open to (the extra
agent keys too) gets the route's own success, each on a state of its own.

Who each is open to (docs/route-access.txt and the domain rule behind each guard):
- labels (create, patch, delete) and repos (create, patch): `require_human_or_project_admin`: a human admin (the owner or another admin), and an agent that
  holds the project-administration right of the project. The crewhub lead's ADMIN-scope key reaches the route and is then refused by the domain
  (`delegation_invalid`: an agent's write needs a delegation bound to the owner's click). A member and every other agent: `forbidden`.
- repos retire and unretire: the guard `require_admin_or_lead` (a human admin, or the crewhub lead's admin-scope key) and the domain's `require_human`
  with `admin=True`: a human admin only; the crewhub lead's admin-scope key passes the guard and is then refused by the domain's `delegated_write` wrapper
  (`delegation_invalid`), like the release-target route of part A.
- links (add, edit, remove): the owner's own session (with a trusted Origin) and the key of the project's OWN lead (agent scope, enabled). Nobody else:
  another admin and a member are `owner_only` (the route's `link_writer` guard), every other key `forbidden` (the domain's `require_link_writer`).

No route here reaches the network or git: a repo's URL is derived from its owner and name, a link's address is only checked as text. Every success is the
route's own. No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import pytest

from door_checks import (
    EXTRA_KEYS,
    Route,
    check_route,
    denied,
    door_cases,
    half_door,
    join,
)

HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
PROJECTS = "/api/projects"
SEEDED = f"{PROJECTS}/crewhub-loops"  # the project whose project-administration right the `project admin key` holds
OWNER_ONLY = {"member": "owner_only", "another admin": "owner_only"}


def _names(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n names for labels or repos that do not exist yet (the route makes them)."""
    return [{"tag": f"n{i}"} for i in range(n)]


def _labels(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n labels of the seeded project, made by the product's `POST /api/projects/{slug}/labels` (id and revision as the product answers)."""
    states = []
    for i in range(n):
        made = owner.post(
            f"{SEEDED}/labels", json={"name": f"door-l{i}", "color": "coral"}, headers=o
        )
        assert made.status_code == 201, (made.status_code, made.text[:200])
        label = made.json()["label"]
        states.append({"id": label["id"], "revision": label["revision"], "name": f"door-l{i}"})
    return states


def _label_names(owner) -> list[str]:  # type: ignore[no-untyped-def]
    return [x["name"] for x in owner.get(f"{SEEDED}/labels").json()["labels"]]


def _links(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n links of the seeded project, made by the product's `POST /api/projects/{slug}/links`."""
    states = []
    for i in range(n):
        made = owner.post(
            f"{SEEDED}/links",
            json={"label": f"Door {i}", "url": f"https://door{i}.example.com/x"},
            headers=o,
        )
        assert made.status_code == 201, (made.status_code, made.text[:200])
        states.append({"id": made.json()["link"]["id"], "n": i})
    return states


def _link_labels(owner) -> list[str]:  # type: ignore[no-untyped-def]
    return [x["label"] for x in owner.get(f"{SEEDED}/links").json()["links"]]


def _repo_body(i: int) -> dict[str, object]:
    return {"owner": "acme", "name": f"door{i}", "defaultBranch": "main"}


def _repos(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n repos of the seeded project, made by the product's `POST /api/projects/{slug}/repos`."""
    states = []
    for i in range(n):
        made = owner.post(f"{SEEDED}/repos", json=_repo_body(i), headers=o)
        assert made.status_code == 201, (made.status_code, made.text[:200])
        repo = made.json()["repo"]
        states.append({"id": repo["id"], "revision": repo["revision"], "full": repo["fullName"]})
    return states


def _retired_repos(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n RETIRED repos, made by the product's own retire route (on the revision it answered)."""
    states = _repos(door, owner, o, n)
    for state in states:
        done = owner.post(
            f"{SEEDED}/repos/{state['id']}/retire", json={"revision": state["revision"]}, headers=o
        )
        assert done.status_code == 200, (done.status_code, done.text[:200])
        state["revision"] = done.json()["repo"]["revision"]
    return states


def _repo(owner, repo_id: str) -> dict[str, object]:  # type: ignore[no-untyped-def]
    """The repo as the product lists it now, retired ones too (a fresh read)."""
    shown = owner.get(f"{SEEDED}/repos", params={"includeRetired": "1"}).json()["repos"]
    return next(r for r in shown if r["id"] == repo_id)


# The agent rule of a write that asks for a human admin or the project-administration right.
RIGHT = {"extra_keys": ("project admin key",), "codes": {"lead admin key": "delegation_invalid"}}

ROUTES: dict[str, Route] = {
    "label-create": Route(
        _names,
        lambda c, o, s: c.post(
            f"{SEEDED}/labels", json={"name": f"door-{s['tag']}", "color": "mist"}, headers=o
        ),
        success=201,
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: f"door-{s['tag']}" in _label_names(owner),
        **RIGHT,
    ),
    "label-patch": Route(
        _labels,
        lambda c, o, s: c.patch(
            f"{SEEDED}/labels/{s['id']}",
            json={"revision": s["revision"], "name": f"{s['name']}-x"},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: f"{s['name']}-x" in _label_names(owner),
        **RIGHT,
    ),
    "label-delete": Route(
        _labels,
        lambda c, o, s: c.delete(
            f"{SEEDED}/labels/{s['id']}", params={"revision": s["revision"]}, headers=o
        ),
        success=204,
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: s["name"] not in _label_names(owner),
        **RIGHT,
    ),
    "link-add": Route(
        _names,
        lambda c, o, s: c.post(
            f"{SEEDED}/links",
            json={"label": f"Door {s['tag']}", "url": "https://door.example.com/x"},
            headers=o,
        ),
        success=201,
        open_to=(),
        keys_caller="project lead",
        codes=OWNER_ONLY,
        after=lambda owner, s: f"Door {s['tag']}" in _link_labels(owner),
    ),
    "link-patch": Route(
        _links,
        lambda c, o, s: c.patch(
            f"{SEEDED}/links/{s['id']}", json={"label": f"Edited {s['n']}"}, headers=o
        ),
        open_to=(),
        keys_caller="project lead",
        codes=OWNER_ONLY,
        after=lambda owner, s: f"Edited {s['n']}" in _link_labels(owner),
    ),
    "link-delete": Route(
        _links,
        lambda c, o, s: c.delete(f"{SEEDED}/links/{s['id']}", headers=o),
        success=204,
        open_to=(),
        keys_caller="project lead",
        codes=OWNER_ONLY,
        after=lambda owner, s: f"Door {s['n']}" not in _link_labels(owner),
    ),
    "repo-create": Route(
        _names,
        lambda c, o, s: c.post(
            f"{SEEDED}/repos",
            json={"owner": "acme", "name": f"door-{s['tag']}", "defaultBranch": "main"},
            headers=o,
        ),
        success=201,
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: (
            f"acme/door-{s['tag']}"
            in [r["fullName"] for r in owner.get(f"{SEEDED}/repos").json()["repos"]]
        ),
        **RIGHT,
    ),
    "repo-patch": Route(
        _repos,
        lambda c, o, s: c.patch(
            f"{SEEDED}/repos/{s['id']}",
            json={
                "revision": s["revision"],
                "defaultBranch": "trunk",
                "seen": {"repo": s["full"], "branch": "main"},
            },
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: _repo(owner, s["id"])["defaultBranch"] == "trunk",
        **RIGHT,
    ),
    "repo-retire": Route(  # the guard lets a human admin and the crewhub lead's admin-scope key in; the domain asks for a human admin
        _repos,
        lambda c, o, s: c.post(
            f"{SEEDED}/repos/{s['id']}/retire", json={"revision": s["revision"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        codes={"lead admin key": "delegation_invalid"},
        after=lambda owner, s: _repo(owner, s["id"])["retiredAt"] is not None,
    ),
    "repo-unretire": Route(
        _retired_repos,
        lambda c, o, s: c.post(
            f"{SEEDED}/repos/{s['id']}/unretire", json={"revision": s["revision"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        codes={"lead admin key": "delegation_invalid"},
        after=lambda owner, s: _repo(owner, s["id"])["retiredAt"] is None,
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_label_link_or_repo_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


# What the crewhub lead's AGENT-scope key gets: `admin_scope_required` on the label and repo create/patch/delete routes (`auth/authorize.py` ADMIN_ROUTES asks
# for its admin scope there), `forbidden` on the others (retire and unretire: the guard `require_admin_or_lead` refuses an agent-scope key; the link routes:
# the domain's `require_link_writer`).
AGENT_SCOPE_OF_THE_LEAD = {
    name: "admin_scope_required"
    for name in ("label-create", "label-patch", "label-delete", "repo-create", "repo-patch")
}
# The agents that DO have a door are shown succeeding in the table (the project-admin right on the label and repo create/patch routes, the project's lead
# on the link routes): they are left out of the refusals below.
RIGHT_HOLDER_ROUTES = ("label-create", "label-patch", "label-delete", "repo-create", "repo-patch")
LEAD_ROUTES = ("link-add", "link-patch", "link-delete")


@pytest.mark.parametrize("name", list(ROUTES))
def test_agents_without_a_door_are_refused_whatever_their_standing(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """The lead agent of the project (`loop-lead`, except on the link routes, which are its own), the crewhub lead's ordinary key, an operator agent and (where
    the route has no door for it) an agent that holds the project-administration right are refused on every route of the table, each with its real 403."""
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    identities = {
        "crewhub lead key": EXTRA_KEYS["crewhub lead key"](real_door, owner, origin),
        "operator key": EXTRA_KEYS["operator key"](real_door, owner, origin),
    }
    if name not in LEAD_ROUTES:
        identities["project lead"] = real_door.key("loop-lead", "lead")
    if name not in RIGHT_HOLDER_ROUTES:
        identities["project admin key"] = EXTRA_KEYS["project admin key"](real_door, owner, origin)
    states = route.make(real_door, owner, origin, len(identities))
    for agent in ("clead", *(["padmin"] if "project admin key" in identities else [])):
        join(real_door, agent)  # members, so it is the route itself that refuses them
    codes = {"crewhub lead key": AGENT_SCOPE_OF_THE_LEAD.get(name, "forbidden")}
    for (who, client), state in zip(identities.items(), states, strict=True):
        denied(lambda c, s=state: route.send(c, origin, s), {who: client}, 403, codes, "forbidden")
