"""CL-850: who may read the permission catalogue. In memory: the real router, the real guards, a swapped caller."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import install_error_handlers
from crewhub_loops.api.routers import permissions
from crewhub_loops.auth import permission_roles
from crewhub_loops.auth.deps import Principal, bound_principal, current_principal

URL = "/api/permissions/catalogue"
CALLERS = {
    "admin": Principal(id="u_admin", kind="user", display_name="A", via="session", role="admin"),
    "member": Principal(id="u_member", kind="user", display_name="M", via="session", role="member"),
    "agent": Principal(id="ag_x", kind="agent", display_name="x", via="key", agent_role="lead"),
    "admin_key": Principal(
        id="ag_y", kind="agent", display_name="y", via="key", agent_role="lead", key_scope="admin"
    ),
}


def test_the_note_about_the_standard_roles_is_true_wherever_the_switch_stands() -> None:
    said = permission_roles.as_json()
    assert said["proposed"] is False
    for words in ("refuse nothing while the project roles are off or on Log", "on, they decide"):
        assert words in str(said["note"])


def test_the_catalogue_is_for_a_human_admin_only() -> None:
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(permissions.router)
    who: dict[str, Principal] = {}
    app.dependency_overrides[current_principal] = lambda: who["now"]
    client = TestClient(app)
    answers, messages = {}, {}
    for name, principal in CALLERS.items():
        who["now"] = principal
        got = client.get(URL)
        answers[name] = got.status_code
        messages[name] = (
            got.json().get("error", {}).get("message") if got.status_code != 200 else None
        )
    assert answers == {"admin": 200, "member": 403, "agent": 403, "admin_key": 403}
    assert messages["member"] == messages["agent"] == "Admin only"  # from `require_admin` itself
    # the admin-scope key is refused earlier, by `scoped_principal` (the URL is outside its scope): let it
    # reach the real guard too (only `bound_principal` swapped) and `require_admin` refuses it as well
    app.dependency_overrides.clear()
    app.dependency_overrides[bound_principal] = lambda: CALLERS["admin_key"]
    got = client.get(URL)
    assert got.status_code == 403 and got.json()["error"]["message"] == "Admin only"
