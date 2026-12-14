"""CL-283: `GET /api/agents` tells a human admin the home the agents' folders must lie in (`agentHome`, the value the server validates with), and nobody else: a member and an agent key
get null, so the web's folder fields can show a real path of this machine and no other reader learns it."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain.agent_validation import agent_home
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

ROOT = Path(__file__).resolve().parents[3]
ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
MEMBER = Principal(
    id="member-c", kind="user", display_name="Member C", via="session", role="member"
)
LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)


def test_only_a_human_admin_reads_the_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "Users" / "someone"
    home.mkdir(parents=True)
    monkeypatch.setenv("CHL_AGENT_HOME", str(home))
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=ROOT / "config",
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as client:
        seen = {}
        for who in (ADMIN, MEMBER, LEAD):
            app.dependency_overrides[current_principal] = lambda who=who: who
            got = client.get("/api/agents")
            assert got.status_code == 200, (who.id, got.text)
            seen[who.id] = got.json().get("agentHome")
        assert agent_home() == str(home)  # the value the server validates with
        assert seen == {
            OWNER_ID: str(home),
            "member-c": None,
            "loop-lead": None,
        }
