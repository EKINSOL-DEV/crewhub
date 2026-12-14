"""CL-525: a person folds a card of the ticket page's side column and sees it again; nobody else does; an agent is refused; an unknown card is refused."""

from pathlib import Path

from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

CONFIG = Path(__file__).resolve().parents[3] / "config"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
MEMBER = Principal(
    id="member-c", kind="user", display_name="Member C", via="session", role="member"
)
LEAD = Principal(
    id="loop-lead", kind="agent", display_name="loop-lead", via="key", agent_role="lead"
)


def test_panel_prefs(tmp_path: Path) -> None:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as c:

        def act_as(p: Principal) -> None:
            app.dependency_overrides[current_principal] = lambda: p

        act_as(OWNER)
        assert c.get("/api/me/panels").json() == {"panels": {}}
        assert c.put("/api/me/panels/ticket.latest", json={"folded": True}).json() == {
            "panels": {"ticket.latest": True}
        }
        assert c.put("/api/me/panels/plugin:git:git", json={"folded": True}).status_code == 200
        assert c.put("/api/me/panels/ticket.latest", json={"folded": False}).json()["panels"] == {
            "ticket.latest": False,
            "plugin:git:git": True,
        }
        assert c.put("/api/me/panels/ticket.nope", json={"folded": True}).status_code == 400
        assert c.put("/api/me/panels/plugin:git:nope", json={"folded": True}).status_code == 400
        act_as(MEMBER)
        assert c.get("/api/me/panels").json() == {"panels": {}}
        act_as(LEAD)
        assert c.get("/api/me/panels").status_code == 403
        assert c.put("/api/me/panels/ticket.latest", json={"folded": True}).status_code == 403
