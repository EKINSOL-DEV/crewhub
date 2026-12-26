"""CL-853: twelve writes and six previews once with a good answer and with the project roles on, over the real door (the thirteenth write, installing Claude, stands in
`test_real_door_desktop_writes.py`). Each write says what it wrote. Each preview is compared with what the road itself then does, and writes nothing."""

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.domain import cutover, export, filling_obstacles, project_access, tutorial
from crewhub_loops.domain.agent_validation import agent_home
from crewhub_loops.domain.intake_advice import Evidence, Findings
from crewhub_loops.domain.intake_lead import EXAMPLES
from door_checks import _agent_made_by_the_owner
from first_filling import seed
from owner_id import OWNER_ID
from starting_point import StartingPoint, same_login
from test_entity_images import FakeWorker, png
from test_permission_parity import WHO
from test_real_door_intake import ROOT as INTAKE
from test_real_door_intake import (  # noqa: F401  (two are fixtures)
    _roles,
    _send,
    _signed_in,
    person,
    tess,
)
from test_real_door_milestones import _attached, _url
from test_real_door_roles_off import _switch
from test_real_door_roles_on import _boundary
from test_real_door_types_templates import TYPES, _type_json

LEAD, HERE = "loop-lead", "crewhub-loops"
AUTOMATIONS = f"/api/projects/{HERE}/automations"
OWNER = WHO["admin"]


def ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


@pytest.fixture
def owner(real_door: Any) -> Any:
    client = real_door.session(OWNER_ID)
    client.headers["origin"] = real_door.origin
    return client


def fill(door: Any, version: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The product's own first filling, then on. In this world agents work in projects that are not theirs and lose that, which stops a real filling: not here."""
    with monkeypatch.context() as here:
        here.setattr(filling_obstacles, "refuse", lambda _: None)
        seed(door.state, OWNER, expected_version=version)
    _switch(door.db, "true")
    assert project_access.position(door.db) == "on"


ON = StartingPoint[Any]()


@pytest.fixture
def on(real_door: Any, owner: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    def prepare() -> Any:
        _boundary(real_door.db, '"on"')
        version = ok(owner.post("/api/permissions/preview", json={}))["version"]
        fill(real_door, version, monkeypatch)
        return SimpleNamespace(cookies=dict(owner.cookies), password=owner.password)

    same_login(ON.reach(real_door.db, prepare, of=real_door.app), owner)
    return real_door


def last(db: Any, table: str) -> int:
    return int(db.query_one(f"SELECT coalesce(max(rowid),0) AS n FROM {table}")["n"])  # noqa: S608


@contextmanager
def audited(db: Any, *expected: tuple[str, str]) -> Iterator[None]:
    """Exactly these lines come in the audit list, all in the name of the owner."""
    before = last(db, "audit_entries")
    yield
    lines = db.query("SELECT * FROM audit_entries WHERE rowid > ? ORDER BY rowid", (before,))
    assert [(r["action"], r["outcome"], r["actor_id"]) for r in lines] == [
        (*line, OWNER_ID) for line in expected
    ]


def everything(db: Any) -> dict[str, Any]:
    """Every table, without what each signed-in request notes about its own session."""
    names = [r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")]
    return {
        n: [tuple(r) for r in db.query(f"SELECT * FROM {n}")]  # noqa: S608
        for n in names
        if n != "sessions" and not n.startswith("sqlite_")
    }


def previewed(db: Any, owner: Any, url: str, **sent: Any) -> Any:
    """A preview gives a good answer and leaves every table as it was."""
    before = everything(db)
    answer = ok(owner.post(url, **sent))
    assert everything(db) == before
    return answer


# --- the writes ---


def test_the_tutorial_is_made_seen_and_removed(
    on: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tutorial, "SAMPLE_FILE", "generic/seed/sample.yaml")
    others = "SELECT * FROM projects WHERE slug != 'tutorial' ORDER BY id"
    before = [tuple(r) for r in on.db.query(others)]
    made = ok(owner.post("/api/tutorial"), 201)["run"]
    assert (made["projectSlug"], made["tickets"], made["removedAt"]) == ("tutorial", 3, None)
    seen = ok(owner.post("/api/tutorial/seen"))["run"]
    assert [s["id"] for s in seen["steps"] if s["done"]] == ["seen"]
    assert ok(owner.delete("/api/tutorial"))["run"]["removedAt"] is not None
    left = "SELECT count(*) AS n FROM tickets t JOIN projects p ON p.id = t.project_id WHERE p.slug = 'tutorial' AND t.archived_at IS NULL"
    assert on.db.query_one(left)["n"] == 0
    row = on.db.query_one("SELECT archived_by FROM projects WHERE slug = 'tutorial'")
    assert row["archived_by"] == OWNER_ID
    assert [tuple(r) for r in on.db.query(others)] == before


def test_an_agent_is_protected(on: Any, owner: Any) -> None:
    look = "SELECT revision, protected FROM agents WHERE principal_id = ?"
    before = on.db.query_one(look, (LEAD,))
    sent = {"value": True, "revision": before["revision"]}
    with audited(on.db, ("agents.protected", "granted")):
        ok(owner.put(f"/api/agents/{LEAD}/protected", json=sent))
    assert (before["protected"], on.db.query_one(look, (LEAD,))["protected"]) == (0, 1)


def test_an_agent_gets_a_picture(on: Any, owner: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(on.services["uploads"], "worker", FakeWorker())
    file = {"file": ("a.png", png(8), "image/png")}
    with audited(on.db, ("agents.image", "set")):
        put = ok(owner.put(f"/api/agents/{LEAD}/image", files=file))
    assert owner.get(put["imageUrl"]).content == png(128)


def test_the_agents_go_from_the_files_to_crewhub(on: Any, owner: Any) -> None:
    with on.db.write() as conn:
        conn.execute("UPDATE meta SET value = 'files' WHERE key = 'lanes_authority'")
    files = {"files": dict.fromkeys(export.FILES, ""), "pluginText": ""}
    old = ok(owner.post("/api/agents/export", json={"files": files["files"]}))["generation"]
    tried = {
        "exitCode": 0,
        "apiStopped": True,
        "checksums": old["checksums"],
        "pluginChecksum": export.sha256(""),
    }
    plan = {
        **files,
        "generation": old["id"],
        "diffHash": ok(owner.get("/api/agents/cutover/diff"))["diffHash"],
        "rehearsals": dict.fromkeys(cutover.SCRIPTS, tried),
        "revision": 0,
    }
    with audited(on.db, ("inventory.cutover.approve", "approved")):
        said = ok(owner.post("/api/agents/cutover/approve", json=plan))
    assert said["authority"] == "files"  # approved, and nothing moved yet
    go = {**files, "approvalId": said["approval"]["id"], "revision": said["revision"]}
    with audited(on.db, ("inventory.cutover", "db")):
        assert ok(owner.post("/api/agents/cutover", json=go))["authority"] == "db"


def test_an_export_is_said_to_be_installed(on: Any, owner: Any) -> None:
    files = {"files": dict.fromkeys(export.FILES, "")}
    new = ok(owner.post("/api/agents/export", json=files))["generation"]
    with audited(on.db, ("inventory.install", "installed")):
        sent = {"checksums": new["checksums"]}
        done = ok(owner.post(f"/api/agents/export/{new['id']}/installed", json=sent))
    assert (done["generation"]["id"], done["generation"]["state"]) == (new["id"], "installed")


def _lane(db: Any, kind: str) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO agent_profiles (id, key, variant, label, kind, model, effort, sort)"
            " VALUES ('pf_1', 'builders', '', 'Builders', 'claude', 'claude-opus-5-5', 'medium', 1)"
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, cwd, placement, lifecycle,"
            " sort) VALUES ('ln_1', ?, 's', ?, ?, '/home/x', 'split', 'fixed', 1)",
            (LEAD, LEAD, kind),
        )


def test_a_role_gets_another_model(on: Any, owner: Any) -> None:
    _lane(on.db, "claude")
    sent = {"model": "claude-fable-5-1", "effort": "high", "revision": 1}
    with audited(on.db, ("profiles.model", "changed")):
        ok(owner.put("/api/agent-profiles/pf_1/model", json=sent))
    row = on.db.query_one("SELECT model, effort, revision FROM agent_profiles")
    assert tuple(row) == ("claude-fable-5-1", "high", 2)


def test_a_lane_gets_the_folder_of_its_program(on: Any, owner: Any) -> None:
    _lane(on.db, "codex")
    folder = f"{agent_home()}/.codex-two"
    url = f"/api/agents/{LEAD}/lane/program-dir"
    with audited(on.db, ("lanes.program_dir", "changed")):
        ok(owner.put(url, json={"programDir": folder, "revision": ok(owner.get(url))["revision"]}))
    assert ok(owner.get(url))["programDir"] == folder


def test_a_notice_is_taken_and_sent(on: Any) -> None:
    with on.db.write() as conn:
        conn.execute(
            "INSERT INTO notifications (id, recipient_id, code, created_at, subject, dedupe_key)"
            " VALUES ('nt_1', ?, 'note', 't', 'a notice', 'k:nt_1')",
            (LEAD,),
        )
    postman = on.key("postman")
    taken = ok(postman.post("/api/notifications/nt_1/claim"))
    assert taken["recipientId"] == LEAD
    sent = {"outcome": "sent", "claimId": taken["claimId"]}
    ok(postman.post("/api/notifications/nt_1/sent", json=sent), 204)
    row = on.db.query_one("SELECT * FROM notifications WHERE id = 'nt_1'")
    assert (row["claim_id"], row["outcome"]) == (taken["claimId"], "sent")
    assert row["sent_at"] is not None


# --- the six previews, each beside its road ---

RULE = {
    "name": " Label ",
    "when": {"type": "created"},
    "filters": {"kind": "bug"},
    "actions": [{"type": "add_label", "label": "board"}],
}


def test_a_checked_automation_is_the_one_that_is_saved(on: Any, owner: Any) -> None:
    url = f"{AUTOMATIONS}/validate"
    good = previewed(on.db, owner, url, json={"automation": RULE})
    made = ok(owner.post(AUTOMATIONS, json=RULE), 201)["automation"]
    assert good["ok"] and good["automation"].items() <= made.items()
    bad = {**RULE, "actions": [{"type": "add_label", "label": "nowhere"}]}
    said = previewed(on.db, owner, url, json={"automation": bad})
    refused = owner.post(AUTOMATIONS, json=bad)
    assert refused.status_code == 400 and not said["ok"]
    assert said["errors"] == refused.json()["error"]["detail"]["errors"]


def test_what_an_automation_would_do_is_what_it_does(on: Any, owner: Any) -> None:
    now = ok(owner.get(AUTOMATIONS))["settings"]
    ok(owner.put(f"{AUTOMATIONS}/settings", json={"enabled": True, "version": now["version"]}))

    def tickets() -> dict[str, list[str]]:
        labels = {}
        for kind in ("bug", "task"):
            sent = {"project": HERE, "title": "T", "kind": kind}
            key = ok(owner.post("/api/tickets", json=sent), 201)["ticket"]["key"]
            ticket = ok(owner.get(f"/api/tickets/{key}"))["ticket"]
            labels[kind] = [label["name"] for label in ticket["labels"]]
        return labels

    assert tickets() == {"bug": [], "task": []}
    said = previewed(on.db, owner, f"{AUTOMATIONS}/preview", json={"automation": RULE})
    shown = {
        e["ticket"]["kind"]: [a["label"] for a in e["actions"]]
        for e in said["entries"]
        if e["ticket"]["title"] == "T"
    }
    assert shown == {"bug": ["board"], "task": []}
    ok(owner.post(AUTOMATIONS, json={**RULE, "state": "on"}), 201)
    assert tickets() == shown


def test_a_hand_off_takes_what_its_preview_shows(on: Any, owner: Any) -> None:
    origin = {"origin": on.origin}
    [state] = _attached(on, owner, origin, 1)
    _agent_made_by_the_owner(owner, origin, "worker")
    url = _url(state, "/handoff")
    said = previewed(on.db, owner, f"{url}/preview", json={"recipientId": "worker"})
    body = {
        "revision": state["revision"],
        "recipientId": said["recipient"]["id"],
        "requestId": "req-roads-1",
        "tickets": [{k: t[k] for k in ("id", "version")} for t in said["included"]],
    }
    made = ok(owner.post(url, json=body), 201)["handoff"]
    assert made["recipient"] == said["recipient"]
    assert [x["key"] for x in made["tickets"]] == [x["key"] for x in said["included"]]
    row = on.db.query_one("SELECT recipient_id FROM deliveries ORDER BY rowid DESC LIMIT 1")
    assert row["recipient_id"] == "worker"


def test_an_import_does_what_its_preview_shows(on: Any, owner: Any) -> None:
    ok(owner.post(TYPES, json=_type_json("ours")), 201)
    file = ok(owner.get(f"{TYPES}/ours/export"))
    file["types"].append({**file["types"][0], "id": "theirs"})
    said = previewed(on.db, owner, f"{TYPES}/import/preview", json=file)
    shown = {f"{i['kind']}:{i['key']}": i["status"] for i in said["items"]}
    assert shown == {"type:ours": "same", "type:theirs": "new"}
    sent = {"file": file, "fileName": "a.json", "choices": {}, "planDigest": said["planDigest"]}
    done = ok(owner.post(f"{TYPES}/import", json=sent))
    assert (done["added"], done["kept"]) == (["type:theirs"], ["type:ours"])


WRITERS = ("catalog-lead", LEAD)  # a lead of another project, and the lead of this one


def _new_tickets(keys: list[Any]) -> list[int]:
    sent = {"project": HERE, "title": "T"}
    return [key.post("/api/tickets", json=sent).status_code for key in keys]


@pytest.fixture
def compared(real_door: Any, owner: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """What the comparison shows about a new ticket by these two, while both may make one; then the roles are on."""
    url, shown = "/api/permissions/preview", dict.fromkeys(WRITERS, "")
    keys = [real_door.key(who) for who in WRITERS]
    assert _new_tickets(keys) == [201, 201]
    page = previewed(real_door.db, owner, url, json={})
    version = page["version"]
    while not all(shown.values()):
        for item in page["items"]:
            if item["project"] == HERE and item["principalId"] in shown:
                new = {c["id"]: c["proposed"] for c in item["changes"]}
                shown[item["principalId"]] = new.get("ticket.create", "same")
        if not all(shown.values()):
            assert page["nextOffset"] is not None, shown
            ask = {"offset": page["nextOffset"], "version": version}
            page = ok(owner.post(url, json=ask))
    fill(real_door, version, monkeypatch)
    return keys, list(shown.values())


def test_the_roles_decide_what_the_comparison_shows(compared: Any) -> None:
    keys, shown = compared
    assert shown == ["deny", "same"]
    assert _new_tickets(keys) == [404, 201]  # 404 `not_a_member`: it may read the project


def test_a_previewed_instruction_is_what_the_lead_gets(
    real_door: Any,
    person: Any,  # noqa: F811
    tess: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, owner = real_door.db, _signed_in(real_door, OWNER_ID, "admin")
    with db.write() as conn:
        conn.execute("UPDATE projects SET lead_id = ? WHERE id = 'pr_1'", (LEAD,))
    _roles(real_door, 4, "rina", **{"tess": "triager", LEAD: "lead_triage"})
    asked: list[Any] = []

    def advise(to: str, brief: Any) -> Findings:
        asked.append((to, brief.safety, brief.prompt, list(brief.classes)))
        return Findings((Evidence("copy", brief.data.title),))

    monkeypatch.setattr(real_door.services["intake_desk"], "advise", advise)
    text = {"revision": 0, "text": "Judge by the words of the request."}
    assert owner.post(f"{INTAKE}/prompts", json=text).status_code == 409  # not previewed yet
    url, (first, *others) = f"{INTAKE}/prompts/preview", EXAMPLES
    said = [previewed(db, owner, url, json={**text, "example": first})]
    said += [ok(owner.post(url, json={**text, "example": example})) for example in others]
    assert {one["draft"]["result"] for one in said} == {"classes"}
    assert ok(owner.post(f"{INTAKE}/prompts", json=text)) == 1
    ask = {"title": "Totals", "body": "Show them"}
    ok(person.post(f"{INTAKE}/requests", json=ask))
    run = ok(real_door.key(LEAD).post(f"{INTAKE}/lead/next"))["run"]
    assert (LEAD, run["safety"], run["prompt"], run["classes"]) == asked[0]
    assert run["prompt"] == text["text"] and run["request"]["title"] == "Totals"


def test_an_outside_bot_reads_every_project_and_the_roles_stop_only_its_writing(
    real_door: Any,
    owner: Any,
    person: Any,  # noqa: F811
    tess: Any,  # noqa: F811
) -> None:
    """What the dialog "New external bot" and the guide say. The bot is a member of nothing."""
    _send(person)
    _boundary(real_door.db, '"on"')
    _switch(real_door.db, "true")
    assert project_access.position(real_door.db) == "on"
    ticket = str(real_door.db.query_one("SELECT key FROM tickets WHERE archived_at IS NULL")["key"])
    for name, reader in (("bot-writes", False), ("bot-reads", True)):
        ok(
            owner.post(
                "/api/agents",
                json={"name": name, "displayName": name, "external": True, "reader": reader},
            ),
            201,
        )
        bot = real_door.key(name, "lead")
        assert bot.get(f"/api/tickets/{ticket}").status_code == (404 if reader else 200)
        assert bot.get(f"{INTAKE}/inbox").status_code in (403, 404)
        said = bot.post(f"/api/tickets/{ticket}/comments", json={"bodyMarkdown": "hello"})
        assert said.status_code in (403, 404)
        assert reader or "You can read this, but you cannot make this change" in said.text
    assert len(ok(tess.get(f"{INTAKE}/inbox"))["requests"]) == 1  # it is there, for a person


@pytest.mark.parametrize("position", ["false", '"log"', "true"])
def test_the_preview_says_when_agents_from_outside_are_shut_out_and_then_they_are(
    on: Any, owner: Any, position: str
) -> None:
    """With the write boundary on, wherever the roles stand. A person asked the agent."""
    sam = _signed_in(on, "sam", "member")
    with on.db.write() as conn:  # a new person: the roles that the filling gives everybody
        conn.execute(
            "INSERT INTO project_roles SELECT project_id,'sam',value,'standard',1,NULL"
            ' FROM project_access_revisions, json_each(\'["contributor","planner","reviewer"]\')'
            " WHERE revision = 1 AND NOT EXISTS (SELECT 1 FROM project_roles r WHERE"
            " r.project_id = project_access_revisions.project_id AND r.principal_id = 'sam')"
        )
    bot = on.key("out-bot", "lead")
    ticket = ok(sam.post("/api/tickets", json={"project": HERE, "title": "Do"}), 201)["ticket"]
    asked = {"version": ticket["version"], "assigneeId": "out-bot"}
    ok(sam.patch(f"/api/tickets/{ticket['key']}", json=asked))
    _switch(on.db, position)

    def change(how: str, role: str) -> tuple[Any, int]:
        url = f"/api/projects/{HERE}/access/sam/roles"
        shown = ok(owner.post(f"{url}/preview", json={"change": how, "role": role}))
        ok(owner.post(url, json={"change": how, "role": role, "hash": shown["hash"]}))
        said = bot.post(f"/api/tickets/{ticket['key']}/comments", json={"bodyMarkdown": how + role})
        return shown["agentsAsked"], said.status_code

    assert change("take", "reviewer") == (None, 201)
    assert change("take", "contributor") == (None, 201)
    assert change("take", "planner") == ("shut_out", 404)
    assert change("give", "contributor") == ("let_in", 201)
    assert change("give", "planner") == (None, 201)
