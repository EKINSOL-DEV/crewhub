"""Shared checks of the real-door tests (CL-610.9): one place for what every door test needs (the credential classes, the refusals, the route table and its
cases), so a new door test file does not copy it."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from crewhub_loops.domain import agents
from owner_id import OWNER_ID


def error_code(response: Any) -> str:
    """The API's error code of a refused response (`{"error": {"code": ...}}`)."""
    return str(response.json()["error"]["code"])


# What a class gets where a route says nothing of it: a host key opens its own report route only, a terminal login its own routes only.
CLASS_CODES = {"host key": "host_not_allowed", "terminal login": "pairing_not_allowed"}


def denied(
    send: Callable[[Any], Any],
    who: dict[str, Any],
    status: int,
    code: str | dict[str, str],
    default: str = "forbidden",
) -> None:
    """Every client in `who` is refused with `status` and the error code: one code for all, or one per client name (`CLASS_CODES`, then `default`, where a
    name is not in it)."""
    for name, client in who.items():
        got = send(client)
        want = code if isinstance(code, str) else code.get(name, CLASS_CODES.get(name, default))
        assert got.status_code == status, (name, got.status_code)
        assert error_code(got) == want, (name, error_code(got))


def join(door: Any, agent: str, project: str = "crewhub-loops") -> None:
    """The agent is a MEMBER of the project (the domain call of `PUT /api/agents/{name}/projects/{slug}`). With the project roles on, an agent from
    outside hears that it is no member (404 `not_a_member`) before a route gives its own answer."""
    owner = door.state.settings.owner_user_id
    agents.set_membership(
        door.db, door.state.bus, agent, project, member=True, actor_id=owner, owner_user_id=owner
    )


def member_key(door: Any, agent: str) -> Any:
    """The agent-scope key of a lead agent that is a member of the seeded project, where that project is there (the `generic` config has none)."""
    client = door.key(agent, "lead")
    if door.db.query_one("SELECT 1 FROM projects WHERE slug = 'crewhub-loops'"):
        join(door, agent)
    return client


def key_classes(door: Any, outsider: bool = False) -> dict[str, Any]:
    """The key classes, made through the real door: the agent-scope key of a lead agent that is a member of the seeded project, the builder key, an ordinary probe, gate-sync, a reader, a viewer, a HOST
    key and the crewhub lead's admin-scope key (only in a world that HAS that lead: the seeded `loop-lead` of the full config; the `generic` config of a fresh
    install has none)."""
    classes = {
        "lead key": door.key("boss", "lead") if outsider else member_key(door, "boss"),
        "builder key": door.key("bld", "builder"),
        "probe key": door.key("prb", "probe"),
        "gate-sync key": door.gate_sync(),
        "reader key": door.key("rdr", "reader"),
        "viewer key": door.key("vwr", "viewer"),
        "host key": door.host_key(),
    }
    if door.db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (PROJECT_LEAD,)):
        classes["lead admin key"] = door.key("x", "lead", scope="admin")
    return classes


def people_classes(door: Any, owner: Any, terminal_login: bool = True) -> dict[str, Any]:
    """The people who are not the owner: a member, another human admin and (unless a route is open to it) a terminal login of the owner."""
    classes = {
        "member": door.session("bob", "member"),
        "another admin": door.session("ann", "admin"),
    }
    if terminal_login:
        classes["terminal login"] = door.login(owner)
    return classes


def credential_classes(door: Any, owner: Any, terminal_login: bool = True) -> dict[str, Any]:
    """Every credential class that is not the owner's own session: `key_classes` and `people_classes`."""
    return {**key_classes(door), **people_classes(door, owner, terminal_login)}


def refuse_others(
    send: Callable[[Any], Any],
    door: Any,
    classes: dict[str, Any],
    open_to: tuple[str, ...],
    codes: dict[str, str] | None = None,
    statuses: dict[str, int] | None = None,
) -> None:
    """The refusals of one route: no credential is 401 `unauthenticated`; every class of `classes` that the route is NOT open to is 403 with its real
    code (`codes` for a class the route refuses by a rule of its own, else the class's default; `statuses` for a class the route answers with another
    status, e.g. 404 where the route tells an outsider the project does not exist)."""
    denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    for name, client in classes.items():
        if name not in open_to:
            denied(send, {name: client}, (statuses or {}).get(name, 403), codes or {})


def new_ticket(
    person: Any, origin: dict[str, str], title: str = "One", **more: Any
) -> dict[str, Any]:
    """A ticket made by the product's `POST /api/tickets` in the project `crewhub-loops`."""
    made = person.post(
        "/api/tickets",
        json={"project": "crewhub-loops", "title": title, "kind": "task", **more},
        headers=origin,
    )
    assert made.status_code == 201, made.status_code
    return dict(made.json()["ticket"])


def refetch(person: Any, ticket: dict[str, Any]) -> dict[str, Any]:
    """The ticket as the product shows it now (its version moves with every write)."""
    return dict(person.get("/api/tickets/" + ticket["key"]).json()["ticket"])


def move_to(
    person: Any, origin: dict[str, str], ticket: dict[str, Any], status: str, **more: Any
) -> dict[str, Any]:
    """Move the ticket with the product's `POST /api/tickets/{ref}/move`; returns the ticket as shown after."""
    moved = person.post(
        f"/api/tickets/{ticket['key']}/move",
        json={"version": ticket["version"], "status": status, "afterId": None, **more},
        headers=origin,
    )
    assert moved.status_code == 200, moved.status_code
    return refetch(person, ticket)


# -- the route table: one definition per route, read by one test (tickets, agents, ...) -----------------------------------------------------------------

OUTSIDE = (
    "crewhub lead key",
    "project admin key",
)  # agents of `EXTRA_KEYS` that are no member of `crewhub-loops`
PROJECT_LEAD = "loop-lead"  # the lead of the seeded project `crewhub-loops`
HALF_NAMES = ("keys", "refused", "owner", "member", "another admin")
# `keys`: the key classes refused, and the key that succeeds; `refused`: the people refused; the other three: ONE person who must succeed (a regression that
# refuses an exempted class fails there). One state, one caller each: every case stays well under the 50 ms rule.


@dataclass(frozen=True)
class Route:
    make: Callable[..., list[dict[str, Any]]]  # (door, owner, origin, n) -> n states
    send: Callable[..., Any]  # (client, origin, state) -> response
    success: int = 200  # the status of the route's success, or of its first refusal AFTER the door when success would do heavy or outside work
    success_code: str = ""  # then the error code of that refusal
    open_to: tuple[str, ...] = ()  # the classes exempted from refusal: each one MUST succeed
    codes: dict[str, str] = field(
        default_factory=dict
    )  # the real code of a class the route refuses by a rule of its own
    statuses: dict[str, int] = field(
        default_factory=dict
    )  # the status of a class the route refuses with other than 403 (404 where the project is not shown to it)
    keys_caller: str | None = (
        None  # the key that succeeds in the keys half: a class ("lead key"), or "project lead" (the project's own lead agent)
    )
    extra_keys: tuple[
        str, ...
    ] = ()  # agent keys (names in `EXTRA_KEYS`) that are admitted too, each shown with a state of its own
    people_succeed: bool = True  # False: no person succeeds (the owner is refused too)
    check: Callable[[Any], bool] = lambda response: True  # what the route's success says
    after: Callable[[Any, dict[str, Any]], bool] = lambda owner, state: (
        True
    )  # what the product shows once it has succeeded (a fresh read)
    member_agent: tuple[int, str] | None = (
        None  # in boundary mode `on`, what an ordinary MEMBER agent gets: (status, code or "")
    )
    boundary: bool = False  # a lead agent key can reach it, so the boundary applies
    needs_member: bool = False  # its state asks for `bob`, the member (a wait is put on Bob)
    outsider: bool = False  # a member agent may do this, so the lead key that is refused is one from outside the project (404 `not_a_member`)


def applies(route: Route, half: str) -> bool:
    """Whether a half has something to judge on a route: the key classes and the refused people always; the owner whenever a person may (or must be
    refused); a member or another admin only where the route is open to that class (and must then SUCCEED for it)."""
    return half in ("keys", "refused", "owner") or (route.people_succeed and half in route.open_to)


def door_cases(routes: dict[str, Route]) -> list[tuple[str, str]]:
    return [
        (name, half)
        for name, route in routes.items()
        for half in HALF_NAMES
        if applies(route, half)
    ]


def half_door(
    door: Any, half: str, member_exists: bool = False, outsider: bool = False
) -> tuple[Any, dict[str, str], Any]:
    """The owner, the Origin header of a click and what one half judges: the key classes, the refused people, or the one person who must succeed.
    Only what a half judges is made (each login costs): `bob`, the member, exists only where the half judges Bob or a route's state asks for Bob
    (`member_exists`: a wait is put on Bob)."""
    owner = door.session(OWNER_ID, "admin")
    origin = {"origin": door.origin}
    if half == "keys":
        if member_exists:
            door.session("bob", "member")
        return owner, origin, key_classes(door, outsider)
    if half == "refused":
        who = {
            "member": door.session("bob", "member"),
            "another admin": door.session("ann", "admin"),
            "terminal login": door.login(owner),
        }
        return owner, origin, who
    if half == "owner":
        if member_exists:
            door.session("bob", "member")
        return owner, origin, owner
    if half == "member":
        return owner, origin, door.session("bob", "member")
    if member_exists:
        door.session("bob", "member")
    return owner, origin, door.session("ann", "admin")


def _succeeding_caller(door: Any, route: Route, half: str, who: Any) -> Any:
    """The one caller of a half that must succeed: the project's lead or a key class (keys half), or the person of the half; None when it only refuses."""
    if half == "keys" and route.keys_caller == "project lead":
        return door.key(PROJECT_LEAD, "lead")
    if half == "keys":
        return who.get(route.keys_caller)
    return None if half == "refused" else who


def _agent_made_by_the_owner(owner: Any, origin: dict[str, str], name: str) -> int:
    """An agent made by the product's `POST /api/agents`; returns the revision the product answers."""
    made = owner.post(
        "/api/agents",
        json={"name": name, "displayName": name, "herdrSession": "door"},
        headers=origin,
    )
    assert made.status_code == 201
    return int(made.json()["agent"]["revision"])


def crewhub_lead_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The AGENT-scope key of the enabled crewhub lead: an agent made the crewhub lead by the product's `PUT /api/agents/crewhub-lead`."""
    revision = _agent_made_by_the_owner(owner, origin, "clead")
    assert (
        owner.put(
            "/api/agents/crewhub-lead", json={"name": "clead", "revision": revision}, headers=origin
        ).status_code
        == 200
    )
    return door.key("clead", "lead")


def operator_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of an OPERATOR agent: made one by the product's `PUT /api/agents/{name}/operator` (the owner's session)."""
    revision = _agent_made_by_the_owner(owner, origin, "oper")
    assert (
        owner.put(
            "/api/agents/oper/operator", json={"value": True, "revision": revision}, headers=origin
        ).status_code
        == 200
    )
    return door.key("oper", "lead")


def project_lead_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of the lead agent of the seeded project `crewhub-loops`."""
    return door.key(PROJECT_LEAD, "lead")


def project_admin_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of an agent that holds the project-administration right in `crewhub-loops`, granted by the product's `POST /api/agent-rights` (the owner)."""
    _agent_made_by_the_owner(owner, origin, "padmin")
    project = owner.get("/api/projects/crewhub-loops").json()["project"]["id"]
    granted = owner.post(
        "/api/agent-rights",
        json={"agentId": "padmin", "projectId": project, "right": "project_admin"},
        headers=origin,
    )
    assert granted.status_code == 201
    return door.key("padmin", "lead")


def milestone_owner_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of the agent `mowner`, which a route's states made the OWNER of their milestones (the agent exists by then)."""
    return door.key("mowner", "lead")


def member_lead_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of a lead agent that is a MEMBER of `crewhub-loops` (not its named lead): made by the product's `POST /api/agents`, then made a member by
    the product's `PUT /api/agents/{name}/projects/{slug}` (the owner's session)."""
    _agent_made_by_the_owner(owner, origin, "plead")
    added = owner.put("/api/agents/plead/projects/crewhub-loops", headers=origin)
    assert added.status_code == 200
    return door.key("plead", "lead")


def report_author_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of the agent `rauth`, which a route's states made the AUTHOR of their reports and comments (the agent exists by then)."""
    return door.key("rauth", "lead")


def run_agent_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of the member lead `plead`, which a route's states made the AGENT of their scheduled runs (the agent exists by then)."""
    return door.key("plead", "lead")


def router_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of `postman`, the install's router agent (role `router`: the only caller of the delivery routes the postman drives)."""
    return door.key("postman", "lead")


def deploy_operator_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of the operator agent `oper`, which a route's states made the CLAIMER of their deploys (the agent exists by then)."""
    return door.key("oper", "lead")


def coordinator_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of the seeded agent `triage-lead` (the agent the install flags `coordinator`, never by name in the code under test)."""
    return door.key("triage-lead", "lead")


def lane_watch_key(door: Any, owner: Any, origin: dict[str, str]) -> Any:
    """The key of the lane-watch probe: the agent of role `probe` named `lane-watch`, the only key `PUT /api/lane-watch/observations` takes."""
    return door.key("lane-watch", "probe")


EXTRA_KEYS = {
    "crewhub lead key": crewhub_lead_key,
    "operator key": operator_key,
    "project lead key": project_lead_key,
    "project admin key": project_admin_key,
    "milestone owner key": milestone_owner_key,
    "project member lead key": member_lead_key,
    "report author key": report_author_key,
    "run agent key": run_agent_key,
    "router key": router_key,
    "deploy operator key": deploy_operator_key,
    "coordinator key": coordinator_key,
    "lane-watch key": lane_watch_key,
}


def _admit(
    route: Route, owner: Any, origin: dict[str, str], caller: Any, state: dict[str, Any]
) -> None:
    """The caller passes the door: the route's own success (or, where success is heavy, its first refusal after the door), and what the product shows."""
    got = route.send(caller, origin, state)
    assert got.status_code == route.success, (
        got.status_code,
        got.text[:120],
    )  # a status and a refusal's words, never a secret
    assert not route.success_code or error_code(got) == route.success_code, error_code(got)
    assert route.check(got)
    shown = route.after(owner, state)  # a fresh read, as the product shows it
    assert shown


def check_route(door: Any, route: Route, half: str) -> None:
    """Refused: nobody (401) and every class the route is not open to (403, its real code). Succeeds: every class it IS open to, the owner too, and the
    extra agent keys of the keys half."""
    owner, origin, who = half_door(door, half, route.needs_member, route.outsider)
    extras = route.extra_keys if half == "keys" else ()
    states = route.make(door, owner, origin, 1 + len(extras))
    send = lambda c: route.send(c, origin, states[0])  # noqa: E731
    if half in ("keys", "refused"):
        refuse_others(send, door, who, route.open_to, route.codes, route.statuses)
    if half == "owner" and not route.people_succeed:
        denied(
            send, {"owner": who}, 403, "forbidden"
        )  # no person asks here: the owner is refused too
        return
    caller = _succeeding_caller(door, route, half, who)
    if (
        caller is not None
    ):  # the `refused` half, and a keys half with no key to succeed, only refuse
        _admit(route, owner, origin, caller, states[0])
    for name, state in zip(extras, states[1:], strict=True):
        _admit(route, owner, origin, EXTRA_KEYS[name](door, owner, origin), state)
