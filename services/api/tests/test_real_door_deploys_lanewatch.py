"""CL-610.9 (deploys and lane watch): the 8 WRITE routes of `/api/deploys/{ident}/*` and `/api/lane-watch/*` that no test sent through the real door, with
`real_door` (nothing overridden) and `door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes or domain functions
(no SQL row), how it is called, who it is open to, the real code of each class it refuses and what a success is; `door_checks.check_route` reads it in the
halves `keys`, `refused`, `owner`, `member` and `another admin`: no credential is 401; every class the route is not open to is 403 with its real code; every
class it IS open to gets the route's own success, each on a state of its own.

Who each is open to (docs/route-access.txt AND the domain behind each guard):
- `POST /deploys/{id}/cancel` and `/force-release`: the OWNER only. The guard is `require_human` (any person), and the DOMAIN narrows it: a member and another
  admin get 403 `owner_only`; every agent is `forbidden` at the guard. A force release also needs the typed sentence and an operator silent past its lease.
- `POST /deploys/{id}/claim` and `/report`: an OPERATOR AGENT (`require_deploy_operator`: the operator flag, never a person, not even the owner): the agent
  `oper` made by the product, and the seeded `loop-lead`, which the install flags `operator`. Only the claimer reports on a claimed deploy.
- `POST /lane-watch/ack`, `/prompted`, `/quiet`: a human ADMIN (the owner, another admin), the lane's own LEAD (an agent named `<stem>-lead` in the lane's
  session, `progress.worker_leads`) or the COORDINATOR (the agent flagged `is_coordinator`, never by name). A member and every other agent are `forbidden`.
- `PUT /lane-watch/observations`: the lane-watch PROBE only (`require_agent_role("probe")` and the domain's name check: the agent named `lane-watch`); another
  probe (the team probe, an ordinary probe, the builder) is `forbidden`. One batch per second per key.

NOTHING RUNS A DEPLOY, DOCKER, SYSTEMCTL, GIT OR HERDR. A deploy is only a row an operator agent would act on; these routes move that row and nothing else. State is
made by the product: a project with the deploy feature on, a release repo, an In progress ticket marked ready and the owner's press (`POST /projects/{slug}/deploys`,
whose one outside read, the branch's commit, goes through the documented seam `state.services["deploy_head"]` and returns a fixed sha). A silent operator is made
by moving the deploys' clock 30 minutes on. Lane observations are built with the CONTRACT MODEL (`LaneObservations`) and sent as its JSON, as the host does, and
`test_the_payload_the_host_builds_is_the_one_the_route_takes` builds a batch with the host's OWN code (`clients/lane_sweep.py`) and shows the contract takes it.
`NEVER_CALLED` replaces every outside function these routes can reach with a fake that FAILS the test (named in the PR body, with where it was found); the shared
door guard's process fakes (`_door_guard`) and the live-path guard apply by themselves. No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import json
from datetime import timedelta

import httpx
import lane_sweep
import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.deploys import FORCE_PHRASE
from crewhub_loops.contracts.lanes import LaneObservations, ObservedLane, ObservedSession
from crewhub_loops.domain import deploy_head, deploys, lanes
from crewhub_loops.domain.deploy_head import Head
from crewhub_loops.timeutil import to_iso, utcnow
from door_checks import (
    EXTRA_KEYS,
    PROJECT_LEAD,
    Route,
    check_route,
    denied,
    door_cases,
    error_code,
    half_door,
)
from lifecycle_world import package_gone, watch_answers
from owner_id import OWNER_ID

HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
OWNER_ONLY = {
    "member": "owner_only",
    "another admin": "owner_only",
}  # the guard is `require_human`; the domain narrows it
DEPLOYS = "/api/deploys"
WATCH = "/api/lane-watch"
JSON = {"content-type": "application/json"}
SHA = "a" * 40
PROJECT_SLUG = "crewhub-loops"
# Worker lanes share the stem of the lead observed in the same session.
WORKER = PROJECT_LEAD.removesuffix("-lead") + "-door"
SKEW = timedelta(minutes=30)  # past the operator's 15-minute lease

# Every outside function these routes (and the state they need) can reach, replaced by a fake that FAILS the test when it is called. Found by reading the source:
NEVER_CALLED = (
    "crewhub_loops.domain.deploy_head.github_head",  # the ONE outside read of a deploy, the branch's commit on GitHub (`domain/deploy_head.py`); `resolver` builds it when no seam is set
    "socket.socket.connect",  # every outgoing connection: GitHub, a machine, docker's socket
    "socket.socket.connect_ex",
    "socket.create_connection",
)
GITHUB_HEAD = deploy_head.github_head  # the real one, held before the fixture replaces it
CALLS: list[str] = []
CLOCK = {
    "skew": timedelta(0)
}  # the deploys' clock: a state may move it on (a silent operator); the fixture puts it back


@pytest.fixture(autouse=True)
def _module_state(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Per test: the failing fakes, the deploys' clock (a skew a state may set), a fresh lane-watch pace (one batch per second per key, kept in a module global,
    CL-631), and the deploy-head seam taken away again."""
    CALLS.clear()

    def refuse(name: str):  # type: ignore[no-untyped-def]
        def fake(*args, **kwargs):  # type: ignore[no-untyped-def]
            CALLS.append(name)
            raise AssertionError(f"{name} was called: a deploy route reached outside work")

        return fake

    for name in NEVER_CALLED:
        monkeypatch.setattr(name, refuse(name))
    CLOCK["skew"] = timedelta(0)
    monkeypatch.setattr(deploys, "now_iso", lambda: to_iso(utcnow() + CLOCK["skew"]))
    monkeypatch.setattr(lanes, "_last_put", {})
    yield
    CLOCK["skew"] = timedelta(0)
    if "real_door" in request.fixturenames:
        request.getfixturevalue("real_door").services.pop("deploy_head", None)
    assert not CALLS, CALLS


def _ready(door, owner, o, i):  # type: ignore[no-untyped-def]
    """A project of its own that can be deployed: the deploy feature on, a release repo, an In progress ticket marked ready. The commit read goes through the
    documented seam and returns a fixed sha. Returns the slug, what the owner sees (the body of a press) and the repo."""
    slug = f"dep{i}"
    made = owner.post(
        "/api/projects",
        json={
            "slug": slug,
            "key": f"DX{chr(65 + i)}",
            "name": f"Deploy {i}",
            "leadId": PROJECT_LEAD,
        },
        headers=o,
    )
    assert made.status_code == 201, (made.status_code, made.text[:200])
    on = owner.put(
        f"/api/projects/{slug}/features",
        json={"key": "deploy", "value": True, "revision": 0},
        headers=o,
    )  # a fresh project: revision 0
    assert on.status_code == 200, (on.status_code, on.text[:200])
    repo = owner.post(
        f"/api/projects/{slug}/repos",
        json={"owner": "acme", "name": f"app{i}", "defaultBranch": "main"},
        headers=o,
    )
    assert repo.status_code == 201, (repo.status_code, repo.text[:200])
    revision = owner.get(f"/api/projects/{slug}").json()["project"]["revision"]
    target = owner.put(
        f"/api/projects/{slug}/release-target",
        json={
            "projectRevision": revision,
            "repoId": repo.json()["repo"]["id"],
            "seen": {"repo": f"acme/app{i}", "branch": "main"},
        },
        headers=o,
    )
    assert target.status_code == 200, (target.status_code, target.text[:200])
    ticket = owner.post(
        "/api/tickets", json={"project": slug, "title": "Ship it", "kind": "task"}, headers=o
    ).json()["ticket"]
    moved = owner.post(
        f"/api/tickets/{ticket['key']}/move",
        json={"version": ticket["version"], "status": "in_progress", "afterId": None},
        headers=o,
    )
    assert moved.status_code == 200, (moved.status_code, moved.text[:200])
    ready = owner.post(
        f"/api/tickets/{ticket['key']}/ready-for-deploy",
        json={"version": moved.json()["ticket"]["version"], "ready": True},
        headers=o,
    )
    assert ready.status_code == 200, (ready.status_code, ready.text[:200])
    door.services["deploy_head"] = lambda owner_, name, branch: Head(
        SHA, "Ship it"
    )  # the seam `deploy_head` documents for a test
    seen = {"repo": f"acme/app{i}", "branch": "main", "sha": SHA, "tickets": [ticket["id"]]}
    return slug, seen, repo.json()["repo"]


def _pressed(door, owner, o, i):  # type: ignore[no-untyped-def]
    """One deploy REQUESTED by the owner's press, on a project of its own (one open deploy per project)."""
    slug, seen, _ = _ready(door, owner, o, i)
    pressed = owner.post(f"/api/projects/{slug}/deploys", json=seen, headers=o)
    assert pressed.status_code == 201, (pressed.status_code, pressed.text[:200])
    deploy = pressed.json()["deploy"]
    return {"id": deploy["id"], "revision": deploy["revision"]}


def _requested(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [_pressed(door, owner, o, i) for i in range(n)]


def _running(door, owner, o, n, claimers=None):  # type: ignore[no-untyped-def]
    """n deploys that an operator CLAIMED through the product's own route; each claimed by the operator `claimers` names (default: `oper` for the first, then
    `oper` and the seeded `loop-lead`, the order of the table's extra keys)."""
    oper = EXTRA_KEYS["operator key"](
        door, owner, o
    )  # an agent made an operator by the product's routes
    clients = {"oper": oper, PROJECT_LEAD: door.key(PROJECT_LEAD, "lead")}
    states = []
    for i, who in enumerate(claimers or (["oper", "oper", PROJECT_LEAD] + ["oper"] * n)[:n]):
        state = _pressed(door, owner, o, i)
        got = clients[who].post(
            f"{DEPLOYS}/{state['id']}/claim", json={"revision": state["revision"]}, headers=o
        )
        assert got.status_code == 200, (got.status_code, got.text[:200])
        states.append({"id": state["id"], "revision": got.json()["deploy"]["revision"]})
    return states


def _silent(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n running deploys whose operator has been silent past its lease: the deploys' clock is moved 30 minutes on once they are claimed."""
    states = _running(door, owner, o, n)
    CLOCK["skew"] = SKEW
    return states


def _deploy(owner, s) -> dict[str, object]:  # type: ignore[no-untyped-def]
    return dict(owner.get(f"{DEPLOYS}/{s['id']}").json()["deploy"])


def _observed(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n worker lanes, ONE PER STATE (each succeeding caller marks a lane of its own), observed through the domain's own `lanes.ingest` with a batch built by the
    CONTRACT MODEL: the lead's own lane and the n workers of it in the lead's herdr session (a worker's lead is the agent `<stem>-lead` of the same session)."""
    door.key("lane-watch", "probe")  # the agent that reports (the host label binds to it)
    workers = [f"{WORKER}{i}" for i in range(n)]
    batch = _batch(door, seq=1, workers=workers)
    lanes.ingest(door.db, door.app.state.chl.bus, "lane-watch", batch, owner_user_id=OWNER_ID)
    return [{"lane": name} for name in workers]


def _batch(door, seq: int, workers=(f"{WORKER}0",)) -> LaneObservations:  # type: ignore[no-untyped-def]
    session = str(
        door.db.query_one(
            "SELECT herdr_session FROM agents WHERE principal_id = ?", (PROJECT_LEAD,)
        )["herdr_session"]
    )
    now = to_iso(utcnow())
    names = [PROJECT_LEAD, *workers]
    return LaneObservations(
        host="door-host",
        sweep_at=now,
        sweep_ms=5,  # type: ignore[arg-type]
        sessions=[ObservedSession(session=session, ok=True, lanes=len(names))],
        lanes=[
            ObservedLane(
                session=session,
                name=name,
                pane=f"w1:p{i}",
                status="idle",
                seq=seq,
                observed_at=now,  # type: ignore[arg-type]
            )
            for i, name in enumerate(names)
        ],
    )


def _observations(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n bodies for the PUT: batches built with the contract model, sent as its JSON (camelCase aliases, only what was set)."""
    return [
        {"raw": _batch(door, seq=i + 1).model_dump_json(by_alias=True, exclude_unset=True)}
        for i in range(n)
    ]


def _route(make, send, open_to=(), **more) -> Route:  # type: ignore[no-untyped-def]
    return Route(make, send, open_to=open_to, **more)


MARK_EXTRA = {
    "ack": {},
    "prompted": {},
    "quiet": {"minutes": 5},
}  # the lane marks: the body is the lane of the state and what the mark adds
MARK_ROUTES = MARK_EXTRA

ROUTES: dict[str, Route] = {
    "deploy-cancel": _route(
        _requested,
        lambda c, o, s: c.post(
            f"{DEPLOYS}/{s['id']}/cancel", json={"revision": s["revision"]}, headers=o
        ),
        codes=OWNER_ONLY,
        after=lambda owner, s: _deploy(owner, s)["state"] == "cancelled",
    ),
    "deploy-force-release": _route(
        _silent,
        lambda c, o, s: c.post(
            f"{DEPLOYS}/{s['id']}/force-release",
            json={"revision": s["revision"], "confirm": FORCE_PHRASE},
            headers=o,
        ),
        codes=OWNER_ONLY,
        after=lambda owner, s: _deploy(owner, s)["outcome"] == "released",
    ),
    "deploy-claim": _route(
        _requested,
        lambda c, o, s: c.post(
            f"{DEPLOYS}/{s['id']}/claim", json={"revision": s["revision"]}, headers=o
        ),
        extra_keys=(
            "operator key",
        ),  # the seeded operator `loop-lead` claims in `test_the_seeded_lead_reports_on_what_it_claimed` (three deploys in one case cost over 50 ms)
        people_succeed=False,
        after=lambda owner, s: _deploy(owner, s)["state"] == "running",
    ),
    "deploy-report": _route(
        _running,
        lambda c, o, s: c.post(
            f"{DEPLOYS}/{s['id']}/report",
            json={"revision": s["revision"], "state": "running", "report": "gate passed"},
            headers=o,
        ),
        extra_keys=(
            "deploy operator key",
        ),  # the seeded operator `loop-lead` reports in `test_the_seeded_lead_reports_on_what_it_claimed` (a case of its own: three deploys in one case cost over 50 ms)
        people_succeed=False,
        after=lambda owner, s: _deploy(owner, s)["state"] == "running",
    ),
    **{
        f"lane-{act}": _route(
            _observed,
            lambda c, o, s, act=act: c.post(
                f"{WATCH}/{act}", json={"name": s["lane"], **MARK_EXTRA[act]}, headers=o
            ),
            open_to=HUMAN_ADMINS,
            extra_keys=("project lead key", "coordinator key"),
        )
        for act in MARK_ROUTES
    },
    "lane-observations": _route(
        _observations,
        lambda c, o, s: c.put(f"{WATCH}/observations", content=s["raw"], headers={**o, **JSON}),
        extra_keys=("lane-watch key",),
        people_succeed=False,
        check=lambda response: response.json()["accepted"] == 2,
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_deploy_or_lane_watch_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


# The agents each route does NOT admit, each `forbidden` (403): the crewhub lead's ordinary key and a project-admin agent never; an operator or the project's lead
# where the route names someone else (the owner's two deploy routes, the lane marks, the probe's batch). Who a route DOES admit is in the table's extra keys.
REFUSED_AGENTS = {
    "deploy-cancel": ("crewhub lead key", "project admin key", "operator key", "project lead key"),
    "deploy-force-release": (
        "crewhub lead key",
        "project admin key",
        "operator key",
        "project lead key",
    ),
    "deploy-claim": ("crewhub lead key", "project admin key"),
    "deploy-report": ("crewhub lead key", "project admin key"),
    **{
        f"lane-{act}": ("crewhub lead key", "project admin key", "operator key")
        for act in MARK_ROUTES
    },
    "lane-observations": (
        "crewhub lead key",
        "project admin key",
        "operator key",
        "project lead key",
    ),
}


AGENT_CASES = [(name, who) for name, kinds in REFUSED_AGENTS.items() for who in kinds]


@pytest.mark.parametrize(("name", "who"), AGENT_CASES, ids=[f"{n}-{w}" for n, w in AGENT_CASES])
def test_an_agent_the_route_does_not_admit_is_refused(real_door, name, who) -> None:  # type: ignore[no-untyped-def]
    """One agent, one route, `forbidden` (403); each case on a state of its own (making an identity is most of a case's cost)."""
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    [state] = route.make(
        real_door, owner, origin, 1
    )  # first: a state may already have made the operator `oper`
    kind = (
        "deploy operator key" if name == "deploy-force-release" and who == "operator key" else who
    )
    client = EXTRA_KEYS[kind](real_door, owner, origin)
    denied(lambda c: route.send(c, origin, state), {who: client}, 403, "forbidden", "forbidden")


def test_the_seeded_lead_reports_on_what_it_claimed(real_door) -> None:  # type: ignore[no-untyped-def]
    """The seeded `loop-lead` carries the operator flag: it CLAIMS a deploy through the route (in `_running`) and then reports on it (only the claimer reports)."""
    owner, origin, _ = half_door(real_door, "owner")
    [state] = _running(real_door, owner, origin, 1, claimers=[PROJECT_LEAD])
    got = ROUTES["deploy-report"].send(real_door.key(PROJECT_LEAD, "lead"), origin, state)
    assert got.status_code == 200, (got.status_code, got.text[:120])
    assert _deploy(owner, state)["state"] == "running"


def test_an_operator_that_did_not_claim_a_deploy_is_refused_a_report(real_door) -> None:  # type: ignore[no-untyped-def]
    """Only the claimer reports: the deploy `oper` claimed is reported on by the seeded operator `loop-lead` (an operator, so past the door) and the DOMAIN says 409
    `not_claimer`, with the deploy's CURRENT revision in the request (so it is not a stale-revision refusal) and nothing changed."""
    owner, origin, _ = half_door(real_door, "owner")
    [state] = _running(real_door, owner, origin, 1, claimers=["oper"])
    got = ROUTES["deploy-report"].send(real_door.key(PROJECT_LEAD, "lead"), origin, state)
    assert (got.status_code, error_code(got)) == (409, "not_claimer")
    assert (
        _deploy(owner, state)["revision"] == state["revision"]
    )  # the revision it sent is still the current one: nothing moved


def test_the_payload_the_host_builds_is_the_one_the_route_takes(real_door) -> None:  # type: ignore[no-untyped-def]
    """The HOST's own code (`clients/lane_sweep.py`: `Obs` and `Batch.body`, what the lane-watch watcher sends) builds a batch; the contract model takes it as it
    is (`LaneObservations.model_validate`, no hand-made key) and the route answers 200 to the lane-watch key with the lanes accepted."""
    owner, origin, _ = half_door(real_door, "owner")
    session = str(
        real_door.db.query_one(
            "SELECT herdr_session FROM agents WHERE principal_id = ?", (PROJECT_LEAD,)
        )["herdr_session"]
    )
    when = utcnow().timestamp()
    seen = lane_sweep.iso(when)
    obs = tuple(
        lane_sweep.Obs(
            session=session,
            name=name,
            pane=pane,
            agent_session="",
            status="idle",
            seq=1,
            seq_gap=0,
            context="",
            signal_read=False,
        )
        for name, pane in ((PROJECT_LEAD, "w1:p1"), (f"{WORKER}0", "w1:p9"))
    )
    batch = lane_sweep.Batch(
        observed_at=seen,
        observations=obs,
        coverage=((session, True, None, 2),),
        full=False,
        skipped_reads=0,
        invalid=0,
    )
    body = batch.body("door-host", 5, None, 0, False)
    assert (
        LaneObservations.model_validate(body).host == "door-host"
    )  # the contract takes the host's body as it is
    got = EXTRA_KEYS["lane-watch key"](real_door, owner, origin).put(
        f"{WATCH}/observations", content=json.dumps(body), headers={**origin, **JSON}
    )
    assert got.status_code == 200, (got.status_code, got.text[:200])
    assert got.json()["accepted"] == 2


# -- CL-947: the owner sees the commit, and exactly that one goes live --------------------------------------------------------------------------------------------


def _refused(owner, o, slug, body) -> str:  # type: ignore[no-untyped-def]
    got = owner.post(f"/api/projects/{slug}/deploys", json=body, headers=o)
    assert got.status_code == 409, (got.status_code, got.text[:200])
    assert owner.get(f"{DEPLOYS}?project={slug}").json()["deploys"] == []  # nothing recorded
    return str(error_code(got))


def test_a_press_takes_the_commit_that_was_shown_or_nothing(real_door) -> None:  # type: ignore[no-untyped-def]
    """The branch moves while the window is open: refused, nothing recorded, and the window can read the new commit; a press on that one takes it."""
    owner, origin, _ = half_door(real_door, "owner")
    slug, seen, _ = _ready(real_door, owner, origin, 0)
    real_door.services["deploy_head"] = lambda *_: Head("b" * 40, "Another change", None)
    assert _refused(owner, origin, slug, seen) == "head_moved"
    shown = owner.get(f"/api/projects/{slug}/deploys/next").json()
    assert (shown["repo"], shown["branch"]) == (seen["repo"], "main")
    assert shown["commit"] == {"sha": "b" * 40, "title": "Another change", "committedAt": None}
    got = owner.post(
        f"/api/projects/{slug}/deploys",
        json={**seen, "sha": shown["commit"]["sha"]},
        headers=origin,
    )
    assert (got.status_code, got.json()["deploy"]["sha"]) == (201, "b" * 40)


def test_a_press_that_saw_another_branch_or_nothing_is_refused(real_door) -> None:  # type: ignore[no-untyped-def]
    """The same commit on another branch is another target; a page from before the update sends no body and is told to reload."""
    owner, origin, _ = half_door(real_door, "owner")
    slug, seen, _ = _ready(real_door, owner, origin, 0)
    assert _refused(owner, origin, slug, {**seen, "branch": "release"}) == "target_changed"
    assert _refused(owner, origin, slug, {**seen, "repo": "acme/other"}) == "target_changed"
    assert _refused(owner, origin, slug, {}) == "page_outdated"
    assert _refused(owner, origin, slug, {**seen, "tickets": None}) == "page_outdated"


def test_a_branch_that_changes_while_its_commit_is_read_is_not_put_live(real_door) -> None:  # type: ignore[no-untyped-def]
    """The commit that was read is the old branch's: nothing is recorded, also when that commit is the one that was shown."""
    owner, origin, _ = half_door(real_door, "owner")
    slug, seen, repo = _ready(real_door, owner, origin, 0)

    def read(*_: str) -> Head:
        with real_door.db.write() as conn:
            conn.execute(
                "UPDATE project_repos SET default_branch = 'release' WHERE id = ?", (repo["id"],)
            )
        return Head(SHA, "x", None)

    real_door.services["deploy_head"] = read
    assert _refused(owner, origin, slug, seen) == "target_changed"


def test_the_settings_choose_the_branch_that_was_shown_or_nothing(real_door) -> None:  # type: ignore[no-untyped-def]
    """The branch of the other repository changes while the page is open: choosing it is refused, and the list shows the new one. A page that says nothing must reload."""
    owner, o, _ = half_door(real_door, "owner")
    slug, _, _ = _ready(real_door, owner, o, 0)
    base = f"/api/projects/{slug}"
    made = owner.post(f"{base}/repos", json={"owner": "acme", "name": "two"}, headers=o)
    two = made.json()["repo"]
    shown = {"repo": two["fullName"], "branch": two["defaultBranch"]}
    row = f"{base}/repos/{two['id']}"

    def choose(**more):  # type: ignore[no-untyped-def]
        revision = owner.get(base).json()["project"]["revision"]
        ask = {"projectRevision": revision, "repoId": two["id"], **more}
        return owner.put(f"{base}/release-target", json=ask, headers=o)

    def branch(revision, **more):  # type: ignore[no-untyped-def]
        ask = {"revision": revision, "defaultBranch": "dev", **more}
        return owner.patch(row, json=ask, headers=o)

    assert error_code(branch(1)) == error_code(choose()) == "page_outdated"
    assert branch(1, seen=shown).status_code == 200
    assert error_code(choose(seen=shown)) == "target_changed"
    assert error_code(branch(2, seen=shown)) == "target_changed"
    now = {r["id"]: r for r in owner.get(f"{base}/repos").json()["repos"]}[two["id"]]
    assert (now["defaultBranch"], now["isReleaseTarget"]) == ("dev", False)  # nothing was done
    assert choose(seen={**shown, "branch": "dev"}).status_code == 200


def test_a_press_takes_the_tickets_that_were_shown_or_nothing(real_door) -> None:  # type: ignore[no-untyped-def]
    """A ticket becomes ready, or stops being ready, while the window is open: refused, nothing recorded, and the window can read the new list."""
    owner, origin, _ = half_door(real_door, "owner")
    slug, seen, _ = _ready(real_door, owner, origin, 0)
    late = {"project": slug, "title": "Late", "kind": "task", "status": "in_progress"}
    ticket = owner.post("/api/tickets", json=late, headers=origin).json()["ticket"]
    mark = f"/api/tickets/{ticket['key']}/ready-for-deploy"
    body = {"version": ticket["version"], "ready": True}
    marked = owner.post(mark, json=body, headers=origin)
    assert marked.status_code == 200, marked.text[:200]
    assert _refused(owner, origin, slug, seen) == "tickets_changed"  # one was added
    shown = owner.get(f"/api/projects/{slug}/deploys/next").json()["tickets"]
    assert sorted(t["title"] for t in shown) == ["Late", "Ship it"]
    both = {**seen, "tickets": [t["ticketId"] for t in shown]}
    body = {"version": marked.json()["ticket"]["version"], "ready": False}
    assert owner.post(mark, json=body, headers=origin).status_code == 200
    assert _refused(owner, origin, slug, both) == "tickets_changed"  # one left
    got = owner.post(f"/api/projects/{slug}/deploys", json=seen, headers=origin)
    assert got.status_code == 201, got.text[:200]
    assert [t["title"] for t in got.json()["deploy"]["tickets"]] == ["Ship it"]


def test_no_answer_from_github_shows_the_branch_without_a_commit(real_door) -> None:  # type: ignore[no-untyped-def]
    owner, origin, _ = half_door(real_door, "owner")
    slug, seen, _ = _ready(real_door, owner, origin, 0)

    def silent(*_: str) -> Head:
        raise ApiError("sha_unavailable", "no answer", status=503)

    real_door.services["deploy_head"] = silent
    shown = owner.get(f"/api/projects/{slug}/deploys/next").json()
    assert (shown["repo"], shown["branch"], shown["commit"]) == ("acme/app0", "main", None)
    got = owner.post(f"/api/projects/{slug}/deploys", json=seen, headers=origin)
    assert (got.status_code, error_code(got)) == (503, "sha_unavailable")


def test_the_owner_sees_what_changed_since_the_last_deploy(real_door) -> None:  # type: ignore[no-untyped-def]
    """The branch changed after the last deploy, and its newest commit was made before the one that is live: from what to what, by whom, when, and that it is older."""
    owner, origin, _ = half_door(real_door, "owner")
    slug, seen, repo = _ready(real_door, owner, origin, 0)
    url = f"/api/projects/{slug}/deploys/next"
    first = owner.get(url).json()
    assert (first["first"], first["change"], first["age"]) == (True, None, None)
    last = {"repo": seen["repo"], "branch": "main", "sha": SHA}
    with (
        real_door.db.write() as conn
    ):  # a finished deploy: its own road is in the table above, and is too slow for one more case
        conn.execute(
            "INSERT INTO deploys (id, project_id, state, repo, branch, sha, requested_by, requested_at, finished_at, outcome)"
            " SELECT 'dep_last', id, 'done', :repo, :branch, :sha, :owner, :at, :at, 'check_ok' FROM projects WHERE slug = :slug",
            {**last, "owner": OWNER_ID, "at": to_iso(utcnow()), "slug": slug},
        )
    same = owner.get(url).json()
    assert (same["first"], same["change"], same["age"]) == (False, None, "same")
    body = {
        "revision": repo["revision"] + 1,
        "defaultBranch": "release",
        "seen": {"repo": seen["repo"], "branch": "main"},
    }  # +1: it became the target
    changed = owner.patch(f"/api/projects/{slug}/repos/{repo['id']}", json=body, headers=origin)
    assert changed.status_code == 200, changed.text[:200]
    days = {SHA: "2026-12-21T13:05:00Z", "release": "2026-12-20T13:05:00Z"}
    real_door.services["deploy_head"] = lambda _o, _n, ref: Head(
        SHA if ref == SHA else "b" * 40, "x", days[ref]
    )
    now = owner.get(url).json()
    assert (now["branch"], now["age"], now["change"]["fromBranch"]) == ("release", "older", "main")
    [step] = now["change"]["steps"]
    assert (step["kind"], step["before"], step["after"]) == ("branch", "main", "release")
    assert (step["by"]["id"], step["onBehalfOf"]) == (OWNER_ID, None) and step["at"]


def test_only_the_owner_reads_what_would_go_live(real_door) -> None:  # type: ignore[no-untyped-def]
    _, _, member = half_door(real_door, "member")
    url = f"/api/projects/{PROJECT_SLUG}/deploys/next"
    denied(lambda c: c.get(url), {"member": member}, 403, "owner_only")
    lead = real_door.key(PROJECT_LEAD, "lead")
    denied(lambda c: c.get(url), {"project lead key": lead}, 403, "forbidden")


@pytest.mark.parametrize("gone", [False, True], ids=["package", "package gone"])
@pytest.mark.parametrize("real_door", [{"lifecycle_decider": "plugin"}], ids=[""], indirect=True)
def test_a_whole_deploy_where_the_package_decides(real_door, monkeypatch, gone) -> None:  # type: ignore[no-untyped-def]
    """CL-862: the package judges the claim and the reports. When it is gone after the press, the deploy that was asked for still runs to its end, and only
    a new one waits, for whoever may ask for it."""
    owner, o, member = half_door(real_door, "member")
    lead = real_door.key(PROJECT_LEAD, "lead")
    chl = real_door.app.state.chl
    answers = watch_answers(chl, "deploy", monkeypatch)
    slug, seen, _ = _ready(real_door, owner, o, 0)
    press = lambda who: who.post(f"/api/projects/{slug}/deploys", json=seen, headers=o)
    deploy = press(owner).json()["deploy"]
    if gone:
        package_gone(chl, "deploy", monkeypatch)
    end = ("failed", "check_red") if gone else ("done", "check_ok")
    for what, body in (
        ("claim", {}),
        ("report", {"state": "running", "report": "gate passed"}),
        ("report", {"state": end[0], "outcome": end[1], "deployedSha": None if gone else SHA}),
    ):
        got = lead.post(
            f"{DEPLOYS}/{deploy['id']}/{what}", json={"revision": deploy["revision"], **body}
        )
        assert got.status_code == 200, (what, got.status_code, got.text[:200])
        deploy = got.json()["deploy"]
    shown = _deploy(owner, deploy)
    assert (shown["state"], shown["outcome"]) == end
    assert [refusal for _, refusal in answers] == [None] * (0 if gone else 3)
    if gone:
        denied(press, {"member": member}, 403, "owner_only")
        denied(press, {"owner": owner}, 503, "unavailable")


def _github(status: int, body: object, asked: list[httpx.Request]) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(status, json=body)

    return httpx.MockTransport(answer)


def test_the_commit_of_a_branch_is_one_plain_line(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """The title is text from outside: the first line only, no control or direction characters, cut off. Anything that is not one commit is no commit."""
    message = "Fix\tthe \u202ebug\x1b[0m " + "x" * 200 + "\n\nbody"
    commit = {"message": message, "committer": {"date": "2026-12-21T13:05:00Z"}}
    asked: list[httpx.Request] = []
    read = GITHUB_HEAD(tmp_path, _github(200, [{"sha": SHA, "commit": commit}], asked))
    head = read("acme", "app", "feat/a&b")
    assert (head.sha, head.committed_at) == (SHA, "2026-12-21T13:05:00Z")
    assert head.title.startswith("Fix the bug[0m xxx") and len(head.title) == 120
    assert asked[0].url.path == "/repos/acme/app/commits"
    assert dict(asked[0].url.params) == {"sha": "feat/a&b", "per_page": "1"}
    for status, body in ((404, {}), (200, []), (200, [{"sha": "main", "commit": commit}])):
        with pytest.raises(ApiError, match="could not read"):
            GITHUB_HEAD(tmp_path, _github(status, body, asked))("acme", "app", "main")


def test_the_failing_fakes_bite(real_door) -> None:  # type: ignore[no-untyped-def]
    """Each outside function of `NEVER_CALLED` fails the test when it is called (and is recorded, which the fixture asserts empty at the end)."""
    from crewhub_loops.domain import deploy_head

    with pytest.raises(AssertionError, match="outside work"):
        deploy_head.github_head(None, None)  # type: ignore[arg-type]
    assert CALLS == ["crewhub_loops.domain.deploy_head.github_head"]
    CALLS.clear()
