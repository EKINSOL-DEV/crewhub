"""CL-610.9 (releases): the 7 WRITE routes of `/api/releases/{release_id}` that no test sent through the real door, with `real_door` (nothing overridden) and
`door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes (no SQL row), how it is called, who it is open to, the real
code of each class it refuses and what a success is; `door_checks.check_route` reads it in the halves `keys`, `refused`, `owner`, `member` and `another admin`: no
credential is 401; every class the route is not open to is 403 with its real code; every class it IS open to gets the route's own success, each on a state of its own.

Who each is open to (docs/route-access.txt AND the domain behind each guard):
- `DELETE /releases/{id}`, `POST` and `DELETE /releases/{id}/publish-request`: any PERSON (`require_human`); an agent is `forbidden`. A person deletes a draft.
- `PATCH /releases/{id}`: a person or a LEAD agent (`require_human_or_lead`); the DOMAIN lets a lead agent in only when it is the release's requested lead (the
  project's lead, `loop-lead`); any other lead agent is `forbidden` there, every non-lead agent at the door.
- `POST /releases/{id}/publish`: a person or a lead agent at the door. The requested lead publishes (no `force`) while a publish request is open
  (`test_the_requested_lead_publishes...`); an ADMIN publishes with `force` (the table); a member, or an admin without `force`, is 403 `publish_not_requested`.
- `POST /releases/{id}/tag` and `/app-note`: an ADMIN (the owner, another admin) or the PROJECT's lead agent (`loop-lead`; a tag only while a publish request is
  open); a member and any other agent are `forbidden`.

NOTHING PUBLISHES ANYWHERE. These routes only record rows: a publish moves the carrier ticket to Review, a tag stores the link and sha the project lead made on GitHub
(`check_tag_url`: "Never fetched"), an app note stores a link or a reason. The signing and upload of the release flow (CL-594: minisign, R2, `git tag`, `gh`) are
host scripts under `infra/release-job`, never code of this service. Three guards say so, and fail the test if it is wrong:
(1) EVERY release variable (`CHL_RELEASE_*`, `CHL_GIT_TOKEN`, `CHL_R2_*`) is removed from the environment for EVERY test of the suite and watched (`tests/release_env.py`,
    installed by `conftest.py` before any fixture builds an app; its tests are `test_release_env.py`): a read of one fails the test at its end;
(2) the live-paths guard (`live_paths_guard.py`) protects the known places of real minisign keys (`~/.minisign`, every `*.key` under `~/.config`, the dossier's release
    folder), the real home from the password database: a touch fails the test (its bite cases are in `test_live_paths_guard.py`);
(3) every outside function these routes (and their state) can reach is a fake that FAILS the test (`NEVER_CALLED`, named below with where it was found), on top of the
    shared door guard's process fakes (no git, gh or minisign can start).
Test values are plainly fake ('TEST ONLY', fixed). No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import http.client
import json
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import deploy_head, release_actions
from crewhub_loops.domain import releases as releases_domain
from door_checks import (
    PROJECT_LEAD,
    Route,
    check_route,
    door_cases,
    error_code,
    half_door,
    join,
    move_to,
)
from lifecycle_world import package_gone, watch_answers
from owner_id import OWNER_ID

ANY_HUMAN = ("member", "another admin")
HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
PROJECTS = "/api/projects"
RELEASES = "/api/releases"
SHA = "0123456789abcdef0123456789abcdef01234567"  # TEST ONLY: a fixed 40-hex string, the commit a tag points at; no key, no secret

# (3) every outside function these routes (and the state they need) can reach, replaced by a fake that FAILS the test when it is called. Found by reading the source:
# `grep` of `services/api/src` for HTTP clients, sockets, S3/R2 clients, signing and git/gh found NO call in any release route or domain function (`domain/releases.py`,
# `domain/release_actions.py`, `api/routers/releases.py`, `api/serializers_releases.py` import nothing of the kind and read no environment variable); the only outside
# reaches the service has are these, which a release state or route could only get to by mistake:
NEVER_CALLED = (
    "crewhub_loops.domain.deploy_head.github_head",  # GitHub: the deploy's branch commit (`domain/deploy_head.py`, httpx)
    "crewhub_loops.domain.claude_install.default_fetch",  # an HTTPS download to a vendor host (`domain/claude_install.py`, http.client)
    "crewhub_loops.domain.claude_install.default_fetch_file",
    "httpx.HTTPTransport.handle_request",  # every real httpx client: link previews (`links/fetcher.py`, `links/plugins/*`), plugins (`plugins/http.py`), deploy_head;
    "httpx.AsyncHTTPTransport.handle_async_request",  # the TestClient has its own transport, so it is not in the way
    "http.client.HTTPConnection.connect",  # the stdlib client (`healthcheck.py`, `claude_install.py`)
    "http.client.HTTPSConnection.connect",
    "socket.socket.connect",  # any outgoing connection: dl.crewhub.dev, apps.ekin.cloud, R2, GitHub
    "socket.socket.connect_ex",
    "socket.create_connection",
)
# No S3/R2 client (boto3, minio, ...) is a dependency of the service (`pyproject.toml`), nothing in `src` names minisign, rclone or `infra/release-job`; `git` and `gh`
# could only be started through `subprocess`/`os`, which the shared door guard (`_door_guard`, CL-634) already replaces with fakes that fail.
CALLS: list[str] = []


@pytest.fixture(autouse=True)
def _module_state(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Per test: the outside functions failing. At the end: not one of them was called. (The release variables are the suite's, `release_env`.)"""
    CALLS.clear()

    def refuse(name: str):  # type: ignore[no-untyped-def]
        def fake(*args, **kwargs):  # type: ignore[no-untyped-def]
            CALLS.append(name)
            raise AssertionError(f"{name} was called: a release route reached outside work")

        return fake

    for name in NEVER_CALLED:
        monkeypatch.setattr(name, refuse(name))
    yield
    assert not CALLS, CALLS


# -- state: a release made by the product's routes ---------------------------------------------------------------------------------------------------------


def _json(response: Any, status: int) -> dict[str, Any]:
    assert response.status_code == status, (response.status_code, response.text[:200])
    return dict(response.json())


def _draft(
    door: Any,
    owner: Any,
    o: dict[str, str],
    i: int,
    *,
    request: bool = False,
    notes: bool = False,
    app_note: str | None = None,
) -> dict[str, Any]:
    """One DRAFT release on a project of its own (a project holds one draft): the project, its releases feature on, a GitHub release repo and target, one Done
    ticket, then `POST /api/projects/{slug}/releases` (version 1.0.0). With `request`: the person's publish request; with `notes`: notes written by `PATCH`;
    with `app_note`: the project's own app-note setting. Returns the release id, its revision as the product shows it and the repo name."""
    slug = f"rel{i}"
    repo_name = f"app{i}"
    made = owner.post(
        PROJECTS,
        json={
            "slug": slug,
            "key": f"RL{chr(65 + i)}",
            "name": f"Release {i}",
            "leadId": PROJECT_LEAD,
        },
        headers=o,
    )
    _json(made, 201)
    on = owner.put(
        f"{PROJECTS}/{slug}/features",
        json={"key": "releases", "value": True, "revision": 0},
        headers=o,
    )
    _json(on, 200)
    repo = _json(
        owner.post(
            f"{PROJECTS}/{slug}/repos",
            json={
                "owner": "acme",
                "name": repo_name,
                "defaultBranch": "main",
                "releaseScheme": "semver",
            },
            headers=o,
        ),
        201,
    )
    revision = owner.get(f"{PROJECTS}/{slug}").json()["project"]["revision"]
    target = owner.put(
        f"{PROJECTS}/{slug}/release-target",
        json={
            "projectRevision": revision,
            "repoId": repo["repo"]["id"],
            "seen": {"repo": f"acme/{repo_name}", "branch": "main"},
        },
        headers=o,
    )
    _json(target, 200)
    if app_note is not None:
        revision = owner.get(f"{PROJECTS}/{slug}").json()["project"]["revision"]
        _json(
            owner.patch(
                f"{PROJECTS}/{slug}", json={"appNote": app_note, "revision": revision}, headers=o
            ),
            200,
        )
    ticket = _json(
        owner.post(
            "/api/tickets", json={"project": slug, "title": "Ship it", "kind": "task"}, headers=o
        ),
        201,
    )["ticket"]
    done = move_to(owner, o, ticket, "done")
    created = _json(
        owner.post(
            f"{PROJECTS}/{slug}/releases",
            json={"tickets": [{"id": done["id"], "version": done["version"]}], "version": "1.0.0"},
            headers=o,
        ),
        201,
    )["release"]
    release = {"id": created["id"], "repo": repo_name, "slug": slug}
    if door.db.query_one("SELECT 1 FROM agents WHERE principal_id = 'boss'"):
        join(door, "boss", slug)  # the lead key of `key_classes`: the route itself refuses it
    if notes:
        shown = _json(owner.get(f"{RELEASES}/{release['id']}"), 200)["release"]
        _json(
            owner.patch(
                f"{RELEASES}/{release['id']}",
                json={"revision": shown["revision"], "bodyMarkdown": "TEST ONLY: what changed"},
                headers=o,
            ),
            200,
        )
    if request:
        shown = _json(owner.get(f"{RELEASES}/{release['id']}"), 200)["release"]
        _json(
            owner.post(
                f"{RELEASES}/{release['id']}/publish-request",
                json={"revision": shown["revision"]},
                headers=o,
            ),
            200,
        )
    release["revision"] = _json(owner.get(f"{RELEASES}/{release['id']}"), 200)["release"][
        "revision"
    ]
    return release


def _drafts(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [_draft(door, owner, o, i) for i in range(n)]


def _requested(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [_draft(door, owner, o, i, request=True) for i in range(n)]


def _ready(door, owner, o, n):  # type: ignore[no-untyped-def]
    """Notes written and a publish request open: what a publish needs."""
    return [_draft(door, owner, o, i, request=True, notes=True) for i in range(n)]


def _own_note(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [_draft(door, owner, o, i, app_note="own") for i in range(n)]


def _shown(owner: Any, state: dict[str, Any]) -> dict[str, Any]:
    return dict(owner.get(f"{RELEASES}/{state['id']}").json()["release"])


def _tag_url(state: dict[str, Any]) -> str:
    return f"https://github.com/acme/{state['repo']}/releases/tag/v1.0.0"


ROUTES = {
    "delete": Route(
        _drafts,
        lambda c, o, s: c.delete(
            f"{RELEASES}/{s['id']}", params={"revision": s["revision"]}, headers=o
        ),
        success=204,
        open_to=ANY_HUMAN,
        after=lambda owner, s: owner.get(f"{RELEASES}/{s['id']}").status_code == 404,
    ),
    "patch": Route(
        _drafts,
        lambda c, o, s: c.patch(
            f"{RELEASES}/{s['id']}", json={"revision": s["revision"], "title": "Renamed"}, headers=o
        ),
        open_to=ANY_HUMAN,
        keys_caller="project lead",
        after=lambda owner, s: _shown(owner, s)["title"] == "Renamed",
    ),
    "publish-request": Route(
        _drafts,
        lambda c, o, s: c.post(
            f"{RELEASES}/{s['id']}/publish-request", json={"revision": s["revision"]}, headers=o
        ),
        open_to=ANY_HUMAN,
        after=lambda owner, s: _shown(owner, s)["publishRequest"] is not None,
    ),
    "publish-request-withdraw": Route(
        _requested,
        lambda c, o, s: c.delete(
            f"{RELEASES}/{s['id']}/publish-request", params={"revision": s["revision"]}, headers=o
        ),
        open_to=ANY_HUMAN,
        after=lambda owner, s: _shown(owner, s).get("publishRequest") is None,
    ),
    "publish": Route(
        _ready,
        lambda c, o, s: c.post(
            f"{RELEASES}/{s['id']}/publish",
            json={"revision": s["revision"], "force": True},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        codes={"member": "publish_not_requested"},  # 403: a member cannot force a publish
        after=lambda owner, s: _shown(owner, s)["state"] == "published",
    ),
    "tag": Route(
        _requested,
        lambda c, o, s: c.post(
            f"{RELEASES}/{s['id']}/tag",
            json={"revision": s["revision"], "url": _tag_url(s), "sha": SHA},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        keys_caller="project lead",
        after=lambda owner, s: _shown(owner, s)["tagSha"] == SHA,
    ),
    "app-note": Route(
        _own_note,
        lambda c, o, s: c.post(
            f"{RELEASES}/{s['id']}/app-note",
            json={"revision": s["revision"], "skipped": "TEST ONLY: no app for this one"},
            headers=o,
        ),
        open_to=HUMAN_ADMINS,
        keys_caller="project lead",
        after=lambda owner, s: _shown(owner, s)["appNote"]["state"] == "skipped",
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_release_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


PUBLISH_CASES = {
    "the requested lead, a request open": ("lead", False, True, 200, ""),
    "the requested lead with force": ("lead", True, True, 403, "forbidden"),
    "the requested lead, no request open": ("lead", False, False, 403, "publish_not_requested"),
    "the owner without force": ("owner", False, True, 403, "publish_not_requested"),
}


@pytest.mark.parametrize("case", list(PUBLISH_CASES))
def test_a_publish_by_the_lead_or_without_force(real_door, case) -> None:  # type: ignore[no-untyped-def]
    """The door of `publish` for who the table's `force` call does not show: the requested lead publishes with no `force` while a request is open; with `force`
    it is refused; with no request open it is refused; a person who is not forcing is told to ask the lead. A refusal changes nothing."""
    who, force, requested, status, code = PUBLISH_CASES[case]
    owner, o, _ = half_door(real_door, "owner")
    caller = real_door.key(PROJECT_LEAD, "lead") if who == "lead" else owner
    state = _draft(real_door, owner, o, 0, request=requested, notes=True)
    got = caller.post(
        f"{RELEASES}/{state['id']}/publish",
        json={"revision": state["revision"], "force": force},
        headers=o,
    )
    assert got.status_code == status, (got.status_code, got.text[:120])
    if code:
        assert error_code(got) == code
    assert _shown(owner, state)["state"] == ("published" if status == 200 else "draft")


def test_the_project_lead_records_a_tag_only_while_a_publish_request_is_open(real_door) -> None:  # type: ignore[no-untyped-def]
    owner, o, _ = half_door(real_door, "owner")
    state = _draft(real_door, owner, o, 0)  # no request
    got = real_door.key(PROJECT_LEAD, "lead").post(
        f"{RELEASES}/{state['id']}/tag",
        json={"revision": state["revision"], "url": _tag_url(state), "sha": SHA},
        headers=o,
    )
    assert (got.status_code, error_code(got)) == (403, "publish_not_requested")
    assert _shown(owner, state)["tagSha"] is None


# -- CL-835: an admin deletes a tagged draft that is not published ---------------------------------------------------------------------------------------


def _tagged(
    door: Any, owner: Any, o: dict[str, str], *, request: bool = False, notes: bool = False
) -> dict[str, Any]:
    """A draft the owner (an admin may tag at any time) tagged with `_tag_url`; with `request`, a person's publish request is open first and stays open;
    with `notes`, notes are written (what a publish needs)."""
    state = _draft(door, owner, o, 0, request=request, notes=notes)
    tagged = owner.post(
        f"{RELEASES}/{state['id']}/tag",
        json={"revision": state["revision"], "url": _tag_url(state), "sha": SHA},
        headers=o,
    )
    state["revision"] = _json(tagged, 200)["release"]["revision"]
    return state


def _delete(caller: Any, o: dict[str, str], state: dict[str, Any]) -> Any:
    return caller.delete(
        f"{RELEASES}/{state['id']}", params={"revision": state["revision"]}, headers=o
    )


def _last_deleted(door: Any, state: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    row = door.db.query_one(
        "SELECT * FROM events WHERE type = 'release.deleted'"
        " AND json_extract(payload, '$.releaseId') = ? ORDER BY seq DESC LIMIT 1",
        (state["id"],),
    )
    assert row is not None
    return row, json.loads(row["payload"])


def test_an_admin_deletes_a_tagged_draft_and_the_audit_names_it(real_door) -> None:  # type: ignore[no-untyped-def]
    """204, the row is gone, the member is back in Done (not archived), and `release.deleted` says who, when, the version and the tag URL."""
    owner, o, _ = half_door(real_door, "owner")
    state = _tagged(real_door, owner, o)
    members = [
        r["ticket_id"]
        for r in real_door.db.query(
            "SELECT ticket_id FROM release_tickets WHERE release_id = ?", (state["id"],)
        )
    ]
    assert members
    assert _delete(owner, o, state).status_code == 204
    assert owner.get(f"{RELEASES}/{state['id']}").status_code == 404
    for ticket_id in members:
        ticket = real_door.db.query_one(
            "SELECT status, archived_at FROM tickets WHERE id = ?", (ticket_id,)
        )
        assert (ticket["status"], ticket["archived_at"]) == ("done", None)
    event, payload = _last_deleted(real_door, state)
    assert event["actor_id"] == OWNER_ID and event["ts"]
    assert payload == {
        "releaseId": state["id"],
        "tombstone": False,
        "tagged": True,
        "version": "1.0.0",
        "tagUrl": _tag_url(state),
        "publishRequestWithdrawn": False,
    }


REFUSED_TAGGED = {
    "an agent": lambda door: door.key("some-agent", "lead"),
    "the project lead agent": lambda door: door.key(PROJECT_LEAD, "lead"),
    "a person who is not an admin": lambda door: door.session("bob", "member"),
}


@pytest.mark.parametrize("who", list(REFUSED_TAGGED))
def test_only_an_admin_deletes_a_tagged_draft(real_door, who) -> None:  # type: ignore[no-untyped-def]
    """403 for every other caller; nothing changes (the same revision, still tagged)."""
    owner, o, _ = half_door(real_door, "owner")
    state = _tagged(real_door, owner, o)
    caller = REFUSED_TAGGED[who](real_door)
    if who == "an agent":
        join(real_door, "some-agent", state["slug"])
    got = _delete(caller, o, state)
    assert (got.status_code, error_code(got)) == (403, "forbidden")
    shown = _shown(owner, state)
    assert (shown["revision"], shown["tagSha"]) == (state["revision"], SHA)


def test_a_published_release_stays_as_today(real_door) -> None:  # type: ignore[no-untyped-def]
    """A person who is not an admin is refused (403, as before CL-835); the admin's delete is the tombstone, as before."""
    owner, o, _ = half_door(real_door, "owner")
    state = _draft(real_door, owner, o, 0, request=True, notes=True)
    published = owner.post(
        f"{RELEASES}/{state['id']}/publish",
        json={"revision": state["revision"], "force": True},
        headers=o,
    )
    state["revision"] = _json(published, 200)["release"]["revision"]
    got = _delete(real_door.session("bob", "member"), o, state)
    assert (got.status_code, error_code(got)) == (403, "forbidden")
    assert _shown(owner, state)["deletedAt"] is None
    assert _delete(owner, o, state).status_code == 204
    assert _shown(owner, state)["deletedAt"] is not None
    assert _last_deleted(real_door, state)[1] == {"releaseId": state["id"], "tombstone": True}


def test_an_admin_deleting_a_tagged_published_release_makes_the_tombstone(real_door) -> None:  # type: ignore[no-untyped-def]
    """Tagged AND published: the admin's delete is the existing tombstone (`deleted_at` set, the row, its memberships and archived tickets kept), never
    the delete of a tagged draft (no row removed, no member back in Done, no tagged-draft audit keys)."""
    owner, o, _ = half_door(real_door, "owner")
    state = _tagged(real_door, owner, o, request=True, notes=True)
    published = owner.post(
        f"{RELEASES}/{state['id']}/publish",
        json={"revision": state["revision"], "force": True},
        headers=o,
    )
    state["revision"] = _json(published, 200)["release"]["revision"]
    members = real_door.db.query(
        "SELECT ticket_id FROM release_tickets WHERE release_id = ?", (state["id"],)
    )
    assert members
    assert _delete(owner, o, state).status_code == 204
    row = real_door.db.query_one(
        "SELECT deleted_at, deleted_by, tagged_at FROM releases WHERE id = ?", (state["id"],)
    )
    assert row is not None and row["deleted_at"] and row["deleted_by"] == OWNER_ID
    assert row["tagged_at"]
    kept = real_door.db.query(
        "SELECT ticket_id FROM release_tickets WHERE release_id = ?", (state["id"],)
    )
    assert [r["ticket_id"] for r in kept] == [r["ticket_id"] for r in members]
    for member in members:
        ticket = real_door.db.query_one(
            "SELECT archived_at FROM tickets WHERE id = ?", (member["ticket_id"],)
        )
        assert ticket["archived_at"] is not None
    assert _last_deleted(real_door, state)[1] == {"releaseId": state["id"], "tombstone": True}


def test_any_person_still_deletes_an_untagged_draft(real_door) -> None:  # type: ignore[no-untyped-def]
    owner, o, _ = half_door(real_door, "owner")
    state = _draft(real_door, owner, o, 0)
    assert _delete(real_door.session("bob", "member"), o, state).status_code == 204
    assert owner.get(f"{RELEASES}/{state['id']}").status_code == 404
    assert _last_deleted(real_door, state)[1] == {"releaseId": state["id"], "tombstone": False}


def test_an_admin_deletes_a_tagged_draft_with_an_open_publish_request(real_door) -> None:  # type: ignore[no-untyped-def]
    """The request is withdrawn first in the same delete: its `publish_withdrawn` event, its delivery settled as withdrawn; the audit names both."""
    owner, o, _ = half_door(real_door, "owner")
    state = _tagged(real_door, owner, o, request=True)
    asked = real_door.db.query(
        "SELECT d.id FROM deliveries d JOIN events e ON e.seq = d.event_seq"
        " WHERE d.reason = 'release' AND json_extract(e.payload, '$.releaseId') = ?"
        " AND json_extract(e.payload, '$.code') = 'publish_requested'",
        (state["id"],),
    )
    assert len(asked) == 1
    assert _delete(owner, o, state).status_code == 204
    delivery = real_door.db.query_one(
        "SELECT state, last_error FROM deliveries WHERE id = ?", (asked[0]["id"],)
    )
    assert (delivery["state"], delivery["last_error"]) == ("obsolete", "publish_withdrawn")
    withdrawn = real_door.db.query_one(
        "SELECT seq, actor_id FROM events WHERE type = 'release.updated'"
        " AND json_extract(payload, '$.releaseId') = ?"
        " AND json_extract(payload, '$.code') = 'publish_withdrawn'",
        (state["id"],),
    )
    assert withdrawn is not None and withdrawn["actor_id"] == OWNER_ID
    event, payload = _last_deleted(real_door, state)
    assert event["actor_id"] == OWNER_ID
    assert withdrawn["seq"] < event["seq"]  # the withdrawal first, then the delete
    assert payload["publishRequestWithdrawn"] is True and payload["tagUrl"] == _tag_url(state)


def _published_tagged(door: Any, owner: Any, o: dict[str, str]) -> dict[str, Any]:
    state = _tagged(door, owner, o, request=True, notes=True)
    published = owner.post(
        f"{RELEASES}/{state['id']}/publish",
        json={"revision": state["revision"], "force": True},
        headers=o,
    )
    state["revision"] = _json(published, 200)["release"]["revision"]
    return state


STALE_ROLE = {
    "a tagged draft": _tagged,
    "a published release": _published_tagged,
}


@pytest.mark.parametrize("what", list(STALE_ROLE))
def test_an_admin_role_lost_before_the_write_is_refused(real_door, what) -> None:  # type: ignore[no-untyped-def]
    """The route reads the role before the write transaction; the delete reads it again inside it. A person the route still took for an admin (here: a
    member, `is_admin=True` as a role read before a demotion would give) is 403 and nothing changes."""
    owner, o, _ = half_door(real_door, "owner")
    state = STALE_ROLE[what](real_door, owner, o)
    real_door.session("bob", "member")
    with pytest.raises(ApiError) as refused:
        releases_domain.delete_release(
            real_door.db,
            None,
            state["id"],
            actor_id="bob",
            is_admin=True,
            revision=state["revision"],
        )
    assert (refused.value.status, refused.value.code) == (403, "forbidden")
    shown = _shown(owner, state)
    assert (shown["revision"], shown["deletedAt"]) == (state["revision"], None)


def test_a_failed_withdrawal_deletes_nothing(real_door, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The withdrawal and the delete are one transaction: when the withdrawal fails at its last step, the release, its open request, its delivery and the
    event log are as they were."""
    owner, o, _ = half_door(real_door, "owner")
    state = _tagged(real_door, owner, o, request=True)
    before = real_door.db.query_one("SELECT * FROM releases WHERE id = ?", (state["id"],))
    last_seq = real_door.db.query_one("SELECT MAX(seq) AS seq FROM events")["seq"]
    deliveries = [
        dict(r) for r in real_door.db.query("SELECT id, state FROM deliveries ORDER BY id")
    ]

    def fail(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("TEST ONLY: the withdrawal failed")

    monkeypatch.setattr(release_actions, "withdraw_publish_request_deliveries", fail)
    with pytest.raises(RuntimeError, match="TEST ONLY"):
        releases_domain.delete_release(
            real_door.db,
            None,
            state["id"],
            actor_id=OWNER_ID,
            is_admin=True,
            revision=state["revision"],
        )
    after = real_door.db.query_one("SELECT * FROM releases WHERE id = ?", (state["id"],))
    assert after is not None and dict(after) == dict(before)
    assert after["publish_requested_at"] is not None
    assert real_door.db.query_one("SELECT MAX(seq) AS seq FROM events")["seq"] == last_seq
    assert [
        dict(r) for r in real_door.db.query("SELECT id, state FROM deliveries ORDER BY id")
    ] == deliveries


def test_a_stale_revision_deletes_nothing(real_door) -> None:  # type: ignore[no-untyped-def]
    """The delete of a tagged draft sent with an older revision (a page that did not see the tag) is 409 and nothing changes."""
    owner, o, _ = half_door(real_door, "owner")
    state = _tagged(real_door, owner, o, request=True)
    got = _delete(owner, o, {**state, "revision": state["revision"] - 1})
    assert (got.status_code, error_code(got)) == (409, "version_conflict")
    shown = _shown(owner, state)
    assert (shown["revision"], shown["tagSha"]) == (state["revision"], SHA)
    assert shown["publishRequest"] is not None


@pytest.mark.parametrize("gone", [False, True], ids=["package", "package gone"])
@pytest.mark.parametrize("real_door", [{"lifecycle_decider": "plugin"}], ids=[""], indirect=True)
def test_a_whole_release_where_the_package_decides(real_door, monkeypatch, gone) -> None:  # type: ignore[no-untyped-def]
    """CL-862: the package judges the request and the publication. When it is gone after the request, the release that was asked for is still published, and
    only new work waits, for whoever may ask for it."""
    owner, o, _ = half_door(real_door, "owner")
    lead = real_door.key(PROJECT_LEAD, "lead")
    chl = real_door.app.state.chl
    answers = watch_answers(chl, "releases", monkeypatch)
    asked = _draft(real_door, owner, o, 0, request=True, notes=True)
    if gone:
        draft = _draft(real_door, owner, o, 1, notes=True)
        package_gone(chl, "releases", monkeypatch)
    published = lead.post(
        f"{RELEASES}/{asked['id']}/publish", json={"revision": asked["revision"]}, headers=o
    )
    assert _json(published, 200)["release"]["state"] == "published"
    assert [refusal for _, refusal in answers] == [None] * (1 if gone else 2)
    if not gone:
        return
    ask, force = ROUTES["publish-request"].send, ROUTES["publish"].send
    body = {"tickets": [{"id": "tk_000000000000", "version": 1}], "version": "2.0.0"}
    new = lambda slug: owner.post(f"{PROJECTS}/{slug}/releases", json=body, headers=o)
    for refused, status, code in (
        (ask(lead, o, draft), 403, "forbidden"),
        (ask(owner, o, draft), 503, "unavailable"),
        (force(owner, o, draft), 503, "unavailable"),
        (new("nothing-here"), 404, "not_found"),
        (new(asked["slug"]), 503, "unavailable"),
    ):
        assert (refused.status_code, error_code(refused)) == (status, code), refused.text[:200]
    shown = _shown(owner, draft)
    assert (shown["state"], shown["publishRequest"]) == ("draft", None)


# -- the guards show they bite ---------------------------------------------------------------------------------------------------------------------------------


def test_the_failing_fakes_bite() -> None:
    """Each outside function of `NEVER_CALLED` fails the test when it is called, and is recorded (the fixture asserts the record empty at the end)."""
    import pkgutil

    for name in NEVER_CALLED:
        with pytest.raises(AssertionError, match="outside work"):
            pkgutil.resolve_name(name)()
    assert CALLS == list(NEVER_CALLED)
    assert deploy_head.github_head is not None and http.client.HTTPConnection.connect is not None
    CALLS.clear()
