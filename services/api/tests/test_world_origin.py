"""CL-494 step 4: CrewHub World's page reads the chat through its own origin (`CHL_WORLD_ORIGIN`), as the
signed-in person, on four GET routes only, and only the person's OWN conversation. The test world: the
owner talks to a lead and a second admin does too, in the same thread; the world's page may read the
owner's messages and the lead's answers to them and nothing of the colleague, never write, never use a
key, never get another event type, and a bad setting stops the start."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from crewhub_loops.api.main import create_app
from crewhub_loops.api.security import world_events_query
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain.tickets import plain_doc
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

ORIGIN = "http://127.0.0.1:5180"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
COLLEAGUE = Principal(
    id="colleague", kind="user", display_name="Colleague", via="session", role="admin"
)
LEAD = Principal(
    id="loop-lead", kind="agent", display_name="loop-lead", via="key", agent_role="lead"
)
CONFIG = Path(__file__).resolve().parents[3] / "config"
ROUTES = ("/api/dm/threads", "/api/dm/threads/loop-lead/messages", "/api/events")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, str, str]]:
    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp_path))
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
        world_origin=ORIGIN,
    )
    with TestClient(create_app(settings), base_url="http://localhost") as c:
        db = c.app.state.chl.db  # type: ignore[attr-defined]
        with db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES ('colleague', 'user', 'Colleague', ?)",
                (now_iso(),),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES ('colleague', 'admin', ?)",
                (now_iso(),),
            )

        def say(who: Principal, text: str, client_id: str) -> str:
            c.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]
            sent = c.post(
                "/api/dm/threads/loop-lead/messages",
                json={"body": plain_doc(text), "clientId": client_id},
            )
            assert sent.status_code == 200, sent.text
            return str(sent.json()["message"]["id"])

        def answer(to: str, text: str, client_id: str) -> None:
            c.app.dependency_overrides[current_principal] = lambda: LEAD  # type: ignore[attr-defined]
            done = c.post(
                f"/api/dm/messages/{to}/reply",
                json={"body": plain_doc(text), "clientId": client_id},
            )
            assert done.status_code == 200, done.text

        c.app.dependency_overrides[current_principal] = lambda: OWNER  # type: ignore[attr-defined]
        feature = c.get("/api/features/global/bubbles").json()["feature"]
        if feature["value"] is not True:
            c.put(
                "/api/features/global/bubbles",
                json={"value": True, "revision": feature["revision"]},
            )
        mine = say(OWNER, "Hello lead", "c1")
        answer(mine, "Hello Owner", "c2")
        private = say(COLLEAGUE, "Private", "c3")
        answer(private, "Secret", "c4")
        c.app.dependency_overrides[current_principal] = lambda: OWNER  # type: ignore[attr-defined]
        yield c, mine, private


def read(c: TestClient, path: str, **headers: str) -> object:
    return c.get(path, headers={"origin": ORIGIN, **headers})


def test_the_world_page_reads_the_persons_own_chat_with_the_three_headers(
    world: tuple[TestClient, str, str],
) -> None:
    c, mine, private = world
    for path in (*ROUTES, f"/api/dm/messages/{mine}"):
        answer = read(c, path)
        assert answer.status_code == 200, (path, answer.text)  # type: ignore[attr-defined]
        headers = answer.headers  # type: ignore[attr-defined]
        assert headers["access-control-allow-origin"] == ORIGIN
        assert headers["access-control-allow-credentials"] == "true"
        assert "origin" in headers["vary"].lower()
        assert not any(k.startswith("access-control-expose") for k in headers)
    threads = read(c, "/api/dm/threads").json()["threads"]  # type: ignore[attr-defined]
    assert [t["agentId"] for t in threads] == ["loop-lead"]
    texts = [
        m["bodyText"]
        for m in read(c, "/api/dm/threads/loop-lead/messages").json()["messages"]  # type: ignore[attr-defined]
    ]
    assert texts == ["Hello lead", "Hello Owner"]  # nothing of the colleague
    assert read(c, f"/api/dm/messages/{private}").status_code == 404  # type: ignore[attr-defined]
    events = read(c, "/api/events?after=0").json()["events"]  # type: ignore[attr-defined]
    kinds = {e["type"] for e in events}
    assert kinds and kinds <= {"dm.created", "dm.answered"}
    ids = {e["payload"]["messageId"] for e in events}
    assert private not in ids and mine in ids  # the poll shows only the person's own
    assert read(c, "/api/events?types=dm.created").status_code == 200  # type: ignore[attr-defined]
    last_chat = max(e["seq"] for e in events)
    made = c.post("/api/tickets", json={"project": "crewhub-loops", "title": "T", "kind": "task"})
    assert made.status_code == 200 or made.status_code == 201, made.text
    tail = read(c, "/api/events?from=tail").json()  # type: ignore[attr-defined]
    assert tail["lastSeq"] == last_chat  # a ticket event's seq is never shown as the tail
    # the web app itself (no Origin) still sees every admin's chat, and Vary: Origin is always there
    web = c.get("/api/dm/threads/loop-lead/messages")
    assert len(web.json()["messages"]) == 4 and "origin" in web.headers["vary"].lower()
    assert "access-control-allow-origin" not in web.headers


def test_signed_out_the_page_reads_the_refusal_and_nothing_else_is_reachable(
    world: tuple[TestClient, str, str],
) -> None:
    c, _, _ = world
    c.app.dependency_overrides.clear()  # type: ignore[attr-defined]
    signed_out = read(c, "/api/dm/threads")
    assert signed_out.status_code == 401  # type: ignore[attr-defined]
    assert signed_out.headers["access-control-allow-origin"] == ORIGIN  # type: ignore[attr-defined]
    c.app.dependency_overrides[current_principal] = lambda: OWNER  # type: ignore[attr-defined]
    refusals = (
        c.get("/api/tickets", headers={"origin": ORIGIN}),
        c.get("/api/events?types=ticket.created", headers={"origin": ORIGIN}),
        c.get("/api/events/stream", headers={"origin": ORIGIN}),
        c.get("/api/dm/threads", headers={"origin": ORIGIN, "authorization": "Bearer chl_x"}),
        c.get("/api/dm/threads", headers={"origin": "http://127.0.0.1:5181"}),
        c.post(
            "/api/dm/threads/loop-lead/messages",
            headers={"origin": ORIGIN},
            json={"body": plain_doc("never"), "clientId": "c9"},
        ),
        c.options("/api/dm/threads", headers={"origin": ORIGIN}),
        c.get("/api/dm/threads", headers={"origin": ORIGIN + "/"}),  # the raw Origin, byte for byte
        c.get("/api/dm/threads", headers={"origin": ORIGIN + "///"}),
        c.get("/api%2Fdm%2Fthreads", headers={"origin": ORIGIN}),  # any percent-encoding
        c.get("/api/dm/threads/cl%2Dlead/messages", headers={"origin": ORIGIN}),
        # a name the server never gives an agent (one character, 33): the route list does not take it
        c.get("/api/dm/threads/a/messages", headers={"origin": ORIGIN}),
        c.get("/api/dm/threads/" + "a" * 33 + "/messages", headers={"origin": ORIGIN}),
    )
    for refused in refusals:
        assert refused.status_code == 403, refused.request.url
        assert not any(k.startswith("access-control") for k in refused.headers)
        assert "origin" in refused.headers["vary"].lower()


def test_the_events_poll_is_forced_to_the_chat_events_and_a_small_page() -> None:
    both = b"types=dm.created%2Cdm.answered"
    assert both in (world_events_query(b"") or b"")
    assert world_events_query(b"types=dm.answered&limit=500") == (
        b"types=dm.answered&limit=50"
    )  # a subset is fine, the page is at most 50
    assert world_events_query(b"types=dm.created,ticket.moved") is None  # any other type: refused
    assert b"limit=7" in (world_events_query(b"limit=7&after=3") or b"")
    assert world_events_query(b"limit=" + b"9" * 5000) == (  # never an uncaught error
        b"types=dm.created%2Cdm.answered&limit=50"
    )


@pytest.mark.parametrize(
    "value",
    ["*", "http://127.0.0.1", "http://example.com:5180", "https://127.0.0.1:5180",
     "http://127.0.0.1:5180/x", f"{ORIGIN},{ORIGIN}", "http://127.0.0.1:99999"],
)  # fmt: skip
def test_a_world_origin_that_is_not_one_loopback_origin_stops_the_start(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(world_origin=value)
    assert Settings(world_origin="").world_origin == ""
    with pytest.raises(ValidationError):  # the origin that only reads is never also an allowed one
        Settings(world_origin=ORIGIN, allowed_origins=[ORIGIN + "/"])
    assert Settings(world_origin="http://localhost:5180").world_origin == "http://localhost:5180"


def test_with_the_setting_empty_nothing_is_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHL_AGENT_HOME", str(tmp_path))
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    with TestClient(create_app(settings), base_url="http://localhost") as c:
        c.app.dependency_overrides[current_principal] = lambda: OWNER  # type: ignore[attr-defined]
        answer = c.get("/api/dm/threads", headers={"origin": ORIGIN})
        assert answer.status_code == 403 and "vary" not in answer.headers  # off: as it always was
        assert "vary" not in c.get("/api/auth/me").headers
