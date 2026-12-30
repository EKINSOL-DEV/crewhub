"""CL-610.9 (projects, part D2): the 9 scheduled-task WRITE routes that no test sent through the real door, with `real_door` (nothing overridden) and
`door_checks`. One table (`ROUTES`) says, per route, how its state is made by the PRODUCT's own routes or domain functions (no SQL row), how it is
called, who it is open to, the real code and status of each class it refuses and what a success is; `door_checks.check_route` reads it in the halves
`keys`, `refused`, `owner`, `member` and `another admin`.

Who each is open to (docs/route-access.txt, the router and the domain behind each guard):
- create, change, delete a task, open or decline a proposal, switch the project's scheduled tasks on or off: a human ADMIN (the owner or another admin),
  `require_admin` in the route AND `_require_admin` in the domain. An admin-scope key never reaches the router (`refuse_admin_key`: `forbidden`); every
  other agent is `forbidden` too.
- propose a task (`POST .../proposals`): a LEAD AGENT of THIS project with its own key (the named lead, or an enabled internal lead that is a member of the
  project: `_may_propose`); a person is refused, the owner too; the crewhub lead's ordinary key, an operator and a project-admin agent are `forbidden`.
- start and finish a run (`POST /api/scheduled-runs/{id}/start|finish`): the agent the run was delivered to, with its own key (`require_agent` +
  `_own_run`); for a builder run the shared builder key with the lane's label; any other principal that is an agent is told the run does not exist (404
  `not_found`); a person is `forbidden`.

State is made by the product: a task by `POST .../scheduled-tasks`, the project's switch by its `PUT`, a proposal by the lead's `POST`, and a RUN by the
sweep's own domain function `scheduled_tasks.tick` (the clock moved 7 hours on: it writes the slot, its event and its delivery, and runs nothing), then the
postman's own domain steps for that delivery (`deliveries.claim`, `forwarded`: rows only), then the agent's `start` route for a running run.
NOTHING starts an agent, herdr, a timer or a process, and a guard proves it: the shared door guard (`_door_guard` in conftest.py, tests/nothing_starts.py)
fails any test of this module that calls a process starter, and any that leaves a thread, a task or a queued job behind.

A BUILDER run (a run for a worker lane) is made the same way: the shared builder agent made a member of the project by the product's route, one lane observed
in the lead's herdr session by the domain's own `lanes.ingest` with a made-up batch (rows, no host), a `builder:<lane>` task by route, its run by `tick`. It is
started and finished with the shared builder key and the `Crewhub-Builder` header naming the lane; with the header missing, or naming another lane, the run
does not exist for it (404 `not_found`, `_own_run`).

No secret is in an asserted expression."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import threading
from datetime import timedelta

import pytest

from crewhub_loops.auth.builder import LABEL_HEADER
from crewhub_loops.contracts.lanes import LaneObservations, ObservedLane, ObservedSession
from crewhub_loops.domain import deliveries, lanes, scheduled_tasks
from crewhub_loops.timeutil import to_iso, utcnow
from door_checks import (
    EXTRA_KEYS,
    OUTSIDE,
    PROJECT_LEAD,
    Route,
    check_route,
    denied,
    door_cases,
    half_door,
)
from owner_id import OWNER_ID
from roles_stand import roles_off

HUMAN_ADMINS = ("another admin",)  # the owner is a caller of the successes too
TASKS = "/api/projects/crewhub-loops/scheduled-tasks"
RUNS = "/api/scheduled-runs"
MEMBER_LEAD = "plead"  # the member lead agent that `project member lead key` makes
PUBLIC = "https://door.example.test"


def _task(name: str, agent: str = "@lead", state: str = "draft") -> dict[str, object]:
    return {
        "name": name,
        "agent": agent,
        "instruction": "Look at the board and say what moved.",
        "schedule": {"kind": "every_hours", "n": 6},
        "state": state,
    }


def _names(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{"name": f"Task {i}"} for i in range(n)]


def _nothing(door, owner, o, n):  # type: ignore[no-untyped-def]
    return [{} for _ in range(n)]


def _tasks(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n draft tasks made by the product's `POST .../scheduled-tasks` (id and version as it answers)."""
    states = []
    for i in range(n):
        made = owner.post(TASKS, json=_task(f"Task {i}"), headers=o)
        assert made.status_code == 201, (made.status_code, made.text[:200])
        one = made.json()["task"]
        states.append({"id": one["id"], "version": one["version"]})
    return states


def _proposals(door, owner, o, n):  # type: ignore[no-untyped-def]
    """n proposals made by the project's own lead's key, by the product's `POST .../proposals`."""
    lead = door.key(PROJECT_LEAD, "lead")
    states = []
    for i in range(n):
        made = lead.post(
            f"{TASKS}/proposals",
            json={
                "task": {k: v for k, v in _task(f"Proposed {i}").items() if k != "state"},
                "reason": "A check is due",
            },
            headers=o,
        )
        assert made.status_code == 201, (made.status_code, made.text[:200])
        one = made.json()["task"]
        states.append({"id": one["id"], "version": one["version"]})
    return states


def _listed(owner) -> dict[str, list[dict[str, object]]]:  # type: ignore[no-untyped-def]
    shown = owner.get(TASKS).json()
    return {"tasks": shown["tasks"], "proposals": shown["proposals"]}


def _runs(door, owner, o, n, agents=None, running=False):  # type: ignore[no-untyped-def]
    """n runs made as the sweep makes them: a task that is `on` (by the product's route), the project's switch on (by its route), `scheduled_tasks.tick` 7 hours
    on, then the postman's own steps for the delivery (`claim`, `forwarded`: rows only; the postman's `started` asks whether the lead is idle, which only the host's lane observation knows) and, for `running`, the agent's own `start` route. `agents`:
    the agent of each task (`@lead` is the project's lead `loop-lead`; the first state's by default, the member lead `plead` for the others)."""
    names = agents or ["@lead"] + [MEMBER_LEAD] * (n - 1)
    if any(a.startswith("builder:") for a in names):
        _builder_lane(door, owner, o)
    if MEMBER_LEAD in names:
        EXTRA_KEYS["project member lead key"](
            door, owner, o
        )  # made by the product's routes: an agent, a member of the project
    ids = []
    for i, agent in enumerate(names):
        made = owner.post(TASKS, json=_task(f"Run {i}", agent, "on"), headers=o)
        assert made.status_code == 201, (made.status_code, made.text[:200])
        ids.append(made.json()["task"]["id"])
    switched = owner.put(f"{TASKS}-settings", json={"enabled": True, "version": 0}, headers=o)
    assert switched.status_code == 200, (switched.status_code, switched.text[:200])
    db, bus = door.db, door.app.state.chl.bus
    assert scheduled_tasks.tick(db, bus, now=utcnow() + timedelta(hours=7)) == len(ids)
    states = []
    for task_id, agent in zip(ids, names, strict=True):
        runs = owner.get(f"{TASKS}/{task_id}/runs").json()["runs"]
        assert [r["state"] for r in runs] == ["pending"], runs
        states.append(
            {
                "id": runs[0]["id"],
                "task": task_id,
                "agent": PROJECT_LEAD if agent == "@lead" else agent,
            }
        )
    for _ in states:
        got = deliveries.claim(db, bus, public_url=PUBLIC, actor_id="postman", reason="scheduled")
        assert got is not None
        delivery, attempt = str(got["delivery"]["id"]), str(got["attempt_id"])  # type: ignore[index]
        deliveries.forwarded(db, bus, delivery, attempt, str(got["delivery"]["recipient_id"]))  # type: ignore[index]
    if running:
        for state in states:
            if state["agent"].startswith("builder:"):
                who = door.key("bld", "builder")
                head = {**o, LABEL_HEADER: LANE}
            else:
                who, head = door.key(state["agent"], "lead"), o
            assert who.post(f"{RUNS}/{state['id']}/start", headers=head).status_code == 200
    return states


LANE = "bw1"  # the worker lane of a builder run


def _builder_lane(door, owner, o):  # type: ignore[no-untyped-def]
    """A worker lane observed in the herdr session of the project's lead, with no host: the shared builder agent made a member of the project by the product's
    `PUT /api/agents/{name}/projects/{slug}`, and ONE made-up batch of lane observations handed to the domain's own `lanes.ingest` (the batch the host's watcher
    would send: one session, one idle lane). Nothing is run: it is rows."""
    builder = door.db.query_one("SELECT principal_id FROM agents WHERE is_builder_reader = 1")
    session = door.db.query_one(
        "SELECT herdr_session FROM agents WHERE principal_id = ?", (PROJECT_LEAD,)
    )
    assert builder is not None and session is not None
    added = owner.put(f"/api/agents/{builder['principal_id']}/projects/crewhub-loops", headers=o)
    assert added.status_code == 200, (added.status_code, added.text[:200])
    door.key("prb", "probe")  # the agent that reports the batch (the host label binds to it)
    now = utcnow()
    where = str(session["herdr_session"])
    batch = LaneObservations(
        host="door-host",
        sweep_at=to_iso(now),
        sweep_ms=5,  # type: ignore[arg-type]
        sessions=[ObservedSession(session=where, ok=True, lanes=1)],
        lanes=[
            ObservedLane(
                session=where,
                name=LANE,
                pane="w1:p9",
                status="idle",
                seq=1,  # type: ignore[arg-type]
                observed_at=to_iso(now),
            )
        ],
    )
    done = lanes.ingest(door.db, door.app.state.chl.bus, "prb", batch, owner_user_id=OWNER_ID)
    assert done.accepted == 1, done


def _builder_runs(door, owner, o, n):  # type: ignore[no-untyped-def]
    return _runs(door, owner, o, n, agents=[f"builder:{LANE}"] * n)


def _running_builder_runs(door, owner, o, n):  # type: ignore[no-untyped-def]
    return _runs(door, owner, o, n, agents=[f"builder:{LANE}"] * n, running=True)


def _running(door, owner, o, n, agents=None):  # type: ignore[no-untyped-def]
    return _runs(door, owner, o, n, agents, running=True)


def _run_state(owner, s) -> str:  # type: ignore[no-untyped-def]
    return str(owner.get(f"{TASKS}/{s['task']}/runs").json()["runs"][0]["state"])


ROUTES: dict[str, Route] = {
    "task-create": Route(
        _names,
        lambda c, o, s: c.post(TASKS, json=_task(s["name"]), headers=o),
        success=201,
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: s["name"] in [t["name"] for t in _listed(owner)["tasks"]],
    ),
    "settings": Route(  # the project's switch: no task is `on`, so nothing runs
        _nothing,
        lambda c, o, s: c.put(f"{TASKS}-settings", json={"enabled": True, "version": 0}, headers=o),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: owner.get(f"{TASKS}-settings").json()["settings"]["enabled"] is True,
    ),
    "propose": Route(
        _nothing,
        lambda c, o, s: c.post(
            f"{TASKS}/proposals",
            json={
                "task": {k: v for k, v in _task("Proposed").items() if k != "state"},
                "reason": "A check is due",
            },
            headers=o,
        ),
        success=201,
        open_to=(),
        keys_caller="project lead",
        extra_keys=(
            "project member lead key",
        ),  # `_may_propose`: an enabled, internal lead agent that is a member of THIS project, with its own key
        people_succeed=False,  # a person does not propose: the owner is refused too
        outsider=True,
        codes={"lead key": "not_a_member"},
        statuses={"lead key": 404},
        after=lambda owner, s: len(_listed(owner)["proposals"]) >= 1,
    ),
    "proposal-open": Route(
        _proposals,
        lambda c, o, s: c.post(
            f"{TASKS}/proposals/{s['id']}/open", json={"version": s["version"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: s["id"] in [t["id"] for t in _listed(owner)["tasks"]],
    ),
    "proposal-decline": Route(
        _proposals,
        lambda c, o, s: c.post(
            f"{TASKS}/proposals/{s['id']}/decline", json={"version": s["version"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: s["id"] not in [t["id"] for t in _listed(owner)["proposals"]],
    ),
    "task-update": Route(
        _tasks,
        lambda c, o, s: c.put(
            f"{TASKS}/{s['id']}", json={**_task("Renamed"), "version": s["version"]}, headers=o
        ),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: (
            s["id"] in [t["id"] for t in _listed(owner)["tasks"] if t["name"] == "Renamed"]
        ),
    ),
    "task-delete": Route(
        _tasks,
        lambda c, o, s: c.delete(f"{TASKS}/{s['id']}", params={"version": s["version"]}, headers=o),
        open_to=HUMAN_ADMINS,
        after=lambda owner, s: s["id"] not in [t["id"] for t in _listed(owner)["tasks"]],
    ),
    "run-start": Route(  # the agent the run was delivered to: pending -> running
        _runs,
        lambda c, o, s: c.post(f"{RUNS}/{s['id']}/start", headers=o),
        open_to=(),
        keys_caller="project lead",
        extra_keys=("run agent key",),
        people_succeed=False,
        codes={"lead key": "not_found", "builder key": "not_found"},
        statuses={"lead key": 404, "builder key": 404},
        after=lambda owner, s: _run_state(owner, s) == "running",
    ),
    "run-finish": Route(
        _running,
        lambda c, o, s: c.post(
            f"{RUNS}/{s['id']}/finish", json={"result": "done", "summary": "All quiet"}, headers=o
        ),
        open_to=(),
        keys_caller="project lead",
        extra_keys=("run agent key",),
        people_succeed=False,
        codes={"lead key": "not_found", "builder key": "not_found"},
        statuses={"lead key": 404, "builder key": 404},
        after=lambda owner, s: _run_state(owner, s) == "done",
    ),
    "builder-run-start": Route(  # a run for a worker lane: the shared builder key, naming the lane in the `Crewhub-Builder` header
        _builder_runs,
        lambda c, o, s: c.post(f"{RUNS}/{s['id']}/start", headers={**o, LABEL_HEADER: LANE}),
        open_to=("builder key",),
        keys_caller="builder key",
        people_succeed=False,
        codes={"lead key": "not_found"},
        statuses={"lead key": 404},
        after=lambda owner, s: _run_state(owner, s) == "running",
    ),
    "builder-run-finish": Route(
        _running_builder_runs,
        lambda c, o, s: c.post(
            f"{RUNS}/{s['id']}/finish",
            json={"result": "nothing", "summary": "All quiet"},
            headers={**o, LABEL_HEADER: LANE},
        ),
        open_to=("builder key",),
        keys_caller="builder key",
        people_succeed=False,
        codes={"lead key": "not_found"},
        statuses={"lead key": 404},
        after=lambda owner, s: _run_state(owner, s) == "nothing",
    ),
}

CASES = door_cases(ROUTES)


@pytest.mark.parametrize(("name", "half"), CASES, ids=[f"{n}-{h}" for n, h in CASES])
def test_the_door_of_a_scheduled_task_write_route(real_door, name, half) -> None:  # type: ignore[no-untyped-def]
    check_route(real_door, ROUTES[name], half)


RUN_ROUTES = ("run-start", "run-finish", "builder-run-start", "builder-run-finish")
# The agents these routes do not admit: the crewhub lead's ordinary key, an operator and a project-admin agent are agents like any other, but not the run's
# (404, the run is not shown to them). A person is `forbidden` (the table).
OTHER_AGENTS = ("crewhub lead key", "operator key", "project admin key")


@pytest.mark.parametrize("name", list(ROUTES))
def test_no_agent_but_the_ones_the_route_names_has_a_door(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """The writes of a task are a person's: the project's lead, a member lead, the crewhub lead's ordinary key, an operator and a project-admin agent are
    all `forbidden` (the project's lead and a member lead succeed only on a PROPOSAL). On a run, every agent that is not the run's own is told 404 `not_found`:
    the crewhub lead, an operator, a project-admin agent, and the lead and the member lead on each other's run."""
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    identities = {
        who: EXTRA_KEYS[who](real_door, owner, origin)
        for who in OTHER_AGENTS
        if name != "propose" or who != "project lead key"
    }
    if name.startswith("builder-run"):
        # the same agents, none of them the shared builder key: a lane run is the builder's alone
        states = route.make(real_door, owner, origin, 1)
        identities = {
            **identities,
            "project lead": real_door.key(PROJECT_LEAD, "lead"),
            "member lead": EXTRA_KEYS["project member lead key"](real_door, owner, origin),
        }
        runs = {who: states[0] for who in identities}
        want, status = "not_found", 404
    elif name in RUN_ROUTES:
        # a refusal changes nothing, so two runs are enough: the lead's and the member lead's (the three agents above try the lead's)
        states = route.make(real_door, owner, origin, 2, agents=["@lead", MEMBER_LEAD])
        identities = {
            **identities,
            "lead on the member's run": real_door.key(PROJECT_LEAD, "lead"),
            "member on the lead's run": real_door.key(MEMBER_LEAD, "lead"),
        }
        runs = {who: states[0] for who in identities}
        runs["lead on the member's run"] = states[1]
        want, status = "not_found", 404
    else:
        identities["project lead"] = real_door.key(PROJECT_LEAD, "lead")
        identities["project member lead key"] = EXTRA_KEYS["project member lead key"](
            real_door, owner, origin
        )
        states = route.make(real_door, owner, origin, len(identities))
        runs = dict(zip(identities, states, strict=True))
        want, status = "forbidden", 403
    if name == "propose":
        runs = {
            k: v for k, v in runs.items() if k not in ("project lead", "project member lead key")
        }
    for who, state in runs.items():
        outside = name == "propose" and who in OUTSIDE  # asked first whether it is a member
        at, code = (404, "not_a_member") if outside else (status, want)
        denied(lambda c, s=state: route.send(c, origin, s), {who: identities[who]}, at, code, code)


@pytest.fixture(autouse=True)
def _scheduler_globals_restored(monkeypatch: pytest.MonkeyPatch) -> None:
    """CL-631: what the scheduler and the lane ingest keep in module globals is snapshotted before each test and put back after it, so no test depends on how
    many ticks an earlier one ran: `scheduled_tasks._tick_no` (the tick counter the back-off reads), `_failing` (the back-offs), `FAST_WANTED` (the fast loop's
    event) and `lanes._last_updated` (the once-per-5-seconds hint)."""
    monkeypatch.setattr(scheduled_tasks, "_tick_no", [scheduled_tasks._tick_no[0]])
    monkeypatch.setattr(scheduled_tasks, "_failing", dict(scheduled_tasks._failing))
    fast = threading.Event()
    if scheduled_tasks.FAST_WANTED.is_set():
        fast.set()
    monkeypatch.setattr(scheduled_tasks, "FAST_WANTED", fast)
    monkeypatch.setattr(lanes, "_last_updated", dict(lanes._last_updated))


@pytest.mark.parametrize("name", ["builder-run-start", "builder-run-finish"])
def test_a_builder_run_is_the_builders_only_with_its_lane_label(real_door, name) -> None:  # type: ignore[no-untyped-def]
    """The shared builder key with the label of the lane the run was delivered to: 200 (the route's success). With the header MISSING, naming ANOTHER lane, or a
    label that is not a plain name (which counts as none), the run does not exist for it: 404 `not_found`, whatever the route (`_own_run`)."""
    route = ROUTES[name]
    owner, origin, _ = half_door(real_door, "owner")
    [state] = route.make(real_door, owner, origin, 1)
    builder = real_door.key("bld", "builder")
    path = f"{RUNS}/{state['id']}/{'start' if name.endswith('start') else 'finish'}"
    body = {} if name.endswith("start") else {"json": {"result": "nothing", "summary": "All quiet"}}
    for head in ({}, {LABEL_HEADER: "other-lane"}, {LABEL_HEADER: "Not A Label"}):
        got = builder.post(path, headers={**origin, **head}, **body)
        assert got.status_code == 404, (head, got.status_code)
        assert got.json()["error"]["code"] == "not_found", head
    assert route.send(builder, origin, state).status_code == route.success
    assert route.after(owner, state)


def test_with_the_roles_off_the_route_itself_refuses_a_proposal_of_an_outsider(real_door) -> None:  # type: ignore[no-untyped-def]
    """The answer of before the project roles: nobody asks first whether the agent is a member."""
    owner, origin, clients = half_door(real_door, "keys", outsider=True)
    roles_off(real_door.db)
    asked = {
        "lead key": clients["lead key"],
        **{k: EXTRA_KEYS[k](real_door, owner, origin) for k in OUTSIDE},
    }
    route = ROUTES["propose"]
    states = route.make(real_door, owner, origin, len(asked))
    for (who, client), state in zip(asked.items(), states, strict=True):
        denied(lambda c, s=state: route.send(c, origin, s), {who: client}, 403, "forbidden")
