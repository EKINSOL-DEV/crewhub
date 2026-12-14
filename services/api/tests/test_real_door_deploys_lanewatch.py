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

import lane_sweep
import pytest

from crewhub_loops.contracts.deploys import FORCE_PHRASE
from crewhub_loops.contracts.lanes import LaneObservations, ObservedLane, ObservedSession
from crewhub_loops.domain import deploys, lanes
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


def _pressed(door, owner, o, i):  # type: ignore[no-untyped-def]
    """One deploy REQUESTED by the owner's press, on a project of its own (one open deploy per project): the deploy feature on, a release repo, an In progress
    ticket marked ready, then the press. The commit read goes through the documented seam and returns a fixed sha."""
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
        json={"projectRevision": revision, "repoId": repo.json()["repo"]["id"]},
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
    door.services["deploy_head"] = lambda owner_, name, branch: (
        SHA
    )  # the seam `deploy_head` documents for a test
    pressed = owner.post(f"/api/projects/{slug}/deploys", headers=o)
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


def test_the_failing_fakes_bite(real_door) -> None:  # type: ignore[no-untyped-def]
    """Each outside function of `NEVER_CALLED` fails the test when it is called (and is recorded, which the fixture asserts empty at the end)."""
    from crewhub_loops.domain import deploy_head

    with pytest.raises(AssertionError, match="outside work"):
        deploy_head.github_head(None, None)  # type: ignore[arg-type]
    assert CALLS == ["crewhub_loops.domain.deploy_head.github_head"]
    CALLS.clear()
