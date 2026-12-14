"""CL-524: a person's read mark on a ticket, through the real app in memory: set, read back on the comments page, only for that person, never backward, and an agent cannot set it."""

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


def test_the_read_mark_is_a_persons_own_and_only_moves_forward(client: TestClient) -> None:
    def as_(who: Principal) -> None:
        client.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]

    as_(OWNER)
    ref = client.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "T", "kind": "task"}
    )
    key = ref.json()["ticket"]["key"]
    for text in ("one", "two", "three"):
        client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": text})
    page = client.get(f"/api/tickets/{key}/comments", params={"order": "newest"}).json()
    seqs = [c["seq"] for c in page["comments"]]
    assert page["readUpTo"] is None and len(seqs) == 3
    newest = max(seqs)
    assert client.post(f"/api/tickets/{key}/read", json={"upTo": newest}).json() == {
        "readUpTo": newest
    }
    assert (
        client.post(f"/api/tickets/{key}/read", json={"upTo": seqs[0]}).json()["readUpTo"] == newest
    )
    assert client.get(f"/api/tickets/{key}/comments").json()["readUpTo"] == newest
    assert client.post(f"/api/tickets/{key}/read", json={"upTo": newest + 1}).status_code == 400
    as_(MIA)  # another person has no mark
    assert client.get(f"/api/tickets/{key}/comments").json()["readUpTo"] is None
    as_(LEAD)  # an agent neither sets nor sees one
    assert client.post(f"/api/tickets/{key}/read", json={"upTo": newest}).status_code == 403
    assert client.get(f"/api/tickets/{key}/comments").json()["readUpTo"] is None
