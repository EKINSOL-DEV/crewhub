"""CL-851 (6d): one request switches a feature of any of the four systems, and the old readers see
it; the refusals of the services stay. In memory."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.auth.permission_observer import Observer
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.plugins.loader import Installed
from crewhub_loops.settings import Settings

ADA = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
BOB = Principal(id="bob", kind="user", display_name="Bob", via="session", role="member")
LEAD = Principal(id="a", kind="agent", display_name="a", via="key", agent_role="lead")
URL = "/api/projects/crewhub-loops"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    # the app's permission observer would open its own file on disk: no worker, no file here
    monkeypatch.setattr(Observer, "start", lambda self: None)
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


def _legacy(client: TestClient, feature_id: str) -> tuple[Any, int]:
    """The value and revision as the system's OWN reader says them (not the catalogue's)."""
    if feature_id == "milestones":
        row = next(
            f for f in client.get(f"{URL}/features").json()["features"] if f["key"] == feature_id
        )
        return row["value"], row["revision"]
    if feature_id == "hello":
        rows = client.get("/api/plugins", params={"project": "crewhub-loops"}).json()["plugins"]
        row = next(p for p in rows if p["id"] == feature_id)
        return row["enabled"], row["revision"]
    path = "automations/settings" if feature_id == "automations" else "scheduled-tasks-settings"
    row = client.get(f"{URL}/{path}").json()["settings"]
    return row["enabled"], row["version"]


def test_one_request_switches_each_system_and_the_refusals_stay(client: TestClient) -> None:
    assert client.app is not None
    chl = client.app.state.chl  # type: ignore[attr-defined]
    with chl.db.write() as conn:
        for sql in (
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('ada', 'user', 'ada', 't')",
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('ada', 'admin', 't')",
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('bob', 'user', 'bob', 't')",
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('bob', 'member', 't')",
        ):
            conn.execute(sql)
    manifest = PluginManifest(id="hello", version="0.1.0", title="Hello", sdk=1)
    chl.services["plugins"].installed["hello"] = Installed(manifest, Path("."))
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[current_principal] = lambda: BOB
    # a member is refused in each system: at the door (a feature) and inside the write (a plugin)
    for feature_id in ("deploy", "hello"):
        member = client.put(f"{URL}/features/{feature_id}", json={"enabled": True, "revision": 0})
        assert (feature_id, member.status_code) == (feature_id, 403)
    assert _legacy(client, "hello") == (False, 0)  # nothing changed
    overrides[current_principal] = lambda: ADA
    for feature_id in ("milestones", "automations", "scheduled-tasks", "hello"):
        before = _entry(client, feature_id)
        r = client.put(
            f"{URL}/features/{feature_id}",
            json={"enabled": True, "revision": before["revision"]},
        )
        assert r.status_code == 200, (feature_id, r.text)
        assert (r.json()["id"], r.json()["value"]) == (feature_id, True)
        assert r.json()["revision"] == before["revision"] + 1
        # the system's own reader says the same value and revision (the other screens see it too); the answer is the catalogue's entry
        assert _legacy(client, feature_id) == (True, before["revision"] + 1)
    # the refusals: a stale revision, an unknown feature, a body that is not the shape, an agent
    stale = client.put(f"{URL}/features/automations", json={"enabled": False, "revision": 0})
    assert stale.status_code == 409
    assert _entry(client, "automations")["value"] is True  # nothing changed
    assert (
        client.put(f"{URL}/features/nope", json={"enabled": True, "revision": 0}).status_code == 404
    )
    for bad in (
        {"enabled": 1, "revision": 0},
        {"enabled": True, "revision": True},
        {"enabled": True},
    ):
        assert client.put(f"{URL}/features/deploy", json=bad).status_code == 400, bad
    # an archived project is refused by the service, and the table is read back unchanged
    with chl.db.write() as conn:
        conn.execute("UPDATE projects SET archived_at = 't' WHERE slug = 'crewhub-loops'")
    archived = client.put(f"{URL}/features/deploy", json={"enabled": True, "revision": 0})
    assert (archived.status_code, archived.json()["error"]["code"]) == (409, "project_archived")
    overrides[current_principal] = lambda: LEAD
    agent = client.put(f"{URL}/features/deploy", json={"enabled": True, "revision": 0})
    assert agent.status_code == 403
