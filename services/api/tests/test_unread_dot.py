"""CL-524 S3: a ticket is unread for a PERSON when a comment of someone else (not a system line) is newer than their read mark; no mark is not new."""

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

CONFIG = Path(__file__).resolve().parents[3] / "config"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
MIA = Principal(id="mia", kind="user", display_name="Mia", via="session", role="member")
LEAD = Principal(id="loop-lead", kind="agent", display_name="loop-lead", via="key")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setenv("CHL_AGENT_HOME", tmp)
        settings = Settings(
            state_dir=Path(tmp),
            db_path=Path(":memory:"),
            uploads_dir=Path(tmp) / "uploads",
            config_dir=CONFIG,
            watchdog_mode="off",
        )
        with TestClient(create_app(settings), base_url="http://localhost") as c:
            with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
                conn.execute(
                    "INSERT INTO principals (id, kind, display_name, created_at)"
                    " VALUES ('mia', 'user', 'Mia', '2026-01-01T00:00:00.000Z')"
                )
                conn.execute(
                    "INSERT INTO users (principal_id, role, disabled, updated_at)"
                    " VALUES ('mia', 'member', 0, '2026-01-01T00:00:00.000Z')"
                )
            yield c


def test_a_ticket_is_unread_after_someone_elses_comment_until_the_mark_moves(
    client: TestClient,
) -> None:
    def as_(who: Principal) -> None:
        client.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]

    def flags(who: Principal, lst: bool = False) -> tuple[bool, bool]:
        as_(who)
        board = client.get("/api/board/crewhub-loops").json()
        card = next(t for c in board["columns"] for t in c["tickets"] if t["key"] == key)
        if not lst:  # the list is asked at the two moments that matter, the board every time
            return card["unread"], card["unread"]
        rows = client.get("/api/tickets", params={"project": "crewhub-loops"}).json()["tickets"]
        listed = next(t for t in rows if t["key"] == key)
        return card["unread"], listed["unread"]

    as_(OWNER)
    key = client.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "T", "kind": "task"}
    ).json()["ticket"]["key"]
    first = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "one"}).json()
    assert flags(OWNER) == (False, False)  # no mark is not new
    seq = client.get(f"/api/tickets/{key}/comments").json()["comments"][0]["seq"]
    assert first["comment"]["id"]
    client.post(f"/api/tickets/{key}/read", json={"upTo": seq})
    client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "mine"})  # own comment
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        tid = conn.execute("SELECT id FROM tickets WHERE key = ?", (key,)).fetchone()[0]
        conn.execute(
            "INSERT INTO comments (id, ticket_id, root_id, author_id, kind, system_code, body_json,"
            " body_text, created_at) VALUES ('cm_SYSTEM000001', ?, 'cm_SYSTEM000001', 'system',"
            ' \'system\', \'forwarded\', \'{"v":1,"system":{"code":"forwarded","lead":"loop-lead","detail":null}}\','
            " '', '2026-01-02T00:00:00.000Z')",
            (tid,),
        )
    assert flags(OWNER) == (False, False)  # her own comment and a system line do not count
    as_(MIA)
    client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "from Mia"})
    assert flags(OWNER, lst=True) == (True, True)
    assert flags(MIA) == (False, False)  # no mark of her own, and it is her comment
    as_(OWNER)
    newest = max(c["seq"] for c in client.get(f"/api/tickets/{key}/comments").json()["comments"])
    client.post(f"/api/tickets/{key}/read", json={"upTo": newest})
    assert flags(OWNER, lst=True) == (False, False)  # read again once the mark moves
    assert flags(LEAD) == (False, False)  # an agent never has a dot
