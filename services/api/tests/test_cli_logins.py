"""CL-246 + CL-269 slice 1: the owner's terminal login. Its isolation (a login opens its own
routes and NOTHING else), the code contract and the lifecycle (nothing renews it)."""

import json
import re
import secrets
import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from crewhub_loops.api.security import iter_api_routes, pairing_routes
from crewhub_loops.auth import cli_logins as cl
from crewhub_loops.db.connection import Database
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from owner_id import OWNER_ID
from shared_app import as_built, served, shared_app

REPO_CONFIG = Path(__file__).resolve().parents[3] / "config"  # imported by test_remotes_removed.py
OWNER = OWNER_ID
SESSION = "s" * 64


def world(db: Database, *, session: str = SESSION, days: float = 30) -> None:
    """The owner (a seeded admin) with one web session."""
    with db.write() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO sessions (token_hash, user_id, created_at, last_seen_at,"
            " expires_at) VALUES (?, ?, ?, ?, ?)",
            (session, OWNER, now_iso(), now_iso(), to_iso(utcnow() + timedelta(days=days))),
        )


def login(db: Database, label: str = "laptop zsh") -> tuple[str, str]:
    service = cl.CliLogins(db)
    _, code, _ = service.create_code(OWNER, SESSION, OWNER)
    login_id, token, _ = service.redeem(code, label, OWNER)
    return login_id, token


@pytest.fixture
def app(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """One app for the module (tests/shared_app.py): before every test its database and what a test may leave on it are put back."""
    yield from shared_app(real_door, monkeypatch)


def _closed_pairs(app: FastAPI, methods: set[str]) -> list[tuple[str, str]]:
    allowed = set(pairing_routes())
    return [
        (method, re.sub(r"\{[^}]+\}", "x", route.path))
        for route in iter_api_routes(app)
        for method in sorted((route.methods & methods) - {"HEAD", "OPTIONS"})
        if (method, route.path) not in allowed
    ]


def test_a_login_reaches_its_own_route_and_the_app_is_walked_whole_by_the_tests_below(
    app: FastAPI,
) -> None:
    with served(app) as http:
        db = app.state.chl.db
        world(db)
        _, token = login(db)
        header = {"authorization": f"Bearer {token}"}
        garbage = {"authorization": "Bearer chp_" + "x" * 43}
        me = http.get("/api/cli-logins/me", headers=header)
        assert me.status_code == 200 and me.json()["label"] == "laptop zsh"
        assert http.get("/api/cli-logins/me", headers=garbage).status_code == 401
        groups = ({"GET"}, {"POST"}, {"PUT", "PATCH", "DELETE"})
        assert (
            sum(len(_closed_pairs(app, g)) for g in groups) > 150
        )  # the whole app, public routes and host routes included
        for path in ("/", "/nowhere", "/assets/x.js", "/API/health", "//api/agents"):
            assert http.get(path, headers=header).status_code == 403, (
                path
            )  # not even a non-API road
        assert http.get("/api/cli-logins/me/", headers=header).status_code == 403  # exact path only
        with pytest.raises(WebSocketDisconnect):
            with http.websocket_connect("/api/events/stream", headers=header):
                pass
        # a login is not a session: with a cookie as well it is ambiguous, never merged
        http.cookies.set("chl_session", "abc")
        assert http.get("/api/cli-logins/me", headers=header).status_code == 400


@pytest.mark.parametrize("methods", [("GET",), ("POST",), ("PUT", "PATCH", "DELETE")])
@pytest.mark.parametrize("kind", ["a valid login", "a dead one"])
def test_a_login_opens_its_own_routes_and_nothing_else_on_every_road(
    app: FastAPI, methods: tuple[str, ...], kind: str
) -> None:
    """CL-466: the walk of every route, one test per method group and per kind of token (the whole walk was 160 ms): a valid login and a dead one get the same answer."""
    with served(app) as http:
        db = app.state.chl.db
        world(db)
        _, token = login(db)
        headers = {
            "authorization": f"Bearer {token}"
            if kind == "a valid login"
            else "Bearer chp_" + "x" * 43
        }
        for method, path in _closed_pairs(app, set(methods)):
            got = http.request(method, path, headers=headers, json={} if method != "GET" else None)
            assert got.status_code == 403, (method, path, got.status_code)
            assert got.json()["error"]["code"] == "pairing_not_allowed", (method, path)


def test_the_code_contract_burns_after_five_wrong_tries_and_answers_one_sentence(
    app: FastAPI,
) -> None:
    with served(app):
        db = app.state.chl.db
        world(db)
        service = cl.CliLogins(db)
        _, code, _ = service.create_code(OWNER, SESSION, OWNER)
        challenge = code[:4]
        wrong = challenge + "-AAAA-AAAA"
        answers = set()
        for _ in range(5):
            with pytest.raises(cl.ApiError) as bad:
                service.redeem(wrong, "laptop", OWNER)
            answers.add(bad.value.message)
        with pytest.raises(cl.ApiError) as burnt:  # the right code too: five wrong tries burnt it
            service.redeem(code, "laptop", OWNER)
        with pytest.raises(cl.ApiError) as nothing:  # no such challenge
            service.redeem("ZZZZ-AAAA-AAAA", "laptop", OWNER)
        assert answers == {burnt.value.message, nothing.value.message, cl.GENERIC}
        # a good code: lower case, dashes and spaces do not matter; it works once; the loser fails
        _, fresh, _ = service.create_code(OWNER, SESSION, OWNER)
        typed = " ".join(fresh.lower().split("-"))
        _, token, _ = service.redeem(typed, "laptop", OWNER)
        assert token.startswith("chp_") and len(token) == 47
        with pytest.raises(cl.ApiError):
            service.redeem(fresh, "other", OWNER)
        stored = db.query_one("SELECT digest FROM cli_logins")["digest"]
        assert token not in stored and len(stored) == 64  # the token is kept as a digest only
        # open codes are capped (3), and creating is paced (5 a minute)
        extra = [service.create_code(OWNER, SESSION, OWNER) for _ in range(3)]
        assert len(extra) == 3
        with pytest.raises(cl.ApiError) as many:
            service.create_code(OWNER, SESSION, OWNER)
        assert many.value.code == "too_many_codes"
        # the global budget: 30 failures in ten minutes close the door for everybody
        with db.write() as conn:
            conn.execute(
                "INSERT INTO cli_login_failures (bucket, n) VALUES (?, 30)"
                " ON CONFLICT(bucket) DO UPDATE SET n = 30",
                (to_iso(utcnow())[:16],),
            )
        with pytest.raises(cl.ApiError) as spent:  # a WRONG code is told to wait ...
            service.redeem("ZZZZ-AAAA-AAAA", "laptop", OWNER)
        assert spent.value.status == 429
        # ... but the owner's CORRECT code still goes through: nobody can lock the owner out
        _, still, _ = service.redeem(extra[0][1], "laptop", OWNER)
        assert still.startswith("chp_")
        # a code that lapsed is gone, and a session that is gone cannot make or redeem one
        with db.write() as conn:
            conn.execute("UPDATE cli_login_codes SET expires_at = '2000-01-01T00:00:00.000Z'")
            conn.execute("DELETE FROM cli_login_failures")
        with pytest.raises(cl.ApiError):
            service.redeem(extra[1][1], "laptop", OWNER)
        with pytest.raises(cl.ApiError) as nosession:
            service.create_code(OWNER, "no-such-session", OWNER)
        assert nosession.value.status == 403


def test_a_request_goes_on_when_the_last_use_of_a_login_cannot_be_written() -> None:
    class Full:
        def write(self) -> None:
            raise sqlite3.OperationalError("database or disk is full")

    service = cl.CliLogins(Full())  # type: ignore[arg-type]
    service.touch(cl.LoginIdentity("lg_1", OWNER, SESSION, "laptop", "fp", "9999", None))


def test_nothing_renews_a_login_and_it_ends_with_its_session_or_its_owner(app: FastAPI) -> None:
    with served(app):
        db = app.state.chl.db
        world(db)
        service = cl.CliLogins(db)
        login_id, token = login(db)
        row = db.query_one("SELECT * FROM cli_logins WHERE id = ?", (login_id,))
        ends = to_iso(utcnow() + timedelta(minutes=61))
        assert row["expires_at"] < ends and row["expires_at"] > to_iso(
            utcnow() + timedelta(minutes=58)
        )
        session_before = dict(
            db.query_one("SELECT * FROM sessions WHERE token_hash = ?", (SESSION,))
        )
        assert service.lookup(token, OWNER) is not None
        service.touch(service.lookup(token, OWNER))  # type: ignore[arg-type]
        assert (
            dict(db.query_one("SELECT * FROM sessions WHERE token_hash = ?", (SESSION,)))
            == session_before
        )
        same = db.query_one(
            "SELECT expires_at, last_used_at FROM cli_logins WHERE id = ?", (login_id,)
        )
        assert same["expires_at"] == row["expires_at"] and same["last_used_at"] is not None
        for column, value in (
            ("expires_at", "2099-01-01T00:00:00.000Z"),
            ("session_id", "x"),
            ("user_id", "x"),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="never changes"):
                with db.write() as conn:
                    conn.execute(
                        f"UPDATE cli_logins SET {column} = ? WHERE id = ?", (value, login_id)
                    )  # noqa: S608
        with pytest.raises(sqlite3.IntegrityError, match="evidence"):
            with db.write() as conn:
                conn.execute("DELETE FROM cli_logins")
        # a login never outlives the session that issued it
        short = "t" * 64
        world(db, session=short, days=0.0001)
        with db.write() as conn:
            conn.execute(
                "UPDATE sessions SET expires_at = ? WHERE token_hash = ?",
                (to_iso(utcnow() + timedelta(minutes=5)), short),
            )
        _, code, _ = service.create_code(OWNER, short, OWNER)
        _, _, ends_at = service.redeem(code, "short", OWNER)
        assert ends_at <= to_iso(utcnow() + timedelta(minutes=5, seconds=1))
        # logout of the issuing session ends the login on the next call, and says so in the audit
        with db.write() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (SESSION,))
        assert service.lookup(token, OWNER) is None
        ended = db.query_one("SELECT revoked_at FROM cli_logins WHERE id = ?", (login_id,))
        assert ended["revoked_at"] is not None
        assert db.query_one("SELECT 1 FROM audit_entries WHERE action = 'cli_login.ended'")
        # a demotion ends every login and burns every code for good: restoring the role revives nothing
        world(db)
        second_id, second = login(db)
        _, spare, _ = service.create_code(OWNER, SESSION, OWNER)
        with db.write() as conn:
            conn.execute("UPDATE users SET role = 'member' WHERE principal_id = ?", (OWNER,))
            conn.execute("UPDATE users SET role = 'admin' WHERE principal_id = ?", (OWNER,))
        assert service.lookup(second, OWNER) is None
        with pytest.raises(cl.ApiError):
            service.redeem(spare, "late", OWNER)
        # revoke is final; revoke-all ends the rest
        _, third = login(db)
        assert service.revoke_all(OWNER) == 1 and service.lookup(third, OWNER) is None
        assert service.revoke(OWNER, second_id) is False


# -- slice 2: owner requests (the engine, with project.lead as its first operation) -----------------

RAW = "owner-browser-session-cookie-value"


def owner_browser(http: TestClient, db: Database) -> dict[str, str]:
    """The owner's own browser: a real session row for the cookie, and the trusted Origin."""
    from crewhub_loops.auth.service import token_hash

    world(db, session=token_hash(RAW))
    http.cookies.set("chl_session", RAW)
    return {"origin": http.app.state.chl.settings.public_url}  # type: ignore[attr-defined]


def project_and_new_lead(db: Database) -> tuple[str, int, str, str]:
    project = db.query_one(
        "SELECT slug, revision, lead_id FROM projects WHERE slug = 'crewhub-loops'"
    )
    other = db.query_one(
        "SELECT principal_id FROM agents WHERE role = 'lead' AND disabled = 0 AND principal_id != ?"
        " ORDER BY principal_id LIMIT 1",
        (project["lead_id"],),
    )
    return project["slug"], project["revision"], project["lead_id"], other["principal_id"]


def audit_has(db: Database, action: str) -> bool:
    return db.query_one("SELECT 1 FROM audit_entries WHERE action = ?", (action,)) is not None


def test_a_request_is_approved_by_the_owner_and_executed_once_by_its_own_login(
    app: FastAPI,
) -> None:
    from crewhub_loops.auth.service import token_hash

    with served(app) as http:
        db = app.state.chl.db
        origin = owner_browser(http, db)
        service = cl.CliLogins(db)
        _, code, _ = service.create_code(OWNER, token_hash(RAW), OWNER)
        login_id, token, _ = service.redeem(code, "work laptop", OWNER)
        _, code2, _ = service.create_code(OWNER, token_hash(RAW), OWNER)
        _, other_token, _ = service.redeem(code2, "second terminal", OWNER)
        mine = {"authorization": f"Bearer {token}"}
        theirs = {"authorization": f"Bearer {other_token}"}
        slug, revision, old_lead, new_lead = project_and_new_lead(db)
        body = {
            "operation": "project.lead",
            "payload": {"slug": slug, "revision": revision, "leadId": new_lead},
        }
        # the cookie belongs to the browser, never to the terminal: the terminal sends none
        http.cookies.clear()
        made = http.post("/api/owner-requests", json=body, headers=mine)
        assert made.status_code == 201, made.text
        request = made.json()["request"]
        rid = request["id"]
        assert request["state"] == "pending"
        card = request["card"]
        assert (
            card["terminal"]["labelUnverified"] is True and card["terminal"]["loginId"] == login_id
        )
        assert card["before"] == {"lead": old_lead} and card["after"] == {"lead": new_lead}
        assert {f["name"] for f in card["fields"]} == {"project", "revision", "new lead"}
        # only its own login sees it, and nothing runs before the owner approves
        assert http.get(f"/api/owner-requests/{rid}", headers=theirs).status_code == 404
        assert http.post(f"/api/owner-requests/{rid}/execute", headers=theirs).status_code == 404
        early = http.post(f"/api/owner-requests/{rid}/execute", headers=mine)
        assert early.status_code == 409 and early.json()["error"]["code"] == "not_approved"
        # the owner, in the browser: the card waits; the click needs a PRESENT trusted Origin
        http.cookies.set("chl_session", RAW)
        assert [r["id"] for r in http.get("/api/owner-requests/pending").json()["requests"]] == [
            rid
        ]
        no_origin = http.post(f"/api/owner-requests/{rid}/approve")
        assert (
            no_origin.status_code == 403 and no_origin.json()["error"]["code"] == "origin_required"
        )
        assert http.post(f"/api/owner-requests/{rid}/approve", headers=origin).status_code == 200
        http.cookies.clear()
        # the login executes, with no body; the project changes; replay is refused
        done = http.post(f"/api/owner-requests/{rid}/execute", headers=mine)
        assert done.status_code == 200, done.text
        assert done.json()["result"] == {"project": slug, "revision": revision + 1}
        project = db.query_one("SELECT lead_id, revision FROM projects WHERE slug = ?", (slug,))
        assert (project["lead_id"], project["revision"]) == (new_lead, revision + 1)
        again = http.post(f"/api/owner-requests/{rid}/execute", headers=mine)
        assert again.status_code == 409 and again.json()["error"]["code"] == "request_used"
        # every audit row of the change names the approval it rests on
        rows = db.query("SELECT action, evidence FROM audit_entries")
        mine_rows = [r for r in rows if rid in r["evidence"]]
        assert {"owner_request.submitted", "owner_request.approved", "owner_request.executed"} <= {
            r["action"] for r in mine_rows
        }
        assert all(login_id in r["evidence"] for r in mine_rows)


def test_a_stale_request_a_failing_write_and_a_dead_session_change_nothing(app: FastAPI) -> None:
    from crewhub_loops.auth.service import token_hash
    from crewhub_loops.domain import owner_requests as engine

    with served(app) as http:
        db = app.state.chl.db
        world(db, session=token_hash(RAW))
        service = cl.CliLogins(db)
        _, code, _ = service.create_code(OWNER, token_hash(RAW), OWNER)
        login_id, token, _ = service.redeem(code, "work laptop", OWNER)
        owner = engine.Principal(
            id=OWNER, kind="user", display_name="n", via="session", role="admin"
        )
        who = engine.Principal(id=login_id, kind="pairing", display_name="work laptop", via="key")
        slug, revision, old_lead, new_lead = project_and_new_lead(db)
        payload = {"slug": slug, "revision": revision, "leadId": new_lead}

        def approved() -> str:
            row = engine.submit(db, None, who, "project.lead", payload, OWNER)
            engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
            return str(row["id"])

        def state(rid: str) -> str:
            return str(
                db.query_one("SELECT state FROM owner_requests WHERE id = ?", (rid,))["state"]
            )

        def lead() -> str:
            return str(
                db.query_one("SELECT lead_id FROM projects WHERE slug = ?", (slug,))["lead_id"]
            )

        # the world moved on after the approval: stale, nothing changes, the request ends
        stale = approved()
        with db.write() as conn:
            conn.execute("UPDATE projects SET revision = revision + 1 WHERE slug = ?", (slug,))
        with pytest.raises(engine.ApiError) as late:
            engine.execute(db, None, who, stale, OWNER)
        assert (
            late.value.code == "request_stale" and state(stale) == "expired" and lead() == old_lead
        )
        # a refused write rolls the whole thing back: still approved, not consumed, no executed row
        payload["revision"] = revision + 1
        broken = approved()
        with db.write() as conn:
            conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = ?", (new_lead,))
        with pytest.raises(engine.ApiError):
            engine.execute(db, None, who, broken, OWNER)
        assert state(broken) == "approved" and lead() == old_lead
        assert not audit_has(db, "owner_request.executed")
        with db.write() as conn:
            conn.execute("UPDATE agents SET disabled = 0 WHERE principal_id = ?", (new_lead,))
        # R2: the web session that issued the code is gone: execute fails and changes nothing
        with db.write() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(RAW),))
        gone = http.post(
            f"/api/owner-requests/{broken}/execute", headers={"authorization": f"Bearer {token}"}
        )
        assert gone.status_code == 401 and gone.json()["error"]["code"] == "login_ended"
        assert (
            state(broken) == "expired" and lead() == old_lead
        )  # the login ended, its request with it


def test_the_engine_limits_what_waits_and_refuses_what_it_does_not_know(app: FastAPI) -> None:
    from crewhub_loops.auth.service import token_hash

    with served(app) as http:
        db = app.state.chl.db
        world(db, session=token_hash(RAW))
        service = cl.CliLogins(db)
        _, code, _ = service.create_code(OWNER, token_hash(RAW), OWNER)
        _, token, _ = service.redeem(code, "work laptop", OWNER)
        header = {"authorization": f"Bearer {token}"}
        slug, revision, _, new_lead = project_and_new_lead(db)
        good = {"slug": slug, "revision": revision, "leadId": new_lead}
        for payload in (
            {**good, "extra": 1},  # unknown field: fail closed
            {"slug": slug, "revision": revision},  # missing leadId
            {**good, "revision": revision + 5},  # not what the project is at
            {**good, "leadId": "no-such-agent"},
        ):
            got = http.post(
                "/api/owner-requests",
                json={"operation": "project.lead", "payload": payload},
                headers=header,
            )
            assert got.status_code in (400, 404, 409), (payload, got.status_code)
        unsupported = http.post(
            "/api/owner-requests", json={"operation": "lead.new", "payload": {}}, headers=header
        )
        assert unsupported.status_code == 400  # lead.new takes its own payload, not an empty one
        assert unsupported.json()["error"]["code"] == "validation_error"
        body = {"operation": "project.lead", "payload": good}
        for _ in range(10):
            assert http.post("/api/owner-requests", json=body, headers=header).status_code == 201
        full = http.post("/api/owner-requests", json=body, headers=header)
        assert full.status_code == 429 and full.json()["error"]["code"] == "too_many_requests"
        # the cap per OWNER (20) holds across logins: a second login fills its ten, a third is turned away
        extra_headers = []
        for _ in range(2):
            _, more, _ = service.redeem(
                service.create_code(OWNER, token_hash(RAW), OWNER)[1], "t", OWNER
            )
            extra_headers.append({"authorization": f"Bearer {more}"})
        for _ in range(10):
            assert (
                http.post("/api/owner-requests", json=body, headers=extra_headers[0]).status_code
                == 201
            )
        owner_full = http.post("/api/owner-requests", json=body, headers=extra_headers[1])
        assert (
            owner_full.status_code == 429
            and owner_full.json()["error"]["code"] == "too_many_requests"
        )
        # the project context a login needs, and nothing it did not ask for
        ctx = http.get(f"/api/owner-requests/context/project?slug={slug}", headers=header).json()
        assert (
            ctx["revision"] == revision
            and ctx["slug"] == slug
            and set(ctx) == {"slug", "revision", "leadId", "archived"}
        )


# -- slice 3: the other four operations, the pane continuation, logout, the gates -----------------


def make_login(db: Database) -> tuple[str, str, "engine.Principal"]:  # noqa: F821
    from crewhub_loops.auth.service import token_hash
    from crewhub_loops.domain import owner_requests as engine

    world(db, session=token_hash(RAW))
    service = cl.CliLogins(db)
    _, code, _ = service.create_code(OWNER, token_hash(RAW), OWNER)
    login_id, token, _ = service.redeem(code, "work laptop", OWNER)
    who = engine.Principal(id=login_id, kind="pairing", display_name="work laptop", via="key")
    return login_id, token, who


def run(db: Database, who: object, operation: str, payload: dict) -> dict:
    """Submit, let the owner approve, execute: the three steps of every operation."""
    from crewhub_loops.domain import owner_requests as engine

    owner = engine.Principal(id=OWNER, kind="user", display_name="n", via="session", role="admin")
    row = engine.submit(db, None, who, operation, payload, OWNER)  # type: ignore[arg-type]
    engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
    return {"id": row["id"], "card": row["card"], **engine.execute(db, None, who, row["id"], OWNER)}  # type: ignore[arg-type]


def new_key() -> str:
    from crewhub_loops.auth.agents import key_digest

    return key_digest("chl_" + secrets.token_urlsafe(32))


def test_lead_new_makes_the_agent_its_key_and_its_lane_together_and_the_pane_once(
    app: FastAPI,
) -> None:
    from crewhub_loops.domain import owner_requests as engine

    with served(app) as http:
        db = app.state.chl.db
        _, token, who = make_login(db)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
        digest = new_key()
        payload = {
            "name": "cpl", "session": "default", "kind": "claude", "model": "opus",
            "effort": "medium", "cwd": "/home/tester/Work/cpl", "where": "tab", "accountId": 1, "keyDigest": digest,
        }  # fmt: skip
        for bad in ({**payload, "name": "postman"}, {**payload, "name": "loop-lead"}):
            owner_req = engine.submit  # a reserved or taken name is refused at submit, no card
            with pytest.raises(engine.ApiError):
                owner_req(db, None, who, "lead.new", bad, OWNER)
        done = run(db, who, "lead.new", payload)
        card = done["card"]
        assert card["panePending"] is True and any(
            "whoever holds the key" in w for w in card["warnings"]
        )
        assert done["result"] if "result" in done else True
        agent = db.query_one("SELECT role, herdr_session FROM agents WHERE principal_id = 'cpl'")
        assert (agent["role"], agent["herdr_session"]) == ("lead", "default")
        key = db.query_one("SELECT digest, scope FROM agent_keys WHERE agent_id = 'cpl'")
        assert (key["digest"], key["scope"]) == (digest, "agent")
        lane = db.query_one(
            "SELECT pane, placement, desired_model FROM agent_lanes WHERE agent_id = 'cpl'"
        )
        assert (lane["pane"], lane["placement"], lane["desired_model"]) == (None, "tab", "opus")
        # the same name again: the world changed (it exists), refused
        with pytest.raises(engine.ApiError):
            engine.submit(db, None, who, "lead.new", payload, OWNER)
        # the pane is recorded ONCE by the same login; a bad pane or a replay changes nothing
        header = {"authorization": f"Bearer {token}"}
        rid = done["id"]
        assert (
            http.post(
                f"/api/owner-requests/{rid}/pane", json={"pane": "bad pane!"}, headers=header
            ).status_code
            == 400
        )
        ok = http.post(f"/api/owner-requests/{rid}/pane", json={"pane": "w1:p2"}, headers=header)
        assert ok.status_code == 200 and ok.json()["pane"] == "w1:p2"
        assert (
            db.query_one("SELECT pane, workspace FROM agent_lanes WHERE agent_id = 'cpl'")[
                "workspace"
            ]
            == "w1"
        )
        again = http.post(f"/api/owner-requests/{rid}/pane", json={"pane": "w1:p3"}, headers=header)
        assert again.status_code == 409
        # the context a login may read says what it needs and no more
        ctx = http.get("/api/owner-requests/context/agent?name=cpl", headers=header).json()
        assert ctx["plain"] is True and ctx["everKeyed"] is True and ctx["lane"]["pane"] == "w1:p2"
        other = http.get("/api/owner-requests/context/agent?name=postman", headers=header).json()
        assert other == {
            "name": "postman",
            "exists": True,
            "role": "router",
            "plain": False,
            "everKeyed": None,  # unknown, not invented
            "laneExists": False,
            "agentStamp": None,
            "lane": None,
        }
        # an edit of the lane by anyone else voids a pane permission that was still open
        second = run(db, who, "lead.new", {**payload, "name": "cpl2", "keyDigest": new_key()})
        with db.write() as conn:
            conn.execute("UPDATE agent_lanes SET revision = revision + 1 WHERE agent_id = 'cpl2'")
        voided = http.post(
            f"/api/owner-requests/{second['id']}/pane", json={"pane": "w1:p9"}, headers=header
        )
        assert voided.status_code == 409 and voided.json()["error"]["code"] == "request_stale"


def test_key_lane_and_removal_are_bound_to_the_agent_and_lane_the_owner_saw(app: FastAPI) -> None:
    from crewhub_loops.domain import owner_requests as engine
    from crewhub_loops.domain.agent_admin import create_agent_rows
    from crewhub_loops.domain.tx import Tx

    with served(app):
        db = app.state.chl.db
        _, _, who = make_login(db)
        owner = engine.Principal(
            id=OWNER, kind="user", display_name="n", via="session", role="admin"
        )
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
            create_agent_rows(
                Tx(conn), actor_id=OWNER, name="solo", display_name="solo", herdr_session="default"
            )
        # lead.key: the first key of a plain lead; a second request for it is refused at once
        key = {"name": "solo", "keyDigest": new_key()}
        run(db, who, "lead.key", key)
        with pytest.raises(engine.ApiError):
            engine.submit(
                db, None, who, "lead.key", {"name": "solo", "keyDigest": new_key()}, OWNER
            )
        # a protected or flagged agent is not for a login, whatever the operation
        lead = db.query_one(
            "SELECT principal_id FROM agents WHERE is_coordinator = 1 OR is_operator = 1 LIMIT 1"
        )
        for operation, body in (
            ("lead.key", {"name": lead["principal_id"], "keyDigest": new_key()}),
            ("agent.remove", {"name": lead["principal_id"]}),
        ):
            with pytest.raises(engine.ApiError) as refused:
                engine.submit(db, None, who, operation, body, OWNER)
            assert refused.value.status == 403
        # lane.set: bound to the lane's revision at submit
        lane_body = {
            "name": "solo", "session": "default", "pane": "w1:p1", "kind": "claude", "model": "opus",
            "effort": None, "cwd": "/home/tester/Work/solo", "where": "split", "accountId": 1,
        }  # fmt: skip
        run(db, who, "lane.set", lane_body)  # the first lane: absence was bound
        stale = engine.submit(db, None, who, "lane.set", {**lane_body, "model": "sonnet"}, OWNER)
        engine.decide(db, None, owner, stale["id"], approve=True, owner_user_id=OWNER)
        with db.write() as conn:  # someone edits the lane after the approval
            conn.execute("UPDATE agent_lanes SET revision = revision + 1 WHERE agent_id = 'solo'")
        with pytest.raises(engine.ApiError) as late:
            engine.execute(db, None, who, stale["id"], OWNER)
        assert late.value.code == "request_stale"
        with pytest.raises(
            engine.ApiError
        ) as read_before:  # CL-408: bound to the revision READ before
            engine.submit(db, None, who, "lane.set", {**lane_body, "expectedRevision": 1}, OWNER)
        assert read_before.value.code == "request_stale"
        assert (
            db.query_one("SELECT desired_model FROM agent_lanes WHERE agent_id = 'solo'")[
                "desired_model"
            ]
            == "opus"
        )
        # agent.remove: a live key does not block it (CL-539: the confirmation revokes it, tests/test_agent_remove_revokes_keys.py); delete-and-recreate is stale
        gone = engine.submit(db, None, who, "agent.remove", {"name": "solo"}, OWNER)
        engine.decide(db, None, owner, gone["id"], approve=True, owner_user_id=OWNER)
        engine.execute(db, None, who, gone["id"], OWNER)
        assert not db.query_one("SELECT 1 FROM agents WHERE principal_id = 'solo'")
        with db.write() as conn:
            conn.execute("DELETE FROM agent_keys WHERE agent_id = 'solo'") if False else None
            create_agent_rows(
                Tx(conn),
                actor_id=OWNER,
                name="brief",
                display_name="brief",
                herdr_session="default",
            )
        removal = engine.submit(db, None, who, "agent.remove", {"name": "brief"}, OWNER)
        engine.decide(db, None, owner, removal["id"], approve=True, owner_user_id=OWNER)
        with db.write() as conn:  # deleted and made again under the same name
            conn.execute("DELETE FROM agents WHERE principal_id = 'brief'")
            conn.execute("DELETE FROM principals WHERE id = 'brief'")
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('brief', 'agent', 'brief', '2099-01-01T00:00:00.000Z')"
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('brief', 'default', 'lead')"
            )
        with pytest.raises(engine.ApiError) as recreated:
            engine.execute(db, None, who, removal["id"], OWNER)
        assert recreated.value.code == "request_stale"


def test_a_login_ends_itself_and_is_paced(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    from crewhub_loops.domain import owner_requests as engine

    with served(app) as http:
        db = app.state.chl.db
        login_id, token, _ = make_login(db)
        header = {"authorization": f"Bearer {token}"}
        slug, revision, _, new_lead = project_and_new_lead(db)
        body = {
            "operation": "project.lead",
            "payload": {"slug": slug, "revision": revision, "leadId": new_lead},
        }
        rid = http.post("/api/owner-requests", json=body, headers=header).json()["request"]["id"]
        # one read a second: a polling loop, not a flood
        monkeypatch.setattr(engine, "POLL_MIN_INTERVAL", 60.0)
        engine._polls.clear()
        assert http.get(f"/api/owner-requests/{rid}", headers=header).status_code == 200
        assert http.get(f"/api/owner-requests/{rid}", headers=header).status_code == 429
        # five tries to execute a request that is not approved, the sixth is turned away
        codes = [
            http.post(f"/api/owner-requests/{rid}/execute", headers=header).status_code
            for _ in range(6)
        ]
        assert codes[:5] == [409] * 5 and codes[5] == 429
        # logout: the login ends, its open request ends with it, a second logout is 401
        assert http.post("/api/cli-logins/me/revoke", headers=header).status_code == 204
        assert http.get("/api/cli-logins/me", headers=header).status_code == 401
        assert (
            db.query_one("SELECT state FROM owner_requests WHERE id = ?", (rid,))["state"]
            == "expired"
        )
        assert db.query_one("SELECT revoked_at FROM cli_logins WHERE id = ?", (login_id,))[
            "revoked_at"
        ]
        assert http.post("/api/cli-logins/me/revoke", headers=header).status_code == 401


def test_the_fresh_installs_first_lane_of_the_postman_is_the_one_protected_exception(
    app: FastAPI,
) -> None:
    from crewhub_loops.domain import owner_requests as engine

    with served(app):
        db = app.state.chl.db
        _, _, who = make_login(db)
        postman = db.query_one("SELECT herdr_session FROM agents WHERE principal_id = 'postman'")
        body = {
            "name": "postman", "session": postman["herdr_session"], "pane": "w1:p4", "kind": "codex",
            "model": "gpt-5", "effort": None, "cwd": "/home/tester/Work/pm", "where": "split",
            "accountDir": None,
        }  # fmt: skip
        with db.write() as conn:
            conn.execute("DELETE FROM agent_lanes WHERE agent_id = 'postman'")
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority_origin', 'cutover', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'cutover'",
                (now_iso(),),
            )
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
        with pytest.raises(engine.ApiError) as old:  # a database that was not born fresh: refused
            engine.submit(db, None, who, "lane.set", body, OWNER)
        assert old.value.status == 403
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority_origin', 'fresh', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'fresh'",
                (now_iso(),),
            )
        run(db, who, "lane.set", body)
        assert db.query_one("SELECT 1 FROM audit_entries WHERE action = 'lanes.first'")
        with pytest.raises(engine.ApiError) as again:  # first is a lasting mark
            engine.submit(db, None, who, "lane.set", {**body, "pane": "w1:p5"}, OWNER)
        assert again.value.status == 403


def test_no_guard_of_the_domain_takes_a_login_for_a_person_or_an_agent(app: FastAPI) -> None:
    """The ordinary entry points refuse a pairing principal BY KIND, with a real eligible target
    (so the refusal proves the kind, not an absent agent)."""
    from crewhub_loops.domain import agent_admin, agents, projects
    from crewhub_loops.domain import owner_requests as engine
    from crewhub_loops.domain.agent_admin import create_agent_rows
    from crewhub_loops.domain.tx import Tx

    with served(app):
        db = app.state.chl.db
        login_id, _, who = make_login(db)
        assert who.is_human is False and who.is_admin is False and who.is_operator is False
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
            create_agent_rows(
                Tx(conn), actor_id=OWNER, name="solo", display_name="solo", herdr_session="default"
            )
        slug, revision, _, new_lead = project_and_new_lead(db)
        calls = (
            lambda: agent_admin.create_agent(
                db, None, actor_id=login_id, owner_user_id=OWNER, name="intruder",
                display_name="intruder", herdr_session="default", authorization=who,
            ),
            lambda: projects.update_project(
                db, None, slug, actor_id=login_id, revision=revision, lead_id=new_lead,
                owner_user_id=OWNER, authorization=who,
            ),
            lambda: agents.upsert_lane(
                db, None, actor=who, name="solo", session="default", pane="w1:p1", kind="claude",
                model="opus", effort=None, cwd="/home/tester/Work/x", account_dir=None, account_id=1,
            ),
            lambda: agents.remove_agent(db, None, actor=who, name="solo"),
        )  # fmt: skip
        for call in calls:
            with pytest.raises(engine.ApiError) as refused:
                call()
            assert refused.value.code == "pairing_not_allowed"
        assert db.query_one("SELECT 1 FROM principals WHERE id = 'intruder'") is None
        assert db.query_one("SELECT 1 FROM agents WHERE principal_id = 'solo'")  # still there
        assert (
            db.query_one("SELECT lead_id FROM projects WHERE slug = ?", (slug,))["lead_id"]
            != new_lead
        )


def test_the_request_rows_only_move_forward_and_a_demotion_voids_what_waits(app: FastAPI) -> None:
    from crewhub_loops.domain import owner_requests as engine

    with served(app):
        db = app.state.chl.db
        _, _, who = make_login(db)
        owner = engine.Principal(
            id=OWNER, kind="user", display_name="n", via="session", role="admin"
        )
        slug, revision, _, new_lead = project_and_new_lead(db)
        body = {"slug": slug, "revision": revision, "leadId": new_lead}
        waiting = engine.submit(db, None, who, "project.lead", body, OWNER)["id"]
        approved = engine.submit(db, None, who, "project.lead", body, OWNER)["id"]
        engine.decide(db, None, owner, approved, approve=True, owner_user_id=OWNER)
        for sql in (  # what the owner saw never changes; a state never goes back; no delete
            "UPDATE owner_requests SET payload = '{}' WHERE id = ?",
            "UPDATE owner_requests SET card = '{}' WHERE id = ?",
            "UPDATE owner_requests SET expires_at = '2099-01-01T00:00:00.000Z' WHERE id = ?",
            "UPDATE owner_requests SET state = 'pending' WHERE id = ?",
            "UPDATE owner_requests SET state = 'consumed' WHERE id = ?",  # pending cannot jump
            "DELETE FROM owner_requests WHERE id = ?",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                with db.write() as conn:
                    conn.execute(
                        sql, (waiting if "consumed" in sql or "pending" not in sql else approved,)
                    )
        # a demotion voids both the waiting and the approved request, for good
        with db.write() as conn:
            conn.execute("UPDATE users SET role = 'member' WHERE principal_id = ?", (OWNER,))
            conn.execute("UPDATE users SET role = 'admin' WHERE principal_id = ?", (OWNER,))
        states = {r["id"]: r["state"] for r in db.query("SELECT id, state FROM owner_requests")}
        assert states == {waiting: "expired", approved: "expired"}
        # a flag set after the approval takes a lane.set out of the login's reach
        _, _, again = make_login(db)
        agents_row = db.query_one(
            "SELECT principal_id, herdr_session FROM agents WHERE role = 'lead' AND disabled = 0"
            " AND is_coordinator = 0 AND is_operator = 0 AND is_crewhub_lead = 0 ORDER BY principal_id LIMIT 1"
        )
        name = agents_row["principal_id"]
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
        lane_body = {
            "name": name, "session": agents_row["herdr_session"], "pane": "w1:p7", "kind": "claude",
            "model": "opus", "effort": None, "cwd": "/home/tester/Work/x", "where": "split",
            "accountId": 1,
        }  # fmt: skip
        with db.reading() as reader:
            assert not engine.delegations.is_protected(reader, name), name
        row = engine.submit(db, None, again, "lane.set", lane_body, OWNER)
        engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
        with db.write() as conn:
            conn.execute("UPDATE agents SET is_operator = 1 WHERE principal_id = ?", (name,))
        with pytest.raises(engine.ApiError) as flagged:
            engine.execute(db, None, again, row["id"], OWNER)
        assert flagged.value.code == "request_stale"


def test_the_owner_makes_a_code_in_the_browser_with_the_password_and_a_present_origin(
    app: FastAPI,
) -> None:
    from crewhub_loops.auth.service import token_hash

    with served(app) as http:
        db = app.state.chl.db
        origin = owner_browser(http, db)
        service = app.state.chl.services["auth"]
        with db.write() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE principal_id = ?",
                (service.hash_password("correct horse battery"), OWNER),
            )
        body = {"password": "correct horse battery"}
        no_origin = http.post("/api/cli-logins/codes", json=body)
        assert (
            no_origin.status_code == 403 and no_origin.json()["error"]["code"] == "origin_required"
        )
        wrong = http.post("/api/cli-logins/codes", json={"password": "wrong"}, headers=origin)
        assert wrong.status_code == 401
        made = http.post("/api/cli-logins/codes", json=body, headers=origin)
        assert made.status_code == 201, made.text
        row = db.query_one(
            "SELECT session_id FROM cli_login_codes WHERE id = ?", (made.json()["codeId"],)
        )
        assert row["session_id"] == token_hash(RAW)  # bound to THIS browser session
        # the terminal (no cookie) types it; the owner lists and revokes it from the browser
        redeemed = http.post(
            "/api/cli-logins/redeem", json={"code": made.json()["code"], "label": "laptop zsh"}
        )
        assert redeemed.status_code == 201 and redeemed.json()["token"].startswith("chp_")
        listed = http.get("/api/cli-logins").json()["logins"]
        assert [x["label"] for x in listed] == ["laptop zsh"] and "token" not in listed[0]
        login_id = redeemed.json()["loginId"]
        assert http.post(f"/api/cli-logins/{login_id}/revoke").status_code == 403  # Origin needed
        assert http.post(f"/api/cli-logins/{login_id}/revoke", headers=origin).status_code == 204
        assert http.post(f"/api/cli-logins/{login_id}/revoke", headers=origin).status_code == 404


def test_a_changed_credential_ends_a_code_a_login_and_an_approved_request(app: FastAPI) -> None:
    """A password changed a moment after it was proved (or since) must not be outlived: the
    version is checked when the code is made, when it is redeemed, on every call of the login and
    inside the execute transaction. (A real password change also purges the sessions; here only
    the version moves, which is what proves this check stands on its own.)"""
    from crewhub_loops.auth.service import token_hash
    from crewhub_loops.domain import owner_requests as engine

    with served(app) as http:
        db = app.state.chl.db
        world(db, session=token_hash(RAW))
        service = cl.CliLogins(db)

        def bump() -> None:
            with db.write() as conn:
                conn.execute(
                    "UPDATE users SET cred_version = cred_version + 1 WHERE principal_id = ?",
                    (OWNER,),
                )

        def version() -> int:
            return int(
                db.query_one("SELECT cred_version FROM users WHERE principal_id = ?", (OWNER,))[
                    "cred_version"
                ]
            )

        # 1. the password was proved under version v, the credential changed before the code was made
        proved = version()
        bump()
        with pytest.raises(cl.ApiError) as late:
            service.create_code(OWNER, token_hash(RAW), OWNER, cred_version=proved)
        assert late.value.code == "credential_changed"
        assert db.query_one("SELECT 1 FROM cli_login_codes") is None  # nothing was made
        # 2. a code made, the credential changes, the terminal redeems: one sentence, no login
        _, code, _ = service.create_code(OWNER, token_hash(RAW), OWNER, cred_version=version())
        bump()
        with pytest.raises(cl.ApiError) as dead:
            service.redeem(code, "laptop", OWNER)
        assert dead.value.message == cl.GENERIC and db.query_one("SELECT 1 FROM cli_logins") is None
        # 3. a live login ends on its next call; an approved request cannot be executed
        _, code, _ = service.create_code(OWNER, token_hash(RAW), OWNER)
        login_id, token, _ = service.redeem(code, "laptop", OWNER)
        owner = engine.Principal(
            id=OWNER, kind="user", display_name="n", via="session", role="admin"
        )
        who = engine.Principal(id=login_id, kind="pairing", display_name="laptop", via="key")
        slug, revision, old_lead, new_lead = project_and_new_lead(db)
        row = engine.submit(
            db,
            None,
            who,
            "project.lead",
            {"slug": slug, "revision": revision, "leadId": new_lead},
            OWNER,
        )
        engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
        bump()
        with pytest.raises(engine.ApiError) as ended:
            engine.execute(db, None, who, row["id"], OWNER)
        assert ended.value.code == "login_ended"
        assert (
            db.query_one("SELECT state FROM owner_requests WHERE id = ?", (row["id"],))["state"]
            == "approved"
        )
        assert (
            db.query_one("SELECT lead_id FROM projects WHERE slug = ?", (slug,))["lead_id"]
            == old_lead
        )
        header = {"authorization": f"Bearer {token}"}
        assert http.get("/api/cli-logins/me", headers=header).status_code == 401
        assert db.query_one("SELECT revoked_at FROM cli_logins WHERE id = ?", (login_id,))[
            "revoked_at"
        ]


def test_every_identity_an_operation_grants_authority_to_is_bound(app: FastAPI) -> None:
    """A removed-and-recreated agent, or an account that changed, never satisfies an old approval."""
    from crewhub_loops.domain import owner_requests as engine
    from crewhub_loops.domain.agent_admin import create_agent_rows
    from crewhub_loops.domain.tx import Tx

    with served(app):
        db = app.state.chl.db
        _, _, who = make_login(db)
        owner = engine.Principal(
            id=OWNER, kind="user", display_name="n", via="session", role="admin"
        )
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
            create_agent_rows(
                Tx(conn), actor_id=OWNER, name="temp", display_name="temp", herdr_session="default"
            )
            for number, folder in ((7, "/home/tester/one/work"), (8, "/home/tester/two/work")):
                conn.execute(
                    "INSERT INTO claude_accounts (id, label, config_dir) VALUES (?, ?, ?)",
                    (number, f"acc{number}", folder),
                )
        # project.lead: the PROPOSED lead is bound by its identity stamp
        slug, revision, old_lead, _ = project_and_new_lead(db)
        row = engine.submit(
            db,
            None,
            who,
            "project.lead",
            {"slug": slug, "revision": revision, "leadId": "temp"},
            OWNER,
        )
        engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
        with db.write() as conn:  # removed and made again under the same name, later, another key
            conn.execute("DELETE FROM agents WHERE principal_id = 'temp'")
            conn.execute("DELETE FROM principals WHERE id = 'temp'")
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES ('temp', 'agent', 'temp', '2099-01-01T00:00:00.000Z')"
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('temp', 'default', 'lead')"
            )
        with pytest.raises(engine.ApiError) as replaced:
            engine.execute(db, None, who, row["id"], OWNER)
        assert replaced.value.code == "request_stale"
        assert (
            db.query_one("SELECT lead_id FROM projects WHERE slug = ?", (slug,))["lead_id"]
            == old_lead
        )
        # lane.set: an account that ends like two others is refused at submit, never picked
        lane = {
            "name": "temp", "session": "default", "pane": "w1:p1", "kind": "claude", "model": "opus",
            "effort": None, "cwd": "/home/tester/Work/x", "where": "split", "accountDir": "work",
        }  # fmt: skip
        with pytest.raises(engine.ApiError) as vague:
            engine.submit(db, None, who, "lane.set", lane, OWNER)
        assert vague.value.status == 409
        # an exact folder is resolved ONCE, frozen, and shown (before and after) on the card
        exact = {**lane, "accountDir": "/home/tester/one/work"}
        asked = engine.submit(db, None, who, "lane.set", exact, OWNER)
        assert asked["card"]["after"]["account"] == "/home/tester/one/work"
        assert asked["card"]["before"] is None and {"account"} <= {
            f["name"] for f in asked["card"]["fields"]
        }
        engine.decide(db, None, owner, asked["id"], approve=True, owner_user_id=OWNER)
        with db.write() as conn:  # the account is edited after the approval
            conn.execute(
                "UPDATE claude_accounts SET config_dir = '/home/tester/three/work' WHERE id = 7"
            )
        with pytest.raises(engine.ApiError) as moved:
            engine.execute(db, None, who, asked["id"], OWNER)
        assert moved.value.code == "request_stale"
        # lead.new carries the account the CLI will start with, and writes exactly that one
        with db.write() as conn:
            conn.execute(
                "UPDATE claude_accounts SET config_dir = '/home/tester/one/work' WHERE id = 7"
            )
        made = run(
            db, who, "lead.new",
            {"name": "withacc", "session": "default", "kind": "claude", "model": "opus", "effort": None,
             "cwd": "/home/tester/Work/y", "where": "split", "accountDir": "/home/tester/two/work",
             "keyDigest": new_key()},
        )  # fmt: skip
        assert made["card"]["after"]["account"] == "/home/tester/two/work"
        assert (
            db.query_one("SELECT desired_account FROM agent_lanes WHERE agent_id = 'withacc'")[
                "desired_account"
            ]
            == 8
        )


def test_attempts_are_charged_to_the_owning_login_only_and_survive(app: FastAPI) -> None:
    with served(app) as http:
        db = app.state.chl.db
        _, token, _ = make_login(db)
        _, other, _ = make_login(db)
        mine = {"authorization": f"Bearer {token}"}
        theirs = {"authorization": f"Bearer {other}"}
        slug, revision, _, new_lead = project_and_new_lead(db)
        body = {
            "operation": "project.lead",
            "payload": {"slug": slug, "revision": revision, "leadId": new_lead},
        }
        rid = http.post("/api/owner-requests", json=body, headers=mine).json()["request"]["id"]
        for _ in range(8):  # another login (and made-up ids) can burn nothing of mine
            assert (
                http.post(f"/api/owner-requests/{rid}/execute", headers=theirs).status_code == 404
            )
            assert (
                http.post("/api/owner-requests/or_000000000000/execute", headers=mine).status_code
                == 404
            )
        row = db.query_one("SELECT execute_attempts FROM owner_requests WHERE id = ?", (rid,))
        assert row["execute_attempts"] == 0
        codes = [
            http.post(f"/api/owner-requests/{rid}/execute", headers=mine).status_code
            for _ in range(6)
        ]
        assert codes == [409] * 5 + [429]
        assert (
            db.query_one("SELECT execute_attempts FROM owner_requests WHERE id = ?", (rid,))[
                "execute_attempts"
            ]
            == 6
        )


def test_the_anonymous_door_caps_its_body_and_one_parser_reads_the_authorization_header(
    app: FastAPI,
) -> None:
    with served(app) as http:
        db = app.state.chl.db
        _, token, _ = make_login(db)
        big = http.post(
            "/api/cli-logins/redeem",
            content=b'{"code":"' + b"A" * 4000 + b'","label":"x"}',
            headers={"content-type": "application/json"},
        )
        assert big.status_code == 413
        # two Authorization headers are refused whatever they say; a spaced or odd 'Bearer  chp_'
        # is held to the pairing allowlist like the canonical one, also on a public route
        two = http.get(
            "/api/health", headers=[("authorization", "Bearer a"), ("authorization", "Bearer b")]
        )
        assert two.status_code == 400 and two.json()["error"]["code"] == "ambiguous_auth"
        for odd in (f"Bearer  {token}", f"bearer\t{token}", f"BEARER {token}"):
            got = http.get("/api/health", headers={"authorization": odd})
            assert (
                got.status_code == 403 and got.json()["error"]["code"] == "pairing_not_allowed"
            ), odd
        assert (
            http.get("/api/cli-logins/me", headers={"authorization": f"Bearer {token}"}).status_code
            == 200
        )


def test_the_lifecycle_leaves_its_evidence_and_a_browser_revoke_ends_what_waits(
    app: FastAPI,
) -> None:
    from crewhub_loops.auth.service import token_hash
    from crewhub_loops.domain import owner_requests as engine

    with served(app):
        db = app.state.chl.db
        login_id, _, who = make_login(db)
        service = cl.CliLogins(db)
        slug, revision, _, new_lead = project_and_new_lead(db)
        body = {"slug": slug, "revision": revision, "leadId": new_lead}
        lapsing = engine.submit(db, None, who, "project.lead", body, OWNER)["id"]
        waiting = engine.submit(db, None, who, "project.lead", body, OWNER)["id"]
        # a request that lapsed is closed with an audit row by the next transaction that sweeps
        with db.write() as conn:
            conn.execute("DROP TRIGGER trg_owner_requests_frozen")
            conn.execute(
                "UPDATE owner_requests SET expires_at = '2000-01-01T00:00:00.000Z' WHERE id = ?",
                (lapsing,),
            )
        engine.submit(db, None, who, "project.lead", body, OWNER)
        assert (
            db.query_one("SELECT state FROM owner_requests WHERE id = ?", (lapsing,))["state"]
            == "expired"
        )
        assert db.query_one("SELECT 1 FROM audit_entries WHERE action = 'owner_request.expired'")
        # a code burnt by five wrong tries leaves ONE audit row (never one per try)
        _, code, _ = service.create_code(OWNER, token_hash(RAW), OWNER)
        for _ in range(5):
            with pytest.raises(cl.ApiError):
                service.redeem(code[:4] + "-AAAA-AAAA", "laptop", OWNER)
        burnt = db.query_one(
            "SELECT count(*) AS n FROM audit_entries WHERE action = 'cli_login.code_failed'"
        )
        assert burnt["n"] == 1
        # the owner revokes the login in the browser: its open request ends with it
        assert service.revoke(OWNER, login_id) is True
        assert (
            db.query_one("SELECT state FROM owner_requests WHERE id = ?", (waiting,))["state"]
            == "expired"
        )


def test_a_pane_permission_dies_with_the_agent_or_account_it_was_approved_for(app: FastAPI) -> None:
    """None of these changes moves the lane's revision, so the pane transaction checks each."""
    from crewhub_loops.domain import owner_requests as engine

    with served(app):
        db = app.state.chl.db
        _, _, who = make_login(db)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
            conn.execute(
                "INSERT INTO claude_accounts (id, label, config_dir) VALUES (7, 'a', '/home/tester/one/ops_2'),"
                " (8, 'b', '/home/tester/two/ops2')"
            )

        def lead(name: str, account: str | None = None) -> str:
            payload = {
                "name": name, "session": "default", "kind": "claude", "model": "opus", "effort": None,
                "cwd": "/home/tester/Work/p", "where": "split", **({"accountDir": account} if account else {"accountId": 1}), "keyDigest": new_key(),
            }  # fmt: skip
            return str(run(db, who, "lead.new", payload)["id"])

        def pane(request_id: str) -> str:
            try:
                engine.record_pane(db, None, who, request_id, "w1:p3", OWNER)
            except engine.ApiError as refused:
                return refused.code
            return "ok"

        # the basename is compared literally: `ops2` is the second account, `OPS2` and `ops_` are none
        asked = engine.submit(
            db, None, who, "lead.new",
            {"name": "lit", "session": "default", "kind": "claude", "model": "opus", "effort": None,
             "cwd": "/home/tester/Work/p", "where": "split", "accountDir": "ops2", "keyDigest": new_key()},
            OWNER,
        )  # fmt: skip
        assert asked["card"]["after"]["account"] == "/home/tester/two/ops2"
        for selector in ("OPS2", "ops_", "ops"):
            with pytest.raises(engine.ApiError):
                engine.submit(
                    db, None, who, "lead.new",
                    {"name": "lit2", "session": "default", "kind": "claude", "model": "opus",
                     "effort": None, "cwd": "/home/tester/Work/p", "where": "split",
                     "accountDir": selector, "keyDigest": new_key()},
                    OWNER,
                )  # fmt: skip
        # promoted after the approval (an operator flag): the continuation is void
        promoted = lead("promoted")
        with db.write() as conn:
            conn.execute("UPDATE agents SET is_operator = 1 WHERE principal_id = 'promoted'")
        assert pane(promoted) == "request_stale"
        assert (
            db.query_one("SELECT pane_state FROM owner_requests WHERE id = ?", (promoted,))[
                "pane_state"
            ]
            == "void"
        )
        # the account's folder moved after the approval: void
        moved = lead("moved", "/home/tester/one/ops_2")
        with db.write() as conn:
            conn.execute(
                "UPDATE claude_accounts SET config_dir = '/home/tester/elsewhere/ops_2' WHERE id = 7"
            )
        assert pane(moved) == "request_stale"
        # the lane is gone: void (an agent removed and made again fails the same way, by its stamp)
        gone = lead("gone")
        with db.write() as conn:
            conn.execute("DELETE FROM agent_lanes WHERE agent_id = 'gone'")
        assert pane(gone) == "request_stale"
        # and the untouched one still works, once
        fine = lead("fine")
        assert pane(fine) == "ok" and pane(fine) == "request_ended"


def test_once_the_budget_is_spent_a_wrong_code_writes_nothing_to_the_failure_table(
    app: FastAPI,
) -> None:
    with served(app):
        db = app.state.chl.db
        world(db)
        service = cl.CliLogins(db)
        _, code, _ = service.create_code(OWNER, SESSION, OWNER)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO cli_login_failures (bucket, n) VALUES (?, 30)"
                " ON CONFLICT(bucket) DO UPDATE SET n = 30",
                (to_iso(utcnow())[:16],),
            )
        before = db.query_one("SELECT sum(n) AS n FROM cli_login_failures")["n"]
        for _ in range(4):
            with pytest.raises(cl.ApiError) as limited:
                service.redeem("ZZZZ-AAAA-AAAA", "laptop", OWNER)
            assert limited.value.status == 429
        assert db.query_one("SELECT sum(n) AS n FROM cli_login_failures")["n"] == before
        _, token, _ = service.redeem(
            code, "laptop", OWNER
        )  # the owner's own code still goes through
        assert token.startswith("chp_")


def test_the_stored_card_keeps_the_reading_order_and_nothing_else_changes(app: FastAPI) -> None:
    """CL-299: the title, the warnings and the terminal come first for the owner, as a card without `lines` is read in the order it is stored."""
    from crewhub_loops.auth.service import token_hash
    from crewhub_loops.domain import owner_requests as engine

    order = [
        "v", "title", "lines", "operation", "target", "warnings", "fields", "before", "after",
        "terminal", "requestedAt", "expiresAt",
    ]  # fmt: skip
    with served(app):
        db = app.state.chl.db
        world(db, session=token_hash(RAW))
        _, code, _ = cl.CliLogins(db).create_code(OWNER, token_hash(RAW), OWNER)
        login_id, _, _ = cl.CliLogins(db).redeem(code, "work laptop", OWNER)
        who = engine.Principal(id=login_id, kind="pairing", display_name="work laptop", via="key")
        slug, revision, _, new_lead = project_and_new_lead(db)
        row = engine.submit(
            db,
            None,
            who,
            "project.lead",
            {"slug": slug, "revision": revision, "leadId": new_lead},
            OWNER,
        )
        stored = db.query_one("SELECT card FROM owner_requests WHERE id = ?", (row["id"],))
        assert list(json.loads(stored["card"])) == order
        assert list(row["card"]) == order
        assert row["card"]["after"] == {"lead": new_lead} and row["card"]["v"] == 1


# -- CL-298: the global cap with a second owner, and the live event for a new card ----------------


def second_owner(db: Database, name: str = "owner2") -> tuple[str, "engine.Principal"]:  # noqa: F821
    """A second enabled admin with a session and a terminal login of its own: (the owner id, the login principal)."""
    from crewhub_loops.domain import owner_requests as engine

    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', ?, ?)",
            (name, name, now_iso()),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', ?)",
            (name, now_iso()),
        )
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (name * 8, name, now_iso(), now_iso(), to_iso(utcnow() + timedelta(days=1))),
        )
    service = cl.CliLogins(db)
    _, code, _ = service.create_code(name, name * 8, name)
    login_id, _, _ = service.redeem(code, "t", name)
    return name, engine.Principal(id=login_id, kind="pairing", display_name="t", via="key")


def test_the_global_cap_on_open_requests_holds_across_owners(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.domain import owner_requests as engine

    with served(app):
        db = app.state.chl.db
        _, _, first = make_login(db)
        other, second = second_owner(db)
        slug, revision, _, new_lead = project_and_new_lead(db)
        payload = {"slug": slug, "revision": revision, "leadId": new_lead}
        # small caps so the test is short: 2 per login, 2 per owner, 3 in all
        monkeypatch.setattr(engine, "MAX_PENDING_PER_LOGIN", 2)
        monkeypatch.setattr(engine, "MAX_PENDING_PER_OWNER", 2)
        monkeypatch.setattr(engine, "MAX_PENDING_ALL", 3)
        engine.submit(db, None, first, "project.lead", payload, OWNER)
        engine.submit(db, None, first, "project.lead", payload, OWNER)
        engine.submit(
            db, None, second, "project.lead", payload, other
        )  # 3 open: the owner 2 has used 1 of 2
        with pytest.raises(ApiError) as full:
            engine.submit(db, None, second, "project.lead", payload, other)
        assert full.value.code == "too_many_requests"  # only the cap over ALL requests can say this
        # an ended request frees a place
        with db.write() as w:
            w.execute(
                "UPDATE owner_requests SET state = 'declined', declined_at = ? WHERE login_id = ?",
                (now_iso(), second.id),
            )
        engine.submit(db, None, second, "project.lead", payload, other)


def test_a_new_request_is_announced_live_to_its_owner_alone(app: FastAPI) -> None:
    from crewhub_loops.api.stream import EventFilter, fetch_events
    from crewhub_loops.domain import owner_requests as engine

    with served(app):
        db = app.state.chl.db
        _, _, first = make_login(db)
        other, _ = second_owner(db)
        agent = db.query_one("SELECT principal_id FROM agents WHERE disabled = 0 LIMIT 1")[
            "principal_id"
        ]
        slug, revision, _, new_lead = project_and_new_lead(db)
        payload = {"slug": slug, "revision": revision, "leadId": new_lead}
        row = engine.submit(db, None, first, "project.lead", payload, OWNER)
        owner = engine.Principal(
            id=OWNER, kind="user", display_name="n", via="session", role="admin"
        )
        engine.decide(db, None, owner, row["id"], approve=False, owner_user_id=OWNER)

        def seen(viewer: str, operator: bool = False) -> list[dict]:
            flt = EventFilter(viewer_id=viewer, types=("owner-request.updated",), operator=operator)
            return fetch_events(db, after=0, limit=50, flt=flt)[0]

        events = seen(OWNER)
        assert [e["payload"]["state"] for e in events] == ["pending", "declined"]
        assert all(
            set(e["payload"]) == {"userId", "requestId", "state"} for e in events
        )  # ids and a word: no card
        assert seen(other) == [] and seen(agent) == [] and seen(agent, operator=True) == []


def test_an_observers_cursor_and_stream_seed_do_not_move_on_another_persons_hidden_event(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-390: `lastSeq` and the stream seed (the heartbeat starts there) were the log's global tail."""
    from crewhub_loops.api.stream import EventFilter, fetch_events, visible_tail
    from crewhub_loops.domain import owner_requests as engine
    from crewhub_loops.domain.tx import Tx

    with served(app):
        db = app.state.chl.db
        _, _, first = make_login(db)
        agent = db.query_one("SELECT principal_id FROM agents WHERE disabled = 0 LIMIT 1")[
            "principal_id"
        ]
        slug, revision, _, new_lead = project_and_new_lead(db)
        watcher, owner = EventFilter(viewer_id=agent), EventFilter(viewer_id=OWNER)
        seed = visible_tail(db, watcher)
        # an owner request is announced to its owner alone (a hidden event for the observer)
        engine.submit(
            db,
            None,
            first,
            "project.lead",
            {"slug": slug, "revision": revision, "leadId": new_lead},
            OWNER,
        )
        tail = db.query_one("SELECT MAX(seq) AS m FROM events")["m"]
        assert tail > seed  # the log moved ...
        assert visible_tail(db, watcher) == seed  # ... the observer's seed did not
        assert fetch_events(db, after=seed, limit=50, flt=watcher) == ([], seed)  # nor its cursor
        assert visible_tail(db, owner) == tail  # the person it is for sees it
        assert fetch_events(db, after=seed, limit=50, flt=owner)[1] == tail
        # a visible event after the hidden one is delivered once and the cursor lands on it
        with db.write() as conn:
            visible = Tx(conn).emit("ticket.created", actor_id=OWNER, payload={})
        events, cursor = fetch_events(db, after=seed, limit=50, flt=watcher)
        assert [e["seq"] for e in events] == [visible] and cursor == visible > tail
        assert fetch_events(db, after=cursor, limit=50, flt=watcher) == ([], cursor)  # not twice
        # the seed's look-back is BOUNDED (a window of 3 here) and moves once per window of the whole
        # log, not per hidden event; a visible event inside the window is found
        from crewhub_loops.api import stream as streams

        monkeypatch.setattr(streams, "SEED_WINDOW", 3)
        seeds = []
        for _ in range(7):
            with db.write() as conn:
                Tx(conn).emit("owner-request.updated", actor_id=OWNER, payload={"userId": OWNER})
            seeds.append(visible_tail(db, watcher))
        top = db.query_one("SELECT MAX(seq) AS m FROM events")["m"]
        assert all(
            s == visible or (s % 3 == 0 and s <= top - 3) for s in seeds
        )  # a visible seq, or a window edge
        assert seeds == sorted(seeds)
        assert (
            seeds[-1] != visible
        )  # the older visible event fell out of the window: the look-back is bounded
        assert len(set(seeds)) < len(seeds)  # it did not follow every hidden event
        assert visible_tail(db, owner) == top  # the owner's window holds what it may see
        with db.write() as conn:
            inside = Tx(conn).emit("ticket.created", actor_id=OWNER, payload={})
        assert visible_tail(db, watcher) == inside

        # the stream slot is reserved BEFORE the seed query, and given back when it fails
        import asyncio
        from types import SimpleNamespace

        from crewhub_loops.api.errors import ApiError
        from crewhub_loops.api.routers import events as route
        from crewhub_loops.api.stream import StreamLimiter
        from crewhub_loops.auth.deps import Principal

        me = Principal(id=OWNER, kind="user", display_name="n", via="session", role="admin")
        limiter = app.state.chl.services.setdefault("streams", StreamLimiter())
        calls = []

        def seed_query(*args: object, **kwargs: object) -> int:
            calls.append(args)
            raise RuntimeError("the seed query failed")

        monkeypatch.setattr(route, "visible_tail", seed_query)
        request = SimpleNamespace(app=app)
        for _ in range(4):
            assert limiter.acquire(OWNER)
        with pytest.raises(ApiError) as full:
            asyncio.run(route.event_stream(request, me))
        assert full.value.status == 429 and calls == []  # refused before any query ran
        for _ in range(4):
            limiter.release(OWNER)
        with pytest.raises(RuntimeError):
            asyncio.run(route.event_stream(request, me))
        assert calls and limiter.total == 0  # the slot went back

        # CL-404: building the response is inside the cleanup too (an explicit `after` skips the seed)
        def broken_response(*args: object, **kwargs: object) -> None:
            raise RuntimeError("the response could not be built")

        monkeypatch.setattr(route, "BoundedStream", broken_response)
        with pytest.raises(RuntimeError, match="could not be built"):
            asyncio.run(route.event_stream(request, me, after=1))
        assert limiter.total == 0

        # CL-404: inserts between the seed's two reads (the tail, then the window) cannot widen the window
        real_query_one = db.query_one
        late: list[int] = []

        def insert_after_the_tail_read(sql: str, params: object = ()) -> object:
            row = real_query_one(sql, params)  # type: ignore[arg-type]
            if "MAX(seq)" in sql and not late:
                with db.write() as conn:
                    late.append(Tx(conn).emit("ticket.created", actor_id=OWNER, payload={}))
            return row

        monkeypatch.setattr(db, "query_one", insert_after_the_tail_read)
        seed_now = visible_tail(db, watcher)
        monkeypatch.undo()
        assert (
            late and seed_now < late[0]
        )  # the event that arrived in between is above the tail it read


def test_the_event_list_answers_a_sealed_cursor_and_resumes_after_w_for_that_caller_alone(
    app: FastAPI,
) -> None:
    """CL-406: `cursor` next to `lastSeq`; `from=tail` gives the "now" of THIS caller without a number to read."""
    import asyncio
    from types import SimpleNamespace

    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.api.routers import events as route
    from crewhub_loops.auth.deps import Principal
    from crewhub_loops.domain.tx import Tx

    with served(app):
        db = app.state.chl.db
        agent = db.query_one("SELECT principal_id FROM agents WHERE disabled = 0 LIMIT 1")[
            "principal_id"
        ]
        watcher = Principal(id=agent, kind="agent", display_name="w", via="key")
        owner = Principal(id=OWNER, kind="user", display_name="n", via="session", role="admin")
        request = SimpleNamespace(app=app)

        def ask(who: Principal, **kw: object) -> dict:
            return asyncio.run(route.list_events(request, who, **kw))  # type: ignore[arg-type]

        now = ask(watcher, from_="tail")
        assert (
            isinstance(now["cursor"], str) and ask(watcher, from_="tail")["cursor"] != now["cursor"]
        )
        with (
            db.write() as conn
        ):  # hidden for the watcher: an owner-request line, then a visible event
            for _ in range(5):
                Tx(conn).emit("owner-request.updated", actor_id=OWNER, payload={"userId": OWNER})
            visible = Tx(conn).emit("ticket.created", actor_id=OWNER, payload={})
        got = ask(watcher, cursor=now["cursor"])
        assert [e["seq"] for e in got["events"]] == [visible] and got["lastSeq"] == visible
        quiet = ask(watcher, cursor=got["cursor"])  # nothing new: the same position, a new token
        assert quiet["events"] == [] and quiet["lastSeq"] == visible
        assert quiet["cursor"] != got["cursor"]
        # another caller's token, a forged one, and a W above the log's tail are the same 410
        box = route.cursor_box(request)  # type: ignore[arg-type]
        from crewhub_loops.api.stream import EventFilter

        too_new = box.seal(EventFilter(viewer_id=agent, operator=False), 0, 10**9)
        for bad, who in ((now["cursor"], owner), ("A" * 60, watcher), (too_new, watcher)):
            with pytest.raises(ApiError) as caught:
                ask(who, cursor=bad)
            assert (caught.value.status, caught.value.code) == (410, "cursor_expired")
        with pytest.raises(ApiError) as both:  # cursor and after together
            ask(watcher, cursor=now["cursor"], after=1)
        assert both.value.status == 400
        assert ask(watcher, after=0)[
            "cursor"
        ]  # the plain `after` road is unchanged, and gets a token too

        # The outside review on #818: with nothing visible in the look-back the cursor shows NO rounded edge: lastSeq
        # and the heartbeat's seq are 0, and only the sealed W carries the real tail
        import json

        from crewhub_loops.api import stream as streams
        from crewhub_loops.api.stream import visible_tail

        streams.SEED_WINDOW = 3  # (30 000 hidden events in the field; 10 here)
        try:
            with db.write() as conn:
                for _ in range(10):
                    Tx(conn).emit(
                        "owner-request.updated", actor_id=OWNER, payload={"userId": OWNER}
                    )
            flt = EventFilter(viewer_id=agent, operator=False)
            assert visible_tail(db, flt) != 0  # the old fallback IS a rounded edge ...
            moved = ask(watcher, from_="tail")
            assert moved["lastSeq"] == 0  # ... the new road shows none
            tail_now = db.query_one("SELECT MAX(seq) AS m FROM events")["m"]
            assert box.open(moved["cursor"], flt) == (0, tail_now)  # W is real, and sealed
            streams.TIMING.heartbeat = 0.0
            response = asyncio.run(route.event_stream(request, watcher))  # type: ignore[arg-type]

            async def first() -> dict:
                try:
                    return json.loads(
                        await asyncio.wait_for(response.body_iterator.__anext__(), 2.0)
                    )
                finally:
                    await response.body_iterator.aclose()  # type: ignore[attr-defined]

            beat = asyncio.run(first())
            assert beat["type"] == "heartbeat" and beat["seq"] == 0  # the last VISIBLE seq: none
            assert box.open(beat["cursor"], flt)[1] == tail_now
        finally:
            streams.SEED_WINDOW = 10_000
            streams.TIMING.heartbeat = 15.0


def test_the_shared_app_is_put_back_between_tests(app: FastAPI, real_door: object) -> None:
    """The world this module shares: what one test leaves (rows, a login, a dependency override, a service made on first use) is gone for the next,
    by the same two steps every test of the module starts with (the world's reset, then `as_built`)."""
    db = app.state.chl.db  # type: ignore[attr-defined]
    world(db)
    login_id, _ = login(db)
    app.dependency_overrides[login] = lambda: None
    app.state.chl.services["a service a test made"] = object()  # type: ignore[attr-defined]
    real_door.reset()  # type: ignore[attr-defined]
    as_built(app)
    assert db.query_one("SELECT COUNT(*) AS n FROM cli_logins WHERE id = ?", (login_id,))["n"] == 0
    assert (
        db.query_one("SELECT COUNT(*) AS n FROM sessions WHERE token_hash = ?", (SESSION,))["n"]
        == 0
    )
    assert app.dependency_overrides == {}
    assert "a service a test made" not in app.state.chl.services  # type: ignore[attr-defined]
