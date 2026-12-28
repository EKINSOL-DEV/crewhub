"""CL-610.9 (projects, part D1): the 9 report WRITE routes that no test sent through the real door, with `real_door` (nothing overridden) and `door_checks`.
One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes (a report, a comment, an archive batch: no SQL row), how it is
called, who it is open to, the real code of each class it refuses and what a success is; `door_checks.check_route` reads it in the halves `keys`, `refused`,
`owner`, `member` and `another admin`: no credential is 401; every class the route is not open to is 403 with its real code; every class it IS open to (the
extra agent keys too) gets the route's own success, each on a state of its own.

Who each is open to (docs/route-access.txt: every route has `require_user` and the write boundary `covered:project_slug`, in `log` mode here; that is NOT the
whole decision, the domain is):
- change, delete, archive or restore a report, delete a comment: its AUTHOR (a person or an agent) or a human ADMIN (the owner, another admin);
  everybody else is `forbidden` (a member who did not write it, the project's lead, an operator, an agent with the project-administration right,
  the crewhub lead's keys). The author as a member is shown in `test_an_author_who_is_a_member_changes_what_they_wrote`.
- edit a comment: its AUTHOR only (even an admin is `forbidden`).
- archive many (`reports/archive`) and undo a batch: a human ADMIN only.
- export: every signed-in PERSON, and an agent that is a member of the project, its lead or an operator (`write_boundary.judge`, whatever the mode); any
  other agent is told the project does not exist (`not_found`).
The key classes the key tables do not admit to these routes (builder, reader, viewer, probe, gate-sync, host) are refused before the route runs, and the crewhub
lead's ADMIN-scope key too (`forbidden`: "outside the admin key scope", `auth/deps.py`): these are not admin-scope routes.

The bulk archive takes reports older than 7 days: `report_archive.utcnow` is moved 8 days on for this module, so the reports the product just made are old
enough (nothing is written by hand). The export writes its zip into the test's own uploads folder (a temporary folder) and sends it; its background task
removes it. No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

from datetime import timedelta

import pytest

from door_checks import (
    EXTRA_KEYS,
    OUTSIDE,
    Route,
    _agent_made_by_the_owner,
    check_route,
    denied,
    door_cases,
    half_door,
    join,
    member_key,
)
from roles_stand import roles_off

HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
PEOPLE = ("member", "another admin")  # the export is every signed-in person's
P = "/api/projects/crewhub-loops/reports"
AUTHOR = "rauth"  # the agent that writes the states made for the extra key `report author key`


@pytest.fixture(autouse=True)
def _a_week_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bulk archive's cutoff is `utcnow() - 7 days` in `domain/report_archive`: move that module's clock 8 days on, so the product's new reports count as old."""
    import crewhub_loops.domain.report_archive as archive

    real = archive.utcnow
    monkeypatch.setattr(archive, "utcnow", lambda: real() + timedelta(days=8))


def _writers(door, owner, n, authors):  # type: ignore[no-untyped-def]
    """Who writes each of n states: `authors` if given, else the owner for the first and the agent `rauth` (made by the product) for the rest."""
    if authors is not None:
        return list(authors)
    clients = [owner]
    if n > 1:
        _agent_made_by_the_owner(owner, {"origin": door.origin}, AUTHOR)
        clients += [member_key(door, AUTHOR)] * (n - 1)
    return clients


def _reports(door, owner, o, n, authors=None):  # type: ignore[no-untyped-def]
    """n reports of `crewhub-loops`, made by the product's `POST /api/projects/{slug}/reports`, each by its writer."""
    states = []
    for i, who in enumerate(_writers(door, owner, n, authors)):
        made = who.post(P, json={"title": f"R{i}", "summary": "s"}, headers=o)
        assert made.status_code == 201, (made.status_code, made.text[:200])
        report = made.json()["report"]
        states.append({"number": report["number"], "version": report["version"], "i": i})
    return states


def _archived(door, owner, o, n, authors=None):  # type: ignore[no-untyped-def]
    """n archived reports: made as above, then archived by the owner through the product's `POST .../reports/{number}/archive`."""
    states = _reports(door, owner, o, n, authors)
    for state in states:
        done = owner.post(f"{P}/{state['number']}/archive", headers=o)
        assert done.status_code == 200, (done.status_code, done.text[:200])
    return states


def _comments(door, owner, o, n, authors=None):  # type: ignore[no-untyped-def]
    """n reports (by the owner), each with a comment by its writer (`POST .../reports/{number}/comments`)."""
    states = []
    for i, who in enumerate(_writers(door, owner, n, authors)):
        report = owner.post(P, json={"title": f"R{i}", "summary": "s"}, headers=o).json()["report"]
        made = who.post(
            f"{P}/{report['number']}/comments", json={"bodyMarkdown": f"c{i}"}, headers=o
        )
        assert made.status_code == 201, (made.status_code, made.text[:200])
        states.append({"number": report["number"], "id": made.json()["comment"]["id"], "i": i})
    return states


def _preview(door, owner, o, n):  # type: ignore[no-untyped-def]
    """One state: three reports and the product's own preview of what a bulk archive takes (`GET .../reports/archive/preview`)."""
    _reports(door, owner, o, 3)
    seen = owner.get(f"{P}/archive/preview", params={"olderThanDays": 7}).json()
    assert seen["count"] == 3, seen["count"]
    return [
        {"reports": [{"number": r["number"], "version": r["version"]} for r in seen["reports"]]}
    ] * n


def _batch(door, owner, o, n):  # type: ignore[no-untyped-def]
    """One archived batch, made by the product's `POST .../reports/archive` (the id it answers)."""
    [state] = _preview(door, owner, o, 1)
    made = owner.post(f"{P}/archive", json={"olderThanDays": 7, **state}, headers=o)
    assert made.status_code == 200 and made.json()["count"] == 3, made.text[:200]
    return [{"batch": made.json()["batch"]}] * n


def _shown(owner, number: int, **params):  # type: ignore[no-untyped-def]
    """The report as the product lists it now (archived ones too), or None when it is not listed."""
    shown = owner.get(P, params={"archived": "1", **params}).json()["reports"]
    return next((r for r in shown if r["number"] == number), None)


def _zip(response) -> bool:  # type: ignore[no-untyped-def]
    return response.headers["content-type"] == "application/zip" and response.content[:2] == b"PK"


AUTHOR_OR_ADMIN = {"open_to": HUMAN_ADMINS, "extra_keys": ("report author key",)}

ROUTES: dict[str, Route] = {
    "archive-batch": Route(
        _preview,
        lambda c, o, s: c.post(f"{P}/archive", json={"olderThanDays": 7, **s}, headers=o),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: (
            owner.get(P, params={"onlyArchived": "1"}).json()["archivedCount"] == 3
        ),
    ),
    "undo-batch": Route(
        _batch,
        lambda c, o, s: c.post(f"{P}/archive/{s['batch']}/undo", headers=o),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: (
            owner.get(P, params={"onlyArchived": "1"}).json()["archivedCount"] == 0
        ),
    ),
    "export": Route(
        _reports,  # a project with a report in it
        lambda c, o, s: c.post(f"{P}/export", headers=o),
        open_to=PEOPLE,
        extra_keys=("project lead key", "operator key", "project member lead key"),
        outsider=True,
        codes={"lead key": "not_a_member"},
        statuses={"lead key": 404},
        check=_zip,
    ),
    "report-patch": Route(
        _reports,
        lambda c, o, s: c.patch(
            f"{P}/{s['number']}", json={"title": f"Edited {s['i']}"}, headers=o
        ),
        after=lambda owner, s: _shown(owner, s["number"])["title"] == f"Edited {s['i']}",
        **AUTHOR_OR_ADMIN,
    ),
    "report-delete": Route(
        _reports,
        lambda c, o, s: c.delete(f"{P}/{s['number']}", headers=o),
        success=204,
        after=lambda owner, s: _shown(owner, s["number"]) is None,
        **AUTHOR_OR_ADMIN,
    ),
    "report-archive": Route(
        _reports,
        lambda c, o, s: c.post(f"{P}/{s['number']}/archive", headers=o),
        after=lambda owner, s: _shown(owner, s["number"], onlyArchived="1") is not None,
        **AUTHOR_OR_ADMIN,
    ),
    "report-restore": Route(
        _archived,
        lambda c, o, s: c.post(f"{P}/{s['number']}/restore", headers=o),
        after=lambda owner, s: _shown(owner, s["number"])["archivedAt"] is None,
        **AUTHOR_OR_ADMIN,
    ),
    "comment-delete": Route(
        _comments,
        lambda c, o, s: c.delete(f"{P}/{s['number']}/comments/{s['id']}", headers=o),
        success=204,
        after=lambda owner, s: (
            [
                c
                for c in owner.get(f"{P}/{s['number']}/comments").json()["comments"]
                if c["id"] == s["id"]
            ][0]["deletedAt"]
            is not None
        ),
        **AUTHOR_OR_ADMIN,
    ),
    "comment-patch": Route(  # the author only: an admin who did not write it is refused too
        _comments,
        lambda c, o, s: c.patch(
            f"{P}/{s['number']}/comments/{s['id']}",
            json={"bodyMarkdown": f"edited {s['i']}"},
            headers=o,
        ),
        open_to=(),
        extra_keys=("report author key",),
        after=lambda owner, s: (
            owner.get(f"{P}/{s['number']}/comments").json()["comments"][0]["bodyMarkdown"]
            == f"edited {s['i']}"
        ),
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_report_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


# The routes where the author is admitted; a member who wrote the state is shown succeeding on it (the table above has the owner write it).
AUTHOR_ROUTES = (
    "report-patch",
    "report-delete",
    "report-archive",
    "report-restore",
    "comment-delete",
    "comment-patch",
)


@pytest.mark.parametrize("name", AUTHOR_ROUTES)
def test_an_author_who_is_a_member_changes_what_they_wrote(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """A MEMBER (not an admin) who wrote the report or the comment is admitted by the domain's author rule: the route's own success on their own state."""
    route = ROUTES[name]
    owner, origin, member = half_door(real_door, "member")
    [state] = route.make(real_door, owner, origin, 1, authors=[member])
    got = route.send(member, origin, state)
    assert got.status_code == route.success, (got.status_code, got.text[:120])
    assert route.after(owner, state)


# The agents the route does not admit, whatever their standing: the project's lead, an operator, an agent that holds the project-administration right, a MEMBER
# agent and the crewhub lead's ordinary key. On the report routes each is `forbidden` (not the author, not an admin); on the export, the three that are not
# members, leads or operators are told `not_found`.
NOT_ADMITTED = {
    name: (
        "project lead",
        "operator key",
        "project admin key",
        "project member lead key",
        "crewhub lead key",
    )
    for name in ROUTES
    if name != "export"
}
NOT_ADMITTED["export"] = ("project admin key", "crewhub lead key")


@pytest.mark.parametrize("name", list(ROUTES))
def test_agents_the_route_does_not_admit_are_refused(real_door, name) -> None:  # type: ignore[no-untyped-def]
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    makers = {
        "project lead": lambda: real_door.key("loop-lead", "lead"),
        **{k: (lambda k=k: EXTRA_KEYS[k](real_door, owner, origin)) for k in EXTRA_KEYS},
    }
    identities = {who: makers[who]() for who in NOT_ADMITTED[name]}
    if name != "export":  # members, so it is the route itself that refuses them
        for agent in ("clead", "padmin"):
            join(real_door, agent)
    states = route.make(real_door, owner, origin, len(identities))
    want = "not_a_member" if name == "export" else "forbidden"
    status = 404 if name == "export" else 403
    for (who, client), state in zip(identities.items(), states, strict=True):
        denied(lambda c, s=state: route.send(c, origin, s), {who: client}, status, want, want)


def test_with_the_roles_off_the_route_itself_refuses_an_export_by_an_outsider(real_door) -> None:  # type: ignore[no-untyped-def]
    """The answer of before the project roles: nobody asks first whether the agent is a member."""
    owner, origin, clients = half_door(real_door, "keys", outsider=True)
    roles_off(real_door.db)
    asked = {
        "lead key": clients["lead key"],
        **{k: EXTRA_KEYS[k](real_door, owner, origin) for k in OUTSIDE},
    }
    route = ROUTES["export"]
    states = route.make(real_door, owner, origin, len(asked))
    for (who, client), state in zip(asked.items(), states, strict=True):
        denied(lambda c, s=state: route.send(c, origin, s), {who: client}, 404, "not_found")
