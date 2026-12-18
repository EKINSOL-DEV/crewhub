"""CL-851 (6d): one request switches a feature of any of the four systems, and the old readers see
it; the refusals of the services stay. In memory."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.plugins.loader import Installed
from crewhub_loops.settings import Settings

ADA = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
LEAD = Principal(id="a", kind="agent", display_name="a", via="key", agent_role="lead")
URL = "/api/projects/crewhub-loops"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=Path(__file__).resolve().parents[3] / "config",
        watchdog_mode="off",
    )
    with TestClient(
        create_app(settings), base_url="http://localhost", headers={"origin": settings.public_url}
    ) as c:
        yield c


def _entry(client: TestClient, feature_id: str) -> dict[str, Any]:
    rows = client.get(f"{URL}/feature-states").json()["entries"]
    return next(r for r in rows if r["id"] == feature_id)


def test_one_request_switches_each_system_and_the_refusals_stay(client: TestClient) -> None:
    assert client.app is not None
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        for sql in (
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('ada', 'user', 'ada', 't')",
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('ada', 'admin', 't')",
        ):
            conn.execute(sql)
    client.app.dependency_overrides[current_principal] = lambda: ADA  # type: ignore[attr-defined]
    ids = ["milestones", "automations", "scheduled-tasks"]
    for feature_id in ids:  # a feature, and the two settings switches
        before = _entry(client, feature_id)
        r = client.put(
            f"{URL}/features/{feature_id}",
            json={"enabled": True, "revision": before["revision"]},
        )
        assert r.status_code == 200, (feature_id, r.text)
        assert (r.json()["id"], r.json()["value"]) == (feature_id, True)
        assert r.json()["revision"] == before["revision"] + 1
        assert _entry(client, feature_id)["value"] is True  # the screen agrees with the answer
    # the old reader of a system says the same (the other screens see it too)
    assert client.get(f"{URL}/automations/settings").json()["settings"]["enabled"] is True
    manifest = PluginManifest(id="hello", version="0.1.0", title="Hello", sdk=1)
    client.app.state.chl.services["plugins"].installed["hello"] = Installed(manifest, Path("."))  # type: ignore[attr-defined]
    plugin = "hello"
    assert (
        client.put(f"{URL}/features/{plugin}", json={"enabled": True, "revision": 0}).status_code
        == 200
    )
    # the refusals: a stale revision, an unknown feature, a body that is not the shape, an agent
    stale = client.put(f"{URL}/features/automations", json={"enabled": False, "revision": 0})
    assert stale.status_code == 409
    assert _entry(client, "automations")["value"] is True  # nothing changed
    assert (
        client.put(f"{URL}/features/nope", json={"enabled": True, "revision": 0}).status_code == 404
    )
    assert client.put(f"{URL}/features/deploy", json={"enabled": 1, "extra": 1}).status_code == 400
    client.app.dependency_overrides[current_principal] = lambda: LEAD  # type: ignore[attr-defined]
    agent = client.put(f"{URL}/features/deploy", json={"enabled": True, "revision": 0})
    assert agent.status_code == 403
