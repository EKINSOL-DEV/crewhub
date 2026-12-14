"""CL-312 S1a: the server of the Automations tab, in memory. Contract: tasks/CL-312-S1-api-contract.md.
S1 stores and shows; NOTHING RUNS."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.authorize import admin_route_allowed
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
MEMBER = Principal(id="mia", kind="user", display_name="Mia", via="session", role="member")
AGENT = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
ADMIN_KEY = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    key_scope="admin",
)
CONFIG = Path(__file__).resolve().parents[3] / "config"
P = "/api/projects/crewhub-loops/automations"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    with TestClient(
        create_app(settings), base_url="http://localhost", headers={"origin": settings.public_url}
    ) as c:
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def rule(**more: object) -> dict:
    base: dict = {
        "name": "Label new tickets",
        "when": {"type": "created"},
        "actions": [{"type": "add_label", "label": "board"}],
    }
    return {**base, **more}


def codes(response) -> list[tuple[str, str]]:  # noqa: ANN001
    return [(e["path"], e["code"]) for e in response.json()["error"]["detail"]["errors"]]


def test_only_an_admin_writes_everyone_signed_in_reads(client: TestClient) -> None:
    as_(client, ADMIN)
    made = client.post(P, json=rule())
    assert made.status_code == 201, made.text
    one = made.json()["automation"]
    assert one["version"] == 1 and one["state"] == "draft" and one["moment"] == "created"
    for who in (MEMBER, AGENT):
        as_(client, who)
        assert client.get(P).status_code == 200
        assert client.get("/api/automations/schema").status_code == 200
        assert client.get(P + "/settings").status_code == 200
        assert client.post(P + "/validate", json={"automation": rule()}).status_code == 200
        writes = [
            client.put(P + "/settings", json={"enabled": True, "version": 0}),
            client.post(P, json=rule()),
            client.put(f"{P}/{one['id']}", json={**rule(), "version": 1}),
            client.delete(f"{P}/{one['id']}?version=1"),
        ]
        assert [w.status_code for w in writes] == [403] * 4, who.id
    as_(
        client, ADMIN_KEY
    )  # an admin-scope key: refused on EVERY route, reads included (S1's live ones too)
    every = [
        client.get(P),
        client.get(P + "/settings"),
        client.put(P + "/settings", json={"enabled": True, "version": 0}),
        client.get(f"{P}/{one['id']}/preview"),
        client.post(P + "/preview", json={"automation": rule()}),
        client.get("/api/automations/schema"),
        client.post(P + "/validate", json={"automation": rule()}),
        client.post(P, json=rule()),
        client.put(f"{P}/{one['id']}", json={**rule(), "version": 1}),
        client.delete(f"{P}/{one['id']}?version=1"),
    ]
    assert [r.status_code for r in every] == [403] * 10
    for method, path in (
        ("PUT", "/api/projects/{slug}/automations/settings"),
        ("POST", "/api/projects/{slug}/automations"),
        ("PUT", "/api/projects/{slug}/automations/{id}"),
        ("DELETE", "/api/projects/{slug}/automations/{id}"),
    ):
        assert not admin_route_allowed(method, path.replace("{slug}", "x").replace("{id}", "y"))


def test_a_stale_version_is_refused_for_an_automation_a_delete_and_the_switch(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    one = client.post(P, json=rule()).json()["automation"]
    saved = client.put(f"{P}/{one['id']}", json={**rule(name="Renamed"), "version": 1})
    assert saved.status_code == 200 and saved.json()["automation"]["version"] == 2
    stale = client.put(f"{P}/{one['id']}", json={**rule(name="Lost"), "version": 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    assert stale.json()["error"]["detail"] == {"currentVersion": 2}
    assert client.delete(f"{P}/{one['id']}?version=1").status_code == 409
    assert client.delete(f"{P}/{one['id']}").status_code == 400  # ?version=N is required
    on = client.put(P + "/settings", json={"enabled": True, "version": 0})
    assert on.status_code == 200 and on.json()["settings"]["version"] == 1
    again = client.put(P + "/settings", json={"enabled": False, "version": 0})
    assert again.status_code == 409 and again.json()["error"]["detail"] == {"currentVersion": 1}


def test_the_switch_is_per_project_and_off_until_someone_turns_it_on(client: TestClient) -> None:
    as_(client, ADMIN)
    fresh = client.get(P + "/settings").json()["settings"]
    assert fresh == {"enabled": False, "version": 0, "updatedBy": None, "updatedAt": None}
    assert client.put(P + "/settings", json={"enabled": True, "version": 0}).json()["settings"][
        "enabled"
    ]
    other = client.get("/api/projects/acme-ops/automations/settings").json()["settings"]
    assert other["enabled"] is False and other["version"] == 0
    assert client.get(P).json()["settings"]["enabled"] is True  # the list carries its settings


def test_a_name_that_could_pass_for_an_instruction_is_refused(client: TestClient) -> None:
    as_(client, ADMIN)
    for name in ('Say "hi"', "Do this: now", "Two\nlines"):
        refused = client.post(P, json=rule(name=name))
        assert refused.status_code == 400 and ("name", "name_not_plain") in codes(refused), name
    assert client.post(P, json=rule(name="")).status_code == 400  # empty stays name_invalid


def test_a_refused_action_a_refused_agent_and_the_limits_each_say_where_and_why(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:
        conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'letters-lead'")
        conn.execute(
            "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
            f" SELECT 'letters-lead', id, '{OWNER_ID}', '2026-01-01T00:00:00.000Z' FROM projects WHERE slug = 'crewhub-loops'"
        )
    bad = rule(
        when={"type": "moved", "from": None, "to": "backlog"},
        actions=[
            {"type": "set_done"},
            {"type": "bogus"},
            {"type": "send_to", "agent": "ops-lead"},  # a lead of another project
            {"type": "send_to", "agent": "build-reader"},  # not a lead
            {
                "type": "ask",
                "agent": "letters-lead",
                "instruction": "x" * 281,
                "skill": "no-such-skill",
            },
        ],
    )
    refused = client.post(P, json=bad)
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "validation_error"
    found = codes(refused)
    for expected in (
        ("when.to", "when_to_not_a_moment"),
        ("actions[0].type", "never_action"),
        ("actions[1].type", "unknown_action"),
        ("actions[2].agent", "agent_not_in_project"),
        ("actions[3].agent", "agent_not_lead"),
        ("actions[3]", "send_to_twice"),
        ("actions[4].agent", "agent_disabled"),
        ("actions[4].instruction", "instruction_too_long"),
        ("actions[4].skill", "skill_unknown"),
    ):
        assert expected in found, (expected, found)
    plain = client.post(
        P + "/validate",
        json={
            "automation": rule(
                actions=[{"type": "ask", "agent": "loop-lead", "instruction": "see <b>x</b>"}]
            )
        },
    )
    assert plain.status_code == 200 and plain.json()["ok"] is False
    assert plain.json()["errors"][0]["code"] == "instruction_not_plain"
    state_rows = client.app.state.chl.db.query("SELECT COUNT(*) AS n FROM automations")[0]["n"]  # type: ignore[attr-defined]
    fine = client.post(
        P + "/validate",
        json={
            "automation": rule(
                name="  Ask  ",
                actions=[
                    {
                        "type": "ask",
                        "agent": "@lead",
                        "instruction": "Look at it",
                        "skill": "crewhub-lead",
                    }
                ],
            )
        },
    )
    assert fine.json()["ok"] is True and fine.json()["automation"]["name"] == "Ask"
    assert (
        client.app.state.chl.db.query("SELECT COUNT(*) AS n FROM automations")[0]["n"]
        == state_rows
        == 0
    )  # type: ignore[attr-defined]
    assert (
        client.app.state.chl.db.query(
            "SELECT COUNT(*) AS n FROM audit_entries WHERE action LIKE 'automations.%'"
        )[0]["n"]
        == 0
    )  # type: ignore[attr-defined]


def test_the_list_holds_a_projects_own_in_moment_order_and_a_deleted_one_is_gone(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    review = client.post(
        P, json=rule(name="At review", when={"type": "moved", "from": None, "to": "review"})
    ).json()["automation"]
    created = client.post(P, json=rule(name="At creation")).json()["automation"]
    second = client.post(P, json=rule(name="At creation too")).json()["automation"]
    client.post(
        "/api/projects/acme-ops/automations",
        json=rule(name="Elsewhere", actions=[{"type": "send_to", "agent": "@lead"}]),
    )
    listed = client.get(P).json()["automations"]
    assert [(a["name"], a["moment"]) for a in listed] == [
        ("At creation", "created"),
        ("At creation too", "created"),
        ("At review", "review"),
    ]
    assert [a["position"] for a in listed] == [0, 1, 0]  # the next free place in its moment
    assert review["moment"] == "review" and created["version"] == second["version"] == 1
    gone = client.delete(f"{P}/{created['id']}?version=1")
    assert gone.status_code == 200 and gone.json()["automation"]["deletedAt"] is not None
    assert [a["name"] for a in client.get(P).json()["automations"]] == [
        "At creation too",
        "At review",
    ]
    assert client.delete(f"{P}/{created['id']}?version=2").status_code == 404
    revisions = client.app.state.chl.db.query(  # type: ignore[attr-defined]
        "SELECT version, before_json, after_json FROM automation_revisions"
        " WHERE automation_id = ? ORDER BY id",
        (created["id"],),
    )
    assert [r["version"] for r in revisions] == [1, 2]  # history stays, append-only
    import json

    first, last = (json.loads(r["after_json"]) for r in revisions)
    assert revisions[0]["before_json"] is None and first["id"] == created["id"]
    assert (
        first["deletedAt"] is None and first["projectSlug"] == "crewhub-loops"
    )  # the whole AutomationOut
    assert json.loads(revisions[1]["before_json"])["version"] == 1
    assert (
        last["deletedAt"] is not None and last["version"] == 2
    )  # a delete's after-image is the soft-deleted snapshot


def test_nothing_runs_while_the_switch_is_off_or_the_automation_is_not_on(
    client: TestClient,
) -> None:
    """S1's promise, still true under S4: an automation does nothing unless the project's switch is ON and
    the automation itself is `on`."""
    as_(client, ADMIN)
    client.post(
        P, json=rule(state="on", actions=[{"type": "send_to", "agent": "@lead"}])
    )  # switch is off
    client.put(P + "/settings", json={"enabled": True, "version": 0})
    client.post(P, json=rule(name="A draft", state="draft"))
    client.post(P, json=rule(name="Switched off", state="off"))
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:  # the first one is `on` but its project is switched on only now
        conn.execute("UPDATE automation_settings SET enabled = 0")
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "A ticket"})
    key = made.json()["ticket"]["key"]
    detail = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert detail["labels"] == []
    assert state.db.query("SELECT COUNT(*) AS n FROM automation_runs")[0]["n"] == 0
    with state.db.write() as conn:  # switch on, but only a draft and an off automation can match
        conn.execute("UPDATE automation_settings SET enabled = 1")
        conn.execute("UPDATE automations SET state = 'draft' WHERE state = 'on'")
    client.post("/api/tickets", json={"project": "crewhub-loops", "title": "Another"})
    assert state.db.query("SELECT COUNT(*) AS n FROM automation_runs")[0]["n"] == 0
    # only the transaction code knows the hook: nothing else of the ticket code imports automations
    root = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops" / "domain"
    assert "automation_run" in (root / "tx.py").read_text()
    for name in ("tickets.py", "routing.py", "board.py", "archive.py", "releases.py"):
        assert "automation" not in (root / name).read_text(), name


def test_the_name_check_looks_for_a_line_break_before_it_strips(client: TestClient) -> None:
    """CL-380: `Normal\\n` and `\\nNormal` used to pass because the strip came first."""
    as_(client, ADMIN)
    for name in ("Normal\n", "\nNormal", "Normal\r", "\tNormal"):
        refused = client.post(P, json=rule(name=name))
        assert refused.status_code == 400 and ("name", "name_not_plain") in codes(refused), repr(
            name
        )
    assert (
        client.post(P, json=rule(name="  Normal  ")).status_code == 201
    )  # spaces are still trimmed


def test_the_draft_rules_are_offered_per_type_installed_off_and_fire_nothing(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    state = client.app.state.chl  # type: ignore[attr-defined]
    base = "/api/projects/crewhub-loops/automations/drafts"
    assert client.post(base + "/install").status_code == 409  # no project type: no drafts
    with state.db.write() as conn:
        conn.execute("UPDATE projects SET type = 'development' WHERE slug = 'crewhub-loops'")
    shown = client.get(base).json()
    assert shown["type"] == "development" and not any(d["installed"] for d in shown["drafts"])
    assert [r["n"] for r in shown["applies"]] == [1, 2, 3, 4, 5, 6, 7]
    done = client.post(base + "/install")
    assert done.status_code == 201, done.text
    body = done.json()
    assert len(body["created"]) == 5 and body["skipped"] == [], body  # CL-492: no draft is refused
    assert body["labelsCreated"] == ["to-decide", "triage"], body  # the labels they name are made
    # the project switch is still off and every installed rule is a draft: nothing fires
    listed = client.get(P).json()
    assert listed["settings"]["enabled"] is False
    assert {a["state"] for a in listed["automations"]} == {"draft"}
    assert client.post(base + "/install").json()["created"] == []  # twice adds nothing


def test_an_install_is_one_transaction_and_a_failing_draft_costs_only_itself(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside review r1: the existence check and every insert share ONE write transaction, so two overlapping installs cannot both
    create a draft. CL-437 (the outside review): one draft that fails (here at its insert) is a NAMED skip with a fixed sentence, what it
    wrote is rolled back (its own savepoint), and the other drafts and the request stand."""
    from crewhub_loops.domain import automation_drafts as drafts  # noqa: PLC0415
    from crewhub_loops.domain import automations as service  # noqa: PLC0415

    as_(client, ADMIN)
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:
        conn.execute("UPDATE projects SET type = 'development' WHERE slug = 'crewhub-loops'")
    real, calls = service.insert_checked, []

    def flaky(*args: object, **kwargs: object) -> dict:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "insert_checked", flaky)
    done = client.post("/api/projects/crewhub-loops/automations/drafts/install")
    assert done.status_code == 201, done.text
    body = done.json()
    failed = [s for s in body["skipped"] if s["reason"] == drafts.MALFORMED]
    assert (
        len(failed) == 1 and "boom" not in done.text
    )  # named, with the fixed sentence, never the exception text
    names = [a["name"] for a in client.get(P).json()["automations"]]
    assert (
        sorted(names) == sorted(body["created"]) and failed[0]["name"] not in names
    )  # nothing of the failed one stays
