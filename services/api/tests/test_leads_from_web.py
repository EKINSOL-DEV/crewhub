"""CL-530 part 2: a NEW lead and its project made from the web on a server install, through the REAL authentication (the owner's
session cookie with an Origin; an agent key is refused). The plan card writes nothing; a click on a moved plan is 409 and writes
nothing; the click makes the project (bound to the chosen computer), the lead, its lane and ONE lead-start request in one transaction;
only THAT computer's host key is handed the start; a repo project's start is HELD until its clone is reported; a lead without a
project cannot be started from the web; and a server on files authority is refused before anything is made. In memory."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.auth.agents import fingerprint_of, key_digest
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.auth.service import SESSION_COOKIE, token_hash
from crewhub_loops.domain import project_starts
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from other_host import record_other_host
from owner_id import OWNER_ID
from shared_app import served, shared_app
from test_acts_without_a_role import Roles

KEY_A, KEY_B = "chh_" + "E" * 43, "chh_" + "F" * 43
AGENT_KEY = "chl_" + "b" * 43
SESSION = "web-session-token"
ROOT = "/home/tester/work/shop"


class World:
    def __init__(self, client: TestClient, origin: str) -> None:
        self.client, self.origin = client, origin
        self.db = client.app.state.chl.db  # type: ignore[attr-defined]
        self.host_a, _, _ = HostKeys(self.db).enroll("mac-a", host_key_digest(KEY_A), local=True)
        self.host_b, _ = record_other_host(self.db, "mac-b", host_key_digest(KEY_B))
        with self.db.write() as conn:
            conn.execute(
                f"INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at) VALUES (?, '{OWNER_ID}', ?, ?, ?)",
                (token_hash(SESSION), now_iso(), now_iso(), to_iso(utcnow() + timedelta(days=1))),
            )
            digest = key_digest(AGENT_KEY)
            conn.execute(
                "INSERT INTO agent_keys (fingerprint, agent_id, digest, scope, created_at) VALUES (?, 'press-lead', ?, 'agent', ?)",
                (fingerprint_of(digest), digest, now_iso()),
            )
            conn.execute(
                "INSERT INTO host_reports (host_id, v, seq, os, arch, doctor_version, herdr_sessions, tailscale_serving, observed_at, received_at, content_sha256)"
                " VALUES (?, 2, 1, 'linux', 'x86_64', '1', '[{\"name\": \"acme\", \"running\": true}]', 0, ?, ?, 'x')",
                (self.host_a, now_iso(), now_iso()),
            )

    def fields(self, **changes: Any) -> dict[str, Any]:
        base = {
            "projectName": "Shop",
            "projectKey": "SHP",
            "projectSlug": "shop",
            "rootFolder": ROOT,
            "leadName": "shop-lead",
            "kind": "claude",
            "model": "claude-opus-5-5",
            "effort": "medium",
            "folder": ROOT,
            "session": "acme",
            "where": "space",
            "accountId": 1,
        }  # fmt: skip  (CL-768: no computer in the body: the lead runs on this install's computer, host A)
        return {**base, **changes}

    def post(self, path: str, body: dict[str, Any], who: str = "owner") -> Any:
        self.client.cookies.clear()
        headers = {"origin": self.origin}
        if who == "owner":
            self.client.cookies.set(SESSION_COOKIE, SESSION)
        elif who == "agent":
            headers["authorization"] = f"Bearer {AGENT_KEY}"
        return self.client.post(path, json=body, headers=headers)

    def not_local(self, host: str, key: str) -> bool:
        """CL-768 3b: the key of a host that is not this install's computer is refused at the choke point."""
        self.client.cookies.clear()
        got = self.client.get(
            f"/api/hosts/{host}/lead-starts", headers={"authorization": f"Bearer {key}"}
        )
        return got.status_code == 403 and got.json()["error"]["code"] == "host_not_local"  # type: ignore[no-any-return]

    def starts(self, host: str, key: str) -> list[dict[str, Any]]:
        self.client.cookies.clear()
        got = self.client.get(
            f"/api/hosts/{host}/lead-starts", headers={"authorization": f"Bearer {key}"}
        )
        assert got.status_code == 200, got.text
        return got.json()["requests"]  # type: ignore[no-any-return]

    def host_post(self, key: str, path: str, body: dict[str, Any]) -> Any:
        self.client.cookies.clear()
        return self.client.post(
            path, json=body, headers={"authorization": f"Bearer {key}", "origin": self.origin}
        )

    def answer(self, host: str, key: str, request: str, word: str = "ok") -> Any:
        return self.host_post(
            key, f"/api/hosts/{host}/lead-starts/{request}/answer", {"answer": word}
        )

    def first_key(self, host: str, key: str, request: str) -> Any:
        return self.host_post(
            key, f"/api/hosts/{host}/lead-starts/{request}/first-key", {"digest": "a" * 64}
        )

    def make(self, **changes: Any) -> tuple[str, str]:
        """A wizard lead (plan, click): its name and its start request's id."""
        fields = self.fields(**changes)
        plan = self.post("/api/leads/plan", fields).json()
        assert plan["problems"] == []
        made = self.post("/api/leads", {**fields, "planDigest": plan["digest"]})
        assert made.status_code == 201, made.text
        return made.json()["lead"], made.json()["request"]["id"]

    def ended(self, request: str) -> tuple[str | None, str | None]:
        row = self.db.query_one(
            "SELECT answer, first_key_until FROM lead_start_requests WHERE id = ?", (request,)
        )
        return row["answer"], row["first_key_until"]

    def made(self, slug: str) -> bool:
        return self.db.query_one("SELECT 1 FROM projects WHERE slug = ?", (slug,)) is not None


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """One app for the module (tests/shared_app.py): before every test its database is put back."""
    yield from shared_app(real_door, monkeypatch)


@pytest.fixture
def world(app: FastAPI) -> Iterator[World]:
    with served(app) as client:
        yield World(client, app.state.chl.settings.public_url)


def test_the_owners_click_makes_the_project_and_its_lead_for_one_computer_and_a_repo_start_waits_for_its_clone(
    world: World,
) -> None:
    plan = world.post("/api/leads/plan", world.fields())
    assert (
        plan.status_code == 200 and plan.json()["problems"] == [] and not world.made("shop")
    )  # the card writes nothing
    assert world.post("/api/leads/plan", world.fields(), "agent").status_code == 403 and world.post(
        "/api/leads/plan", world.fields(), "nobody"
    ).status_code in (401, 403)
    body = {**world.fields(), "planDigest": plan.json()["digest"]}
    assert world.post("/api/leads", body, "agent").status_code == 403  # an agent key never clicks
    stale = world.post("/api/leads", {**body, "planDigest": "0" * 64})
    assert stale.status_code == 409 and not world.made("shop")  # a moved plan writes nothing
    bad = world.post("/api/leads/plan", world.fields(folder="/home/tester/elsewhere"))
    assert bad.status_code == 422 or (
        bad.status_code == 400
    )  # the lead works in the project's root folder
    # CL-768: an old body that still names a computer is refused, never silently taken; a computer that cannot start leads is the plan word no_host
    # (the shared shape of every refused body: 400 validation_error, on the card AND on the click; nothing is made)
    old = world.post("/api/leads/plan", world.fields(hostId=world.host_a))
    assert old.status_code == 400 and old.json()["error"]["code"] == "validation_error"
    old = world.post(
        "/api/leads", {**world.fields(hostId=world.host_a), "planDigest": plan.json()["digest"]}
    )
    assert (
        old.status_code == 400
        and old.json()["error"]["code"] == "validation_error"
        and not world.made("shop")
    )
    with world.db.write() as conn:
        conn.execute("UPDATE hosts SET disabled = 1 WHERE id = ?", (world.host_a,))
    assert world.post("/api/leads/plan", world.fields()).json()["problems"] == ["no_host"]
    with world.db.write() as conn:
        conn.execute("UPDATE hosts SET disabled = 0 WHERE id = ?", (world.host_a,))
    assert world.post("/api/leads/plan", world.fields(session="nothere")).json()["problems"] == [
        "no_session"
    ]
    click = world.post("/api/leads", body)
    assert (
        click.status_code == 201
        and click.json()["lead"] == "shop-lead"
        and click.json()["request"]["state"] == "open"
    )
    # CL-768: a PATCH that still names a folders computer is refused with the same shared 400 (any value, null included)
    world.client.cookies.set(SESSION_COOKIE, SESSION)
    for value in (world.host_a, None):
        patched = world.client.patch(
            "/api/projects/shop",
            json={"revision": 1, "foldersHostId": value},
            headers={"origin": world.origin},
        )
        assert (patched.status_code, patched.json()["error"]["code"]) == (
            400,
            "validation_error",
        ), patched.text
    world.client.cookies.clear()
    row = world.db.query_one(
        "SELECT root_folder, folders_host_id, folders_bound_by, lead_id FROM projects WHERE slug = 'shop'"
    )
    assert (
        row["root_folder"],
        row["folders_host_id"],
        row["folders_bound_by"],
        row["lead_id"],
    ) == (
        ROOT,
        None,
        None,
        "shop-lead",
    )  # CL-768: nobody chooses a computer for the folders any more
    assert (
        world.db.query_one("SELECT cwd, placement FROM agent_lanes WHERE agent_id = 'shop-lead'")[
            "placement"
        ]
        == "space"
    )
    assert (
        world.db.query_one("SELECT COUNT(*) AS n FROM agent_keys WHERE agent_id = 'shop-lead'")["n"]
        == 0
    )  # the server holds no key
    # ONLY this install's computer (A) is handed the start, with the root the server vouches for; another recorded host nothing
    assert world.not_local(world.host_b, KEY_B)
    [item] = world.starts(world.host_a, KEY_A)
    assert (
        item["agent"] == "shop-lead"
        and item["lane"]["projectRoot"] == ROOT
        and item["firstKey"] is True
    )
    # a repo project: the start is HELD (neither claimed nor expired) until the clone is reported
    repo = world.fields(
        projectName="Site",
        projectKey="SIT",
        projectSlug="site",
        leadName="site-lead",
        rootFolder=ROOT + "2",
        folder=ROOT + "2",
        startFrom={"repo": "acme/site", "branch": "main"},
    )
    plan2 = world.post("/api/leads/plan", repo).json()
    assert (
        plan2["problems"] == []
        and world.post("/api/leads", {**repo, "planDigest": plan2["digest"]}).status_code == 201
    )
    assert [r["agent"] for r in world.starts(world.host_a, KEY_A)] == [
        "shop-lead"
    ]  # the repo lead is not handed out
    world.client.cookies.clear()
    waiting = world.client.get(
        "/api/agents/site-lead/start-request", cookies={SESSION_COOKIE: SESSION}
    ).json()["request"]
    assert waiting["state"] == "open" and waiting["held"] == "clone"
    with world.db.write() as conn:  # a held request does not expire however long it waits
        conn.execute(
            "UPDATE lead_start_requests SET requested_at = '2000-01-01T00:00:00Z' WHERE agent_id = 'site-lead'"
        )
    project_starts.report(
        world.db,
        None,
        "site",
        actor_id=OWNER_ID,
        word="cloned",
        branch="main",
        head="0123456789ab",
        owner_user_id=OWNER_ID,
    )
    released = next(r for r in world.starts(world.host_a, KEY_A) if r["agent"] == "site-lead")
    assert released["lane"]["projectRoot"] == ROOT + "2"


def test_a_lead_without_a_project_still_starts_from_the_team_page_and_a_server_on_files_authority_is_refused_before_anything_is_made(
    world: World,
) -> None:
    # the Team page's Start for an EXISTING lead needs no project (nine enabled leads have none): the request opens and this install's computer takes it
    asked = world.post("/api/agents/layout-lead/start-request", {})
    assert (
        asked.status_code == 202
        and asked.json()["request"]["state"] == "open"
        and asked.json()["request"].get("held") is None
    )
    assert world.not_local(world.host_b, KEY_B)  # CL-768: another recorded host is handed nothing
    assert "layout-lead" in [r["agent"] for r in world.starts(world.host_a, KEY_A)]
    with world.db.write() as conn:
        conn.execute("UPDATE meta SET value = 'files' WHERE key = 'lanes_authority'")
    plan = world.post("/api/leads/plan", world.fields())
    assert plan.json()["problems"] == ["files_authority"]
    click = world.post("/api/leads", {**world.fields(), "planDigest": plan.json()["digest"]})
    assert (
        click.status_code == 409
        and click.json()["error"]["detail"]["reason"] == "files_authority"
        and not world.made("shop")
    )


def test_what_the_owner_approved_is_compared_with_the_current_rows_at_every_step_and_a_difference_voids_the_request(
    world: World,
) -> None:
    # CL-768: the old folders-computer column is not read any more: rewriting it AFTER the claim voids nothing, and this
    # install's computer (A) registers the first key and answers; another recorded host (B) is never handed it
    lead, request = world.make()
    assert [r["agent"] for r in world.starts(world.host_a, KEY_A)] == [lead]  # A claims it
    with world.db.write() as conn:
        conn.execute("UPDATE projects SET folders_host_id = ? WHERE slug = 'shop'", (world.host_b,))
    assert world.not_local(world.host_b, KEY_B)
    assert (
        world.first_key(world.host_b, KEY_B, request).status_code == 403
    )  # B's key opens nothing (3b)
    own = world.host_post(  # a digest of its own: the later rows register "a" * 64
        KEY_A, f"/api/hosts/{world.host_a}/lead-starts/{request}/first-key", {"digest": "c" * 64}
    )
    assert own.status_code in (200, 201, 204), own.text
    assert (
        world.answer(world.host_a, KEY_A, request).status_code in (200, 204)
        and world.ended(request)[0] == "ok"
    )
    # P1: the project is archived (or a second live project appears) BEFORE any claim: no computer falls back to "any host", the first-key door never opens
    lead2, request2 = world.make(
        projectName="Two",
        projectKey="TWO",
        projectSlug="two",
        leadName="two-lead",
        rootFolder=ROOT + "x",
        folder=ROOT + "x",
    )
    with world.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = ? WHERE slug = 'two'", (now_iso(),))
    assert world.not_local(world.host_b, KEY_B) and lead2 not in [
        r["agent"] for r in world.starts(world.host_a, KEY_A)
    ]
    assert world.ended(request2) == ("not_your_team", None) and world.first_key(
        world.host_b, KEY_B, request2
    ).status_code in (403, 404, 409)
    lead3, request3 = world.make(
        projectName="Three",
        projectKey="THR",
        projectSlug="three",
        leadName="three-lead",
        rootFolder=ROOT + "y",
        folder=ROOT + "y",
    )
    with world.db.write() as conn:
        conn.execute(
            "UPDATE projects SET lead_id = ? WHERE slug = 'acme-reach'", (lead3,)
        )  # a second live project of the same lead
    assert (
        lead3 not in [r["agent"] for r in world.starts(world.host_a, KEY_A)]
        and world.ended(request3)[0] == "not_your_team"
    )
    # P2: a lane value changes while the start is HELD (a repo project): after the clone nothing is handed out, the request is void
    repo = {
        "projectName": "Site",
        "projectKey": "SIT",
        "projectSlug": "site",
        "leadName": "site-lead",
        "rootFolder": ROOT + "2",
        "folder": ROOT + "2",
        "startFrom": {"repo": "acme/site", "branch": "main"},
    }
    lead4, request4 = world.make(**repo)
    with world.db.write() as conn:
        conn.execute(
            "UPDATE agent_lanes SET desired_model = 'claude-sonnet-5-5' WHERE agent_id = ?",
            (lead4,),
        )
    project_starts.report(
        world.db,
        None,
        "site",
        actor_id=OWNER_ID,
        word="cloned",
        branch="main",
        head="0123456789ab",
        owner_user_id=OWNER_ID,
    )
    assert lead4 not in [r["agent"] for r in world.starts(world.host_a, KEY_A)] and world.ended(
        request4
    ) == ("no_lane", None)
    # P2: ... and between the claim and the answer
    lead5, request5 = world.make(
        projectName="Five",
        projectKey="FIV",
        projectSlug="five",
        leadName="five-lead",
        rootFolder=ROOT + "5",
        folder=ROOT + "5",
    )
    assert lead5 in [r["agent"] for r in world.starts(world.host_a, KEY_A)]
    with world.db.write() as conn:
        conn.execute(
            "UPDATE agent_lanes SET cwd = ? WHERE agent_id = ?",
            ("/home/tester/work/elsewhere", lead5),
        )
    assert (
        world.answer(world.host_a, KEY_A, request5).status_code == 409
        and world.ended(request5)[0] == "no_lane"
    )
    # an unchanged request still works end to end: the host reads it, registers the first key, answers
    lead6, request6 = world.make(
        projectName="Six",
        projectKey="SIX",
        projectSlug="six",
        leadName="six-lead",
        rootFolder=ROOT + "6",
        folder=ROOT + "6",
    )
    assert lead6 in [r["agent"] for r in world.starts(world.host_a, KEY_A)]
    assert world.first_key(world.host_a, KEY_A, request6).status_code in (200, 201, 204)
    assert (
        world.answer(world.host_a, KEY_A, request6).status_code in (200, 204)
        and world.ended(request6)[0] == "ok"
    )


def test_the_team_pages_start_of_an_existing_lead_is_claimed_by_this_computer_whatever_the_old_binding_says(
    world: World,
) -> None:
    """CL-768 (one device): the start goes to this install's computer (A) even when the old folders-computer column names
    another recorded host (B), and rewriting that column after the claim changes nothing: A answers, B is handed nothing."""
    with world.db.write() as conn:
        conn.execute(
            "UPDATE projects SET folders_host_id = ? WHERE slug = 'acme-press'", (world.host_b,)
        )
    assert world.post("/api/agents/press-lead/start-request", {}).status_code == 202
    assert world.not_local(world.host_b, KEY_B)
    [item] = [r for r in world.starts(world.host_a, KEY_A) if r["agent"] == "press-lead"]
    with world.db.write() as conn:
        conn.execute(
            "UPDATE projects SET folders_host_id = ? WHERE slug = 'acme-press'", (world.host_a,)
        )
    assert world.answer(world.host_a, KEY_A, item["id"]).status_code in (200, 204)
    assert world.answer(world.host_b, KEY_B, item["id"]).status_code == 403  # host_not_local (3b)


def test_repointing_the_approved_account_or_switching_the_programs_kind_voids_the_request(
    world: World,
) -> None:
    # the approval holds the RESOLVED account folder (what the card's digest covered): repoint the account after the click and nothing is handed out
    lead, request = world.make()
    with world.db.write() as conn:
        conn.execute(
            "UPDATE claude_accounts SET config_dir = '/home/tester/.other-account' WHERE id = 1"
        )
    assert world.starts(world.host_a, KEY_A) == [] and world.ended(request) == ("no_lane", None)
    assert world.first_key(world.host_a, KEY_A, request).status_code in (404, 409)
    # the approval holds the lane's program KIND: switching it voids the request, even after the claim (the answer then writes nothing)
    with world.db.write() as conn:
        conn.execute("UPDATE claude_accounts SET config_dir = NULL WHERE id = 1")
    lead2, request2 = world.make(
        projectName="Two",
        projectKey="TWO",
        projectSlug="two",
        leadName="two-lead",
        rootFolder=ROOT + "x",
        folder=ROOT + "x",
    )
    assert lead2 in [r["agent"] for r in world.starts(world.host_a, KEY_A)]
    with world.db.write() as conn:
        conn.execute(
            "UPDATE agent_lanes SET kind = 'codex' WHERE agent_id = ?",
            (lead2,),
        )
    assert world.answer(world.host_a, KEY_A, request2).status_code == 409 and world.ended(
        request2
    ) == ("no_lane", None)
    assert (
        world.db.query_one("SELECT pane FROM agent_lanes WHERE agent_id = ?", (lead2,))["pane"]
        is None
    )
    # an approval that lacks ANY value (a key missing, an empty object, not an object) approves nothing: void, like a drift
    for n, broken in enumerate(
        (
            "json_remove(approved, '$.kind')",
            "json_remove(approved, '$.account_dir')",
            "json_remove(approved, '$.project')",
            "'{}'",
            "'[]'",
        )
    ):
        lead3, request3 = world.make(
            projectName=f"Gap {n}",
            projectKey=f"GP{n}",
            projectSlug=f"gap-{n}",
            leadName=f"gap-lead-{n}",
            rootFolder=f"{ROOT}g{n}",
            folder=f"{ROOT}g{n}",
        )
        with world.db.write() as conn:
            conn.execute(
                f"UPDATE lead_start_requests SET approved = {broken} WHERE id = ?", (request3,)
            )  # noqa: S608 - fixed test text
        assert lead3 not in [r["agent"] for r in world.starts(world.host_a, KEY_A)] and world.ended(
            request3
        ) == ("not_your_team", None)


def test_the_owners_new_project_gets_its_lead_without_a_question_to_the_roles(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the owner can use this road; `test_acts_without_a_role` has the other three."""
    roles = Roles(monkeypatch)
    roles.on()
    lead, _ = world.make()
    assert roles.asked == []
    row = world.db.query_one("SELECT lead_id FROM projects WHERE slug = 'shop'")
    assert row["lead_id"] == lead == "shop-lead"
