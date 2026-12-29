"""The first hour of a new, empty installation, from the first start to the first ticket, with the project roles On: once by the routes that
the web app uses, once by the commands. Both with the lead named before the first start (as the Docker file does) and named afterwards.
Nothing is overridden: a real start on an empty database in memory, real sign-ins, real keys; the commands reach the app without a socket.

There is no command that names the first lead or makes a project, so in the second test those two go through the web's routes."""

import hashlib
import http.client
import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import crewhub
import pytest
from fastapi.testclient import TestClient

from conftest import RealDoor, _DoorWorlds
from crewhub_loops.auth import agents_cli, setup_token, users_cli
from crewhub_loops.domain import project_access_seed
from owner_id import OWNER_ID

DOOR_CONFIG = "generic"  # what a new installation starts from: no person, Inbox and its lead
LEAD = "first-lead"
ROLE_STEPS = (
    "a look at intake",
    "the role intake",
    "a look at contributor",
    "the role contributor",
)
LOG = "the roles on Log"
NOT_A_MEMBER = "not_a_member"  # the code of the refusal: its sentence has its own tests
BOTH = pytest.mark.parametrize(
    "real_door",
    [pytest.param({"lead_name": LEAD}, id="lead-named-before"), pytest.param({}, id="lead-named-later")],
    indirect=True,
)  # fmt: skip


class Web:
    """A person's browser: the session cookie and an Origin."""

    def __init__(self, door: Any) -> None:
        self.client: TestClient = door.anonymous()
        self.client.headers["origin"] = door.origin

    def __call__(self, method: str, path: str, body: Any = None, status: int = 200) -> Any:
        got = self.client.request(method, path, json=body)
        assert got.status_code == status, (method, path, got.status_code, got.text[:300])
        return got.json() if got.content else None


def an_agent(door: Any, web: Web, name: str) -> Any:
    """The owner makes the agent and registers its key, as the page does. Answers what sends with it."""
    if door.db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,)) is None:
        web(
            "POST",
            "/api/agents",
            {"name": name, "displayName": name, "herdrSession": "default"},
            201,
        )
    raw = "chl_" + secrets.token_urlsafe(32)  # made here: never printed
    digest = hashlib.sha256(raw.encode()).hexdigest()
    web("POST", f"/api/agents/{name}/keys", {"digest": digest}, 201)
    client = door.anonymous()
    client.headers["authorization"] = f"Bearer {raw}"
    return client


def lead_and_project(door: Any, web: Web) -> None:
    if door.db.query_one("SELECT 1 FROM projects WHERE slug = 'inbox'") is None:
        web("POST", "/api/setup/lead", {"name": LEAD, "session": "default"}, 201)
    web("POST", "/api/projects", {"slug": "web", "key": "WE", "name": "Web", "leadId": LEAD}, 201)


def stand(web: Web) -> str:
    return str(web("GET", "/api/access/state?missing=true")["position"])


@BOTH
def test_the_first_hour_in_the_web(real_door: Any) -> None:
    door, web = real_door, Web(real_door)
    password = secrets.token_urlsafe(18)
    code, _ = setup_token.issue(door.db, ttl_s=600)
    account = {"token": code, "id": OWNER_ID, "name": "Owner", "password": password}
    web("POST", "/api/setup/admin", account, 201)
    assert stand(web) == "on"
    lead_and_project(door, web)

    new = lambda slug: {"project": slug, "title": "a ticket"}  # noqa: E731
    lead = an_agent(door, web, LEAD)
    web("POST", "/api/users", {"id": "somebody", "displayName": "S", "role": "member"}, 201)
    web("PATCH", "/api/users/somebody", {"password": "first " + password})
    person = Web(door)
    person("POST", "/api/auth/login", {"id": "somebody", "password": "first " + password})
    for slug in ("inbox", "web"):  # the project of the first start too, not only the later one
        web("POST", "/api/tickets", new(slug), 201)
        person("POST", "/api/tickets", new(slug), 201)
        assert lead.post("/api/tickets", json=new(slug)).status_code == 201, slug

    helper = an_agent(door, web, "helper")
    refused = helper.post("/api/tickets", json=new("web"))
    assert refused.status_code == 404
    assert refused.json()["error"]["code"] == NOT_A_MEMBER
    web("PUT", "/api/agents/helper/projects/web")
    made = helper.post("/api/tickets", json=new("web"))
    assert made.status_code == 201
    ticket = made.json()["ticket"]
    done = {"version": ticket["version"], "status": "done", "afterId": None}
    web("POST", f"/api/tickets/{ticket['key']}/move", done)

    # the owner's way out: afterwards an agent from outside writes again, and nothing is left On
    outsider = an_agent(door, web, "outsider")
    assert outsider.post("/api/tickets", json=new("web")).status_code == 404
    web("POST", "/api/project-access/enforcing/off")
    assert stand(web) == "off"
    assert outsider.post("/api/tickets", json=new("web")).status_code == 201


@pytest.mark.parametrize("real_door", [{"lead_name": LEAD}], indirect=True)
def test_after_the_way_back_to_on_a_second_off_keeps_the_write_boundary_on(real_door: Any) -> None:
    """The way back to On asks for the boundary's own setting On. So the second Off gives an agent from outside nothing back, as the question
    before Off says, until the owner changes that setting too."""
    door, web, password = real_door, Web(real_door), secrets.token_urlsafe(18)
    code, _ = setup_token.issue(door.db, ttl_s=600)
    account = {"token": code, "id": OWNER_ID, "name": "Owner", "password": password}
    web("POST", "/api/setup/admin", account, 201)
    lead_and_project(door, web)
    outsider, own = an_agent(door, web, "outsider"), "/api/features/global/agent_write_boundary"

    def turn(to: str, status: int = 200, **more: Any) -> None:
        revision = web("GET", "/api/access/state?missing=true")["revision"]
        web(
            "POST",
            "/api/project-access/enforcing",
            {"to": to, "revision": revision, **more},
            status,
        )

    def boundary(value: str, **more: Any) -> None:
        revision = web("GET", own)["feature"]["revision"] or 0
        web("PUT", own, {"value": value, "revision": revision, **more})

    def writes() -> int:
        got = outsider.post("/api/tickets", json={"project": "web", "title": "a ticket"})
        return int(got.status_code)

    web("POST", "/api/project-access/enforcing/off")
    assert (stand(web), web("GET", own)["feature"]["value"], writes()) == ("off", "log", 201)
    turn("log")
    no_day = {"withoutWholeDay": True, "reason": "a new crewhub has nothing to count"}
    turn("on", 409, **no_day)  # the boundary first
    seen = web("POST", "/api/write-boundary/before-on")
    boundary("on", list={"since": seen["since"], "mark": seen["mark"]})
    turn("on", **no_day)
    assert (stand(web), writes()) == ("on", 404)
    web("POST", "/api/project-access/enforcing/off")
    assert (stand(web), web("GET", own)["feature"]["value"], writes()) == ("off", "on", 404)
    boundary("log")
    assert writes() == 201


class Answer:
    def __init__(self, got: Any) -> None:
        self.status, self._raw = got.status_code, got.content

    def read(self, _limit: int = -1) -> bytes:
        return bytes(self._raw)


class Wire(http.client.HTTPConnection):
    """The command line's connection, answered by the app in memory."""

    def __init__(self, door: Any) -> None:
        super().__init__("localhost")
        self.client = door.anonymous()

    def request(self, method: str, url: str, body: Any = None, headers: Any = None, **_: Any) -> None:  # type: ignore[override]  # fmt: skip
        sent = {k: v for k, v in dict(headers or {}).items() if k != "Host"}
        self.got = Answer(self.client.request(method, url, content=body, headers=sent))

    def getresponse(self) -> Any:
        return self.got


@BOTH
def test_the_first_hour_by_the_commands(
    real_door: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    door = real_door
    for tool in (users_cli, agents_cli):
        monkeypatch.setattr(tool, "open_db", lambda *_: door.db)
        monkeypatch.setattr(tool, "close_db", lambda _db: None)
    keys = tmp_path / "keys"
    keys.mkdir(mode=0o700)
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(keys))
    monkeypatch.setattr(crewhub, "api_connection", lambda _timeout: Wire(door))

    def run(agent: str, *words: str) -> tuple[int, str]:
        monkeypatch.setenv("CREWHUB_AGENT", agent)
        capsys.readouterr()
        try:
            code = int(crewhub.main(list(words)) or 0)
        except SystemExit as end:
            code = int(end.code or 0)
        said = capsys.readouterr()
        return code, said.out + said.err

    def key(agent: str) -> None:
        file = keys / f"agent-{agent}.key"
        file.write_text("chl_" + secrets.token_urlsafe(32) + "\n")
        file.chmod(0o400)
        assert agents_cli.main(["register", agent, "--key-file", str(file)]) == 0

    password = tmp_path / "password"
    password.write_text(secrets.token_urlsafe(18))
    person = ["create", OWNER_ID, "--name", "Owner", "--role", "admin"]
    assert users_cli.main([*person, "--password-file", str(password)]) == 0
    web = Web(door)
    web("POST", "/api/auth/login", {"id": OWNER_ID, "password": password.read_text()})
    assert stand(web) == "on"
    lead_and_project(door, web)
    key(LEAD)
    for slug in ("inbox", "web"):
        code, said = run(LEAD, "ticket", "new", "--project", slug, "--title", "by the lead")
        assert code == 0, said

    agent = {"name": "helper", "displayName": "Helper", "herdrSession": "default"}
    web("POST", "/api/agents", agent, 201)
    key("helper")
    ask = ("ticket", "new", "--project", "web", "--title", "by the helper")
    code, said = run("helper", *ask)
    assert code == 1 and NOT_A_MEMBER in said
    web("PUT", "/api/agents/helper/projects/web")
    code, said = run("helper", "--json", *ask)
    assert code == 0, said
    ticket = json.loads(said)["ticket"]["key"]
    for words in (["comment", ticket, "--body", "begun"], ["move", ticket, "in_progress"]):
        code, said = run("helper", "ticket", *words)
        assert code == 0, said


@pytest.fixture
def never_on(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[RealDoor]:
    """The same new installation, but one where nothing turned the roles on or filled them in."""
    worlds = _DoorWorlds(request, tmp_path_factory)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(project_access_seed, "first_start", lambda _tx, _saved: None)
        world = worlds.get({"lead_name": LEAD})
    yield RealDoor(world.app, world.origin, world.portal, world.reset)
    worlds.close()


def answers(door: Any, *, off: bool) -> dict[str, tuple[int, str]]:
    """What everybody may do in the first hour: of each step the status, and what a refusal says."""
    web, password = Web(door), secrets.token_urlsafe(18)
    code, _ = setup_token.issue(door.db, ttl_s=600)
    account = {"token": code, "id": OWNER_ID, "name": "Owner", "password": password}
    web("POST", "/api/setup/admin", account, 201)
    if off:
        assert stand(web) == "on"
        web("POST", "/api/project-access/enforcing/off")
    assert stand(web) == "off"
    lead_and_project(door, web)
    senders = {name: an_agent(door, web, name) for name in (LEAD, "helper", "outsider")}
    web("PUT", "/api/agents/helper/projects/web")
    people = (("person", "member", False), ("desk", "member", True), ("second-admin", "admin", False))  # fmt: skip
    for name, role, restricted in people:
        made = {"id": name, "displayName": name, "role": role, "restricted": restricted}
        web("POST", "/api/users", made, 201)
        web("PATCH", f"/api/users/{name}", {"password": "first " + password})
        browser = Web(door)
        browser("POST", "/api/auth/login", {"id": name, "password": "first " + password})
        senders[name] = browser.client
    senders["owner"] = web.client

    said: dict[str, tuple[int, str]] = {}

    def step(who: str, what: str, method: str, path: str, body: Any = None) -> Any:
        got = senders[who].request(method, path, json=body)
        refusal = str(got.json()["error"]) if got.status_code >= 400 else ""
        said[f"{who}: {what}"] = (got.status_code, refusal)
        return got.json() if got.content else {}

    kept = web("POST", "/api/tickets", {"project": "web", "title": "of the owner"}, 201)["ticket"]
    for who in senders:
        step(who, "a ticket in Inbox", "POST", "/api/tickets", {"project": "inbox", "title": "t"})
        own = step(who, "a ticket", "POST", "/api/tickets", {"project": "web", "title": "t"})
        note = {"bodyMarkdown": "a word"}
        step(who, "a comment", "POST", f"/api/tickets/{kept['key']}/comments", note)
        for status in ("planned", "in_progress", "review", "done"):
            if "ticket" in own:
                path = f"/api/tickets/{own['ticket']['key']}/move"
                move = {"version": own["ticket"]["version"], "status": status, "afterId": None}
                moved = step(who, f"a move to {status}", "POST", path, move)
                own["ticket"]["version"] = moved.get("ticket", own["ticket"])["version"]
        step(who, "a label", "POST", "/api/projects/web/labels", {"name": who, "color": "coral"})
        step(who, "a member", "PUT", "/api/agents/outsider/projects/inbox")
        agent = {"name": f"of-{who}", "displayName": "A", "herdrSession": "default"}
        step(who, "an agent", "POST", "/api/agents", agent)
        project = {"slug": f"of-{who}", "key": who[:3].upper(), "name": "P", "leadId": LEAD}
        step(who, "a project", "POST", "/api/projects", project)
        step(who, "off", "POST", "/api/project-access/enforcing/off")
        for account_id, role in (("desk", "intake"), ("person", "contributor")):
            url = f"/api/projects/web/access/{account_id}/roles"
            wanted = {"change": "give", "role": role}
            hash_ = step(who, f"a look at {role}", "POST", f"{url}/preview", wanted).get("hash")
            step(who, f"the role {role}", "POST", url, {**wanted, "hash": hash_ or "0" * 64})
    now = web("GET", "/api/access/state?missing=true")["revision"]
    for who in senders:  # the owner is the last one, so for everybody the roles are still off
        step(who, LOG, "POST", "/api/project-access/enforcing", {"to": "log", "revision": now})
    return said


@pytest.mark.parametrize("real_door", [{"lead_name": LEAD}], indirect=True)
def test_off_brings_everything_back_but_the_roles_that_are_filled_in(
    real_door: Any, never_on: RealDoor
) -> None:
    """Off: the roles decide nothing. ONE CAUSE makes a difference with an installation where they never were on: the roles stay filled in. It shows
    in two places: an admin can give a role by hand, and the owner can put the roles on Log at once. Both are refused until the first filling where
    they never were on. A third place makes this red.

    It is slow for a test, because it asks everything of seven senders in two installations: about 270 real requests."""
    before, after = answers(never_on, off=False), answers(real_door, off=True)
    assert before.keys() == after.keys()
    differ = {step: (before[step], after[step]) for step in before if before[step] != after[step]}
    assert len(before) > 100

    # an admin gives a person a role by hand, first a look and then the role itself
    looks = {f"{who}: {what}" for who in ("second-admin", "owner") for what in ROLE_STEPS}
    assert differ.keys() == looks | {f"owner: {LOG}"}

    refused, done = differ.pop(f"owner: {LOG}")
    assert refused[0] == 409 and "have not been filled in yet" in refused[1]
    assert done == (200, "")
    for refused, _ in differ.values():
        assert refused[0] == 409
        assert "has no first version of its roles yet, so no role can be given" in refused[1]
    given = after["second-admin: a look at intake"], after["second-admin: the role intake"]
    assert given == ((200, ""), (200, ""))
    for step in differ.keys() - {"second-admin: a look at intake", "second-admin: the role intake"}:
        assert after[step][0] == 409 and "has that role already" in after[step][1]
