"""CL-850 (part A): the world of the permission parity test, in memory through the real app.

One module-scoped app (`make_client`), one project every probe works in (`PROJECT`), and one
principal per catalogue caller kind. A probe is a function that sends ONE real request as a given
principal and returns the response; `refused` says whether the real guard refused the CALLER (401
or 403), as opposed to a request that passed the guards and then failed on its own validation or
state (400, 404, 409, 422), which is not a refusal of the caller.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

CONFIG = Path(__file__).resolve().parents[3] / "config"
PROJECT = "acme-press"  # its designated lead (press-lead) is no operator
PROJECT_LEAD = "press-lead"
OPERATOR = "triage-lead"  # the operator flag; leads another project
MEMBER_AGENT = "catalog-lead"  # an ordinary agent, made a member of PROJECT
VAULT = "parity-vault"  # a test plugin that declares one secret: no files, no routes
OTHER_AGENT = "news-lead"  # an ordinary agent that is no member of PROJECT


def _agent(name: str, **kw: Any) -> Principal:
    return Principal(id=name, kind="agent", display_name=name, via="key", agent_role="lead", **kw)


# One principal per catalogue caller kind.
WHO: dict[str, Principal] = {
    "member": Principal(id="member-a", kind="user", display_name="A", via="session", role="member"),
    "admin": Principal(id=OWNER_ID, kind="user", display_name="O", via="session", role="admin"),
    "agent": _agent(MEMBER_AGENT),
    "designated_lead": _agent(PROJECT_LEAD),
    "operator": _agent(OPERATOR, operator=True),
    "router": Principal(
        id="postman", kind="agent", display_name="p", via="key", agent_role="router"
    ),
    "builder": Principal(
        id="build-reader",
        kind="agent",
        display_name="b",
        via="key",
        agent_role="probe",
        builder_reader=True,
    ),
    "reader": _agent("reader-x", reader=True),
    "admin_key": Principal(
        id="triage-lead",
        kind="agent",
        display_name="t",
        via="key",
        agent_role="lead",
        key_scope="admin",
    ),
    "service": Principal(
        id="team-probe", kind="agent", display_name="s", via="key", agent_role="probe"
    ),
}
OUTSIDER = _agent(OTHER_AGENT)
# the crewhub lead's own admin-scope key (the agent carries `is_crewhub_lead`, set in `make_client`)
CREWHUB_LEAD = Principal(
    id="tools-lead",
    kind="agent",
    display_name="t",
    via="key",
    agent_role="lead",
    key_scope="admin",
)
# a second human admin who is not the owner (the unfavourable state of every "the owner only" row)
ADMIN2 = Principal(id="admin-b", kind="user", display_name="B", via="session", role="admin")


def make_client(tmp: Path) -> Iterator[TestClient]:
    # generated here: a plugin secret is stored under it (never a real key)
    key = tmp / "plugin-secrets.key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o400)
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "uploads",
        config_dir=CONFIG,
        plugin_secrets_key_file=key,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost", headers={"origin": settings.public_url}) as c:
        with app.state.chl.db.write() as conn:  # an ordinary member agent of PROJECT
            conn.execute(
                "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
                f" SELECT '{MEMBER_AGENT}', id, '{OWNER_ID}', '2026-10-10T00:00:00Z'"
                f" FROM projects WHERE slug = '{PROJECT}'"
            )
        from crewhub_loops.domain import features

        state = app.state.chl  # the deploy feature on: ready-for-deploy checks it BEFORE the caller
        features.set_feature(
            state.db, state.bus, PROJECT, "deploy", True, revision=0, actor_id=OWNER_ID
        )
        with app.state.chl.db.write() as conn:
            conn.execute("UPDATE agents SET is_crewhub_lead = 1 WHERE principal_id = 'tools-lead'")
        from crewhub_loops.plugins.loader import Installed, PluginManifest

        manifest = PluginManifest(
            id=VAULT, version="0.1.0", title="Vault", sdk=1, secrets=["token"]
        )
        state.services["plugins"].installed[VAULT] = Installed(manifest, Path("."))  # type: ignore[attr-defined]
        as_(c, WHO["admin"])  # the second admin (the unfavourable state of the owner-only rows)
        made = c.post(
            "/api/users",
            json={"id": "admin-b", "displayName": "B", "role": "admin"},
        )
        assert made.status_code == 201, made.text
        label = c.post("/api/labels", json={"name": "board", "color": "coral"})  # a rule's label
        assert label.status_code == 201, label.text
        yield c


def as_(client: TestClient, who: Principal) -> None:
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[current_principal] = lambda: who


def refused(response: Any) -> bool:
    """The real guard refused the CALLER: 401 or 403."""
    return bool(response.status_code in (401, 403))


@dataclass
class World:
    client: TestClient
    mode: str = "log"  # the agent write boundary mode now set in the app
    versions: dict[str, int] = field(
        default_factory=dict
    )  # the version each ticket has (speeds the setup)
    features_on: set[tuple[str, str]] = field(
        default_factory=set
    )  # (project, feature) switched on by a probe's setup, so it is switched once

    def send(self, who: Principal, method: str, url: str, **kw: Any) -> Any:
        as_(self.client, who)
        return self.client.request(method, url, **kw)

    def admin(self, method: str, url: str, **kw: Any) -> Any:
        return self.send(WHO["admin"], method, url, **kw)

    def ticket(self, **extra: Any) -> str:
        made = self.admin("POST", "/api/tickets", json={"project": PROJECT, "title": "P", **extra})
        assert made.status_code == 201, made.text
        key = str(made.json()["ticket"]["key"])
        self.versions[key] = int(made.json()["ticket"]["version"])
        return key

    def version(self, key: str) -> int:
        if key not in self.versions:
            got = self.admin("GET", f"/api/tickets/{key}").json()["ticket"]["version"]
            self.versions[key] = int(got)
        return self.versions[key]

    def changed(self, key: str) -> None:
        """A request outside this class changed the ticket: its version is read again."""
        self.versions.pop(key, None)

    def move(self, key: str, status: str, who: Principal | None = None, **extra: Any) -> Any:
        got = self.send(
            who or WHO["admin"],
            "POST",
            f"/api/tickets/{key}/move",
            json={"status": status, "afterId": None, "version": self.version(key), **extra},
        )
        if got.status_code == 200:
            self.versions[key] = int(got.json()["ticket"]["version"])
        return got

    def planned(self) -> str:
        key = self.ticket()
        assert self.move(key, "planned").status_code == 200
        return key

    def in_progress(self) -> str:
        key = self.planned()
        assert self.move(key, "in_progress").status_code == 200
        return key

    def done(self) -> str:
        key = self.in_progress()
        assert self.move(key, "done").status_code == 200
        return key

    def patch(self, key: str, who: Principal, **fields: Any) -> Any:
        got = self.send(
            who,
            "PATCH",
            f"/api/tickets/{key}",
            json={"version": self.version(key), **fields},
        )
        if got.status_code == 200:
            self.versions[key] = int(got.json()["ticket"]["version"])
        return got


Probe = Callable[[World, Principal, str | None], Any]  # the state: a favourable name, or None
