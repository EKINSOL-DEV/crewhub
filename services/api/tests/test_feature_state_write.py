"""CL-851 (6d): one request switches a feature of any of the four systems, and the old readers see
it; the refusals of the services stay. In memory."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.auth.permission_observer import Observer
from crewhub_loops.auth.role_counts import RoleCounts
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.plugins.loader import Installed
from crewhub_loops.settings import Settings

ADA = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
BOB = Principal(id="bob", kind="user", display_name="Bob", via="session", role="member")
LEAD = Principal(id="a", kind="agent", display_name="a", via="key", agent_role="lead")
URL = "/api/projects/crewhub-loops"


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """One app for the module: the setup is paid once. The two tests keep to file order (the last
    one archives the project)."""
    tmp_path = tmp_path_factory.mktemp("feature-write")
    with pytest.MonkeyPatch.context() as mp, record_in_memory_for_module_app():
        # the app's permission observer would open its own file on disk: no worker, no file here
        mp.setattr(Observer, "start", lambda self: None)
        mp.setattr(RoleCounts, "start", lambda self: None)
        settings = Settings(
            state_dir=tmp_path,
            db_path=Path(":memory:"),
            uploads_dir=tmp_path / "uploads",
            config_dir=Path(__file__).resolve().parents[3] / "config",
            watchdog_mode="off",
        )
        with TestClient(
            create_app(settings),
            base_url="http://localhost",
            headers={"origin": settings.public_url},
        ) as c:
            assert c.app is not None
            chl = c.app.state.chl  # type: ignore[attr-defined]
            with chl.db.write() as conn:
                for sql in (
                    "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('ada', 'user', 'ada', 't')",
                    "INSERT INTO users (principal_id, role, updated_at) VALUES ('ada', 'admin', 't')",
                    "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('bob', 'user', 'bob', 't')",
                    "INSERT INTO users (principal_id, role, updated_at) VALUES ('bob', 'member', 't')",
                ):
                    conn.execute(sql)
            manifest = PluginManifest(id="hello", version="0.1.0", title="Hello", sdk=2)
            chl.services["plugins"].installed["hello"] = Installed(manifest, Path("."))
            yield c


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


def test_a_member_and_an_agent_are_refused(client: TestClient) -> None:
    assert client.app is not None
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    off = {"enabled": False, "revision": 0}
    overrides[current_principal] = lambda: BOB
    # a member is refused in each system: at the door (a feature) and inside the write (a plugin)
    for feature_id in ("deploy", "hello"):
        assert client.put(f"{URL}/features/{feature_id}", json=off).status_code == 403, feature_id
    overrides[current_principal] = lambda: LEAD  # an agent is refused at the door
    assert client.put(f"{URL}/features/deploy", json=off).status_code == 403


def test_one_request_switches_each_system_and_the_other_refusals_stay(client: TestClient) -> None:
    assert client.app is not None
    off = {"enabled": False, "revision": 0}
    client.app.dependency_overrides[current_principal] = lambda: ADA  # type: ignore[attr-defined]
    for feature_id in ("milestones", "automations", "scheduled-tasks", "hello"):
        # a feature never set: revision 0, and the write makes it 1
        r = client.put(f"{URL}/features/{feature_id}", json={"enabled": True, "revision": 0})
        assert r.status_code == 200, (feature_id, r.text)
        assert (r.json()["id"], r.json()["value"], r.json()["revision"]) == (feature_id, True, 1)
        # the system's own reader says the same value and revision (the other screens see it too)
        assert _legacy(client, feature_id) == (True, 1)
    # a stale revision, an unknown feature and a body that is not the shape; nothing changes
    assert client.put(f"{URL}/features/automations", json=off).status_code == 409
    assert _legacy(client, "automations") == (True, 1)
    assert client.put(f"{URL}/features/nope", json=off).status_code == 404
    for bad in (
        {"enabled": 1, "revision": 0},
        {"enabled": True, "revision": True},
        {"enabled": True},
    ):
        assert client.put(f"{URL}/features/deploy", json=bad).status_code == 400, bad
    # an archived project is refused by the service (last: it changes the project)
    with client.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE projects SET archived_at = 't' WHERE slug = 'crewhub-loops'")
    archived = client.put(f"{URL}/features/deploy", json=off)
    assert (archived.status_code, archived.json()["error"]["code"]) == (409, "project_archived")
