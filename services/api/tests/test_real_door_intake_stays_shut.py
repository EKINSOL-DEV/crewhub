"""CL-856: a new installation starts with the project roles on, and Intake can be switched on in no
project of it, by nobody and by no road. Its own roads then do nothing there. A real start on an
empty database in memory, real sign-ins and keys. All that people can prepare is done first (the
approval, the owner's yes, the roles), so only the list in `domain/intake_open.py` is left."""

import json
import re
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api import security
from crewhub_loops.auth import setup_token
from crewhub_loops.domain import intake_open
from owner_id import OWNER_ID
from test_first_hour import LEAD, Web, an_agent, lead_and_project, stand

DOOR_CONFIG = "generic"
SRC = Path(__file__).resolve().parents[1] / "src/crewhub_loops"
NEW = pytest.mark.parametrize("real_door", [{"lead_name": LEAD}], indirect=True)
PROJECTS = ("inbox", "web")  # the one of the first start, and one made later
SCOPE = {"requestId": "r-1", "revision": 1, "policyRevision": 0, "promptRevision": 0}
HERE, ON_TICKET = "/api/intake/{project_id}", "/api/tickets/{ref}/request"
TYPE = {"id": "desk", "label": "Desk", "explainer": "Requests come in here"}
FEATURES, PLUGINS = "/api/projects/{slug}/features", "/api/projects/{slug}/plugins/{plugin_id}"
TYPES, BUILT_IN = "/api/project-types", "/api/builtin-plugins/{plugin_id}"
# Every road that switches, or that makes a project or a type of project, and what it is sent
ON = {"enabled": True, "revision": 0}
SWITCHES: dict[tuple[str, str], dict[str, Any]] = {
    ("PUT", PLUGINS): ON,
    ("PUT", f"{FEATURES}/{{feature_id}}"): ON,
    ("PUT", FEATURES): {"key": "intake", "value": True, "revision": 0},
    ("PUT", "/api/features/global/{key}"): {"value": True, "revision": 0},
    ("PUT", f"{BUILT_IN}/removal"): {"removed": False, "revision": 0},
    ("PUT", f"{BUILT_IN}/retry"): {},
    ("POST", "/api/projects"): {"slug": "later", "key": "LA", "name": "N", "leadId": LEAD},
    ("POST", TYPES): TYPE,
    ("POST", f"{TYPES}/import/preview"): {},
    ("POST", f"{TYPES}/import"): {},
}
MAKES = {("POST", "/api/projects"), ("POST", TYPES)}  # these have a test of their own below
IMPORTS = {("POST", f"{TYPES}/import/preview"), ("POST", f"{TYPES}/import")}
# No switch: what a plugin adds itself, its approval (given in `prepared`), secrets and settings,
# and changes of a type that is there
OTHERS = re.compile(
    r"^/api/plugins/|/access/|/secrets/|/plugin-settings/|/project-types/\{type_id\}"
)
# What every road of Intake in the app takes: a good body, or the query of a GET
ROADS: dict[tuple[str, str], dict[str, Any]] = {
    ("GET", "/api/intake"): {},
    ("GET", f"{HERE}/requests"): {},
    ("POST", f"{HERE}/requests"): {"title": "T", "body": "B"},
    ("POST", f"{HERE}/requests/{{request_id}}/reply"): {"revision": 1, "body": "B"},
    ("POST", f"{HERE}/requests/{{request_id}}/withdraw"): {},
    ("POST", f"{HERE}/files"): {},
    ("GET", f"{HERE}/requests/{{request_id}}/files/{{attachment_id}}"): {},
    ("POST", f"{HERE}/requests/{{request_id}}/erase"): {"revision": 1, "files": True},
    ("POST", f"{HERE}/requests/{{request_id}}/files/{{attachment_id}}/remove"): {"revision": 1},
    ("GET", f"{HERE}/inbox"): {},
    ("POST", f"{HERE}/questions"): {"scope": SCOPE, "body": "B"},
    ("POST", f"{HERE}/notes"): {"scope": SCOPE, "body": "B"},
    ("POST", f"{HERE}/corrections"): {"scope": SCOPE, "classes": ["work"], "reason": "R"},
    ("GET", f"{HERE}/corrections/{{request_id}}"): {},
    ("POST", f"{HERE}/confirmations"): SCOPE,
    ("POST", f"{HERE}/refusals"): {"scope": SCOPE, "reason": "R"},
    ("POST", f"{HERE}/retractions"): SCOPE,
    ("POST", f"{HERE}/acceptances"): {"scope": SCOPE, "destination": "backlog"},
    ("POST", f"{HERE}/declines"): {"scope": SCOPE, "reason": "R"},
    ("POST", f"{HERE}/followups"): {"scope": SCOPE, "replyRevision": 2},
    ("POST", f"{HERE}/followups/new"): {"scope": SCOPE, "replyRevision": 2},
    ("POST", f"{HERE}/followups/refuse"): {"scope": SCOPE, "replyRevision": 2, "reason": "R"},
    ("GET", f"{HERE}/owner-notices"): {"setting": "policy"},
    ("GET", f"{HERE}/policies"): {},
    ("POST", f"{HERE}/policies"): {"revision": 0, "rules": {"work": "allow"}},
    ("GET", f"{HERE}/visibility"): {},
    ("PUT", f"{HERE}/visibility"): {"revision": 0, "visibility": "outcome"},
    ("POST", f"{HERE}/clarifications"): {"scope": SCOPE, "classes": ["work"], "reason": "R"},
    ("GET", f"{HERE}/prompts"): {},
    ("POST", f"{HERE}/prompts"): {"revision": 0, "text": "T"},
    ("POST", f"{HERE}/prompts/restore"): {"revision": 1, "sourceRevision": 1},
    ("POST", f"{HERE}/prompts/preview"): {"revision": 0, "text": "T", "example": "copy"},
    ("POST", f"{HERE}/lead/next"): {},
    ("POST", f"{HERE}/lead/runs/{{run_id}}"): {"result": "escalate"},
    ("GET", ON_TICKET): {},
    ("GET", f"{ON_TICKET}/files/{{file_id}}"): {},
}


def _roads(app: Any) -> set[tuple[str, str]]:
    """By its address or by what the code behind it uses, so also a road of Intake elsewhere."""
    return {
        (method, route.path)
        for route in security._walk(app.routes)  # noqa: SLF001
        if hasattr(route, "endpoint")
        and ("intake" in route.path or any("intake" in n for n in route.endpoint.__globals__))
        for method in route.methods - {"HEAD"}
    }


def _switches(app: Any) -> set[tuple[str, str]]:
    return {
        (method, route.path)
        for route in security._walk(app.routes)  # noqa: SLF001
        if re.search(r"plugin|feature|project-type|^/api/projects$", getattr(route, "path", ""))
        and not OTHERS.search(route.path)
        for method in (getattr(route, "methods", None) or set()) - {"GET", "HEAD"}
    }


def _give(web: Web, who: str, *roles: str) -> None:
    for slug in PROJECTS:
        for role in roles:
            url, wanted = (
                f"/api/projects/{slug}/access/{who}/roles",
                {"change": "give", "role": role},
            )
            web("POST", url, {**wanted, "hash": web("POST", f"{url}/preview", wanted)["hash"]})


@pytest.fixture
def prepared(real_door: Any) -> Iterator[tuple[Any, dict[str, Any]]]:
    """The new installation and everybody in it. The owner and the second admin gave themselves both
    roles of Intake, the owner approved it and said yes to it, in both projects."""
    door, web = real_door, Web(real_door)
    password = secrets.token_urlsafe(18)
    code, _ = setup_token.issue(door.db, ttl_s=600)
    account = {"token": code, "id": OWNER_ID, "name": "Owner", "password": password}
    web("POST", "/api/setup/admin", account, 201)
    assert stand(web) == "on"
    lead_and_project(door, web)
    who = {"owner": web.client}
    for name, role, restricted in (("ann", "admin", False), ("tess", "member", False), ("rina", "member", True)):  # fmt: skip
        made = {"id": name, "displayName": name, "role": role, "restricted": restricted}
        web("POST", "/api/users", made, 201)
        web("PATCH", f"/api/users/{name}", {"password": "first " + password})
        page = Web(door)
        page("POST", "/api/auth/login", {"id": name, "password": "first " + password})
        who[name] = page.client
    _give(web, OWNER_ID, "intake", "triager")
    ann = Web(door)
    ann.client = who["ann"]
    _give(ann, "ann", "intake", "triager")
    _give(web, "tess", "triager")
    _give(web, "rina", "intake")
    who["the lead"] = an_agent(door, web, LEAD)
    who["the lead, admin key"] = door.key("x", "lead", scope="admin")
    who["helper"] = an_agent(door, web, "helper")
    for slug in PROJECTS:
        web("PUT", f"/api/agents/helper/projects/{slug}")
        for revision, decision in enumerate(("approve", "opt_in")):
            reviews = web("GET", f"/api/projects/{slug}/plugins/access")["reviews"]
            [mine] = [r for r in reviews if r["pluginId"] == "intake"]
            body = {"decision": decision, "revision": revision, "comparison": mine["comparison"]}
            web("PUT", f"/api/projects/{slug}/plugins/intake/access/{mine['channel']}", body)
    yield door, who


def _on(door: Any) -> list[str]:
    """Where the switch of Intake was ever touched, and what the audit log holds of it."""
    rows = door.db.query(
        "SELECT project_id AS x FROM project_plugins WHERE plugin_id = 'intake' UNION ALL"
        " SELECT action FROM audit_entries WHERE action = 'plugins.enable'"
    )
    return [str(row["x"]) for row in rows]


def _kept(door: Any) -> dict[str, list[Any]]:
    """Every row of every table, but for when somebody was last here; and the files."""
    kept: dict[str, list[Any]] = {}
    for table in door.db.query("SELECT name FROM sqlite_master WHERE type='table'"):
        rows = [dict(row) for row in door.db.query(f'SELECT * FROM "{table["name"]}"')]
        kept[table["name"]] = [
            {k: v for k, v in row.items() if k not in ("last_seen_at", "last_used_at")}
            for row in rows
        ]
    root = door.services["uploads"].root
    return kept | {"files": [str(f) for f in sorted(root.rglob("*")) if f.is_file()]}


@pytest.fixture
def listed(intake_list: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The list as it stands in the code: the other tests run without it."""
    monkeypatch.setattr(intake_open, "OPEN", intake_list)


@NEW
def test_the_roads_judged_here_are_the_ones_of_the_app(real_door: Any) -> None:
    """A new road of Intake, or a new one that switches or makes a project, comes here too."""
    assert _roads(real_door.app) == set(ROADS)
    assert _switches(real_door.app) == set(SWITCHES)
    # and behind them one function writes the switch, called from two places
    text = {str(f.relative_to(SRC)): f.read_text(encoding="utf-8") for f in SRC.rglob("*.py")}
    writes = re.compile(r'cas_write\(\s*\w+,\s*"project_plugins"|(INTO|UPDATE) project_plugins')
    assert {f for f, code in text.items() if writes.search(code)} == {"domain/plugins.py"}
    calls = re.compile(
        r"\bplugins?(_service)?\.set_enabled\(|domain\.plugins import[^)]*\bset_enabled"
    )
    assert {f for f, code in text.items() if calls.search(code)} == {
        "api/routers/plugins.py",
        "domain/feature_switch.py",
    }


@NEW
@pytest.mark.usefixtures("listed")
def test_nobody_switches_intake_on_in_any_project(prepared: Any) -> None:
    door, who = prepared
    for (method, road), body in SWITCHES.items():
        if (method, road) in MAKES | IMPORTS:
            continue
        for slug in PROJECTS if "{slug}" in road else PROJECTS[:1]:
            path = re.sub(r"\{(plugin_id|feature_id|key)\}", "intake", road.replace("{slug}", slug))
            for name, client in who.items():
                got = client.request(method, path, json=body)
                case = (name, method, path, got.status_code, got.text[:200])
                assert 400 <= got.status_code < 500, case
                if name in ("owner", "ann") and body is ON:  # nothing else is left that stops them
                    assert got.json()["error"]["detail"]["reason"] == "intake_not_ready", case
    assert _on(door) == []


@NEW
@pytest.mark.usefixtures("listed")
def test_no_new_project_type_or_import_brings_it(
    prepared: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    door, who = prepared
    # a 400 names the wrong field from the description of the whole app, half a second to write
    monkeypatch.setattr(door.app, "openapi", lambda: {})
    owner, wish = who["owner"], {"plugins": {"intake": True}, "features": {"intake": True}}
    project = SWITCHES["POST", "/api/projects"]
    for path, body in (("/api/projects", project), (TYPES, TYPE)):
        for key, value in wish.items():
            assert owner.post(path, json={**body, key: value}).status_code == 400, (path, key)
        assert owner.post(path, json=body).status_code == 201, path
    file = owner.get(f"{TYPES}/desk/export").json()
    file["types"][0]["id"] = "asks"
    with_type = {**project, "slug": "typed", "key": "TY", "type": "asks", "installDrafts": True}
    for where in (file, file["types"][0]):
        for key, value in wish.items():
            where[key] = value
            sent = owner.post(f"{TYPES}/import/preview", json=file)
            assert sent.status_code == 400, (key, sent.text)
            del where[key]
    plan = owner.post(f"{TYPES}/import/preview", json=file).json()
    done = {"file": file, "planDigest": plan["planDigest"]}
    assert owner.post(f"{TYPES}/import", json=done).status_code == 200
    made = owner.post("/api/projects", json=with_type)
    assert made.status_code == 201, made.text
    for slug in ("later", "typed"):
        got = owner.put(f"/api/projects/{slug}/plugins/intake", json=ON)
        assert got.status_code == 409, got.text
    assert _on(door) == []


@NEW
@pytest.mark.usefixtures("listed")
def test_the_roads_of_intake_do_nothing_there(prepared: Any) -> None:
    door, who = prepared
    ids = {r["slug"]: r["id"] for r in door.db.query("SELECT id, slug FROM projects")}
    ticket = who["owner"].post("/api/tickets", json={"project": "web", "title": "an ordinary one"})
    fill = {"ref": ticket.json()["ticket"]["key"], "request_id": "r-1", "attachment_id": "at_1",
            "run_id": "run-1", "file_id": "at_1"}  # fmt: skip
    before = _kept(door)
    for (method, road), body in ROADS.items():
        for slug in PROJECTS if "{project_id}" in road else PROJECTS[1:]:
            path = road.format(project_id=ids[slug], **fill)
            sent = json.loads(json.dumps(body))
            for part in (sent, sent.get("scope")):
                if part and "policyRevision" in part:
                    part["projectId"] = ids[slug]
            files = {"file": ("a.csv", b"a,b")} if path.endswith("/files") else None
            for name, client in who.items():
                if slug == "inbox" and name in ("tess", "helper", "the lead, admin key"):
                    continue  # refused by what they are, in one project as in the other
                how = (
                    {"params": sent}
                    if method == "GET"
                    else {"files": files}
                    if files
                    else {"json": sent or None}
                )
                got = client.request(method, path, **how)
                case = (name, method, path, got.status_code, got.text[:200])
                if road == "/api/intake" and got.status_code == 200:
                    assert got.json()["projects"] == [], case
                elif road == ON_TICKET and got.status_code == 200:
                    assert (got.json()["messages"], got.json()["erase"]) == ([], None), case
                else:
                    assert got.status_code in (403, 404, 409, 503), case
    after = _kept(door)
    assert {t for t in before | after if before.get(t) != after.get(t)} == set()


@NEW
def test_without_the_list_the_same_owner_opens_it_and_a_request_arrives(prepared: Any) -> None:
    """So it is the list that keeps it shut above, and not something these tests forgot."""
    door, who = prepared
    assert who["owner"].put("/api/projects/web/plugins/intake", json=ON).status_code == 200
    [web] = door.db.query("SELECT id FROM projects WHERE slug = 'web'")
    form = {"title": "T", "body": "B"}
    here = f"/api/intake/{web['id']}"
    assert who["rina"].post(f"{here}/requests", json=form).status_code == 200
    for page in ("requests", "inbox", "policies", "visibility", "prompts"):
        assert who["ann"].get(f"{here}/{page}").status_code == 200, page
    [inbox] = door.db.query("SELECT id FROM projects WHERE slug = 'inbox'")
    assert who["ann"].get(f"/api/intake/{inbox['id']}/inbox").status_code == 404
    assert _on(door) == [web["id"], "plugins.enable"]
