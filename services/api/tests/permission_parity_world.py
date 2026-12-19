"""CL-850 (part A): the world of the permission parity test, in memory through the real app.

One module-scoped app (`make_client`), one project every probe works in (`PROJECT`), and one
principal per catalogue caller kind. A probe is a function that sends ONE real request as a given
principal and returns the response; `refused` says whether the real guard refused the CALLER (401
or 403), as opposed to a request that passed the guards and then failed on its own validation or
state (400, 404, 409, 422), which is not a refusal of the caller.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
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


# The app's own workers and files that building the world would start or write (test rule 2): the
# permission observer's database and thread, the write-boundary record's thread (its database is
# already in memory, `conftest.record_in_memory_for_module_app`), the uploads janitor's thread, the
# device-cookie key file and the plugin-secrets key file. Each key is generated here, in memory, once
# per world (never a real key). Left: the uploads folder and its `.tmp` (two empty folders the
# upload store makes at start; a probe that uploads writes there).
@contextlib.contextmanager
def in_memory() -> Iterator[None]:
    from crewhub_loops.api.routers import events
    from crewhub_loops.auth import setup as auth_setup
    from crewhub_loops.auth.permission_observer import Observer
    from crewhub_loops.auth.write_boundary_record import Recorder
    from crewhub_loops.plugins import secrets as plugin_secrets
    from crewhub_loops.uploads.janitor import Janitor

    device_key = os.urandom(32)
    secrets_key = plugin_secrets.Key(os.urandom(32))
    with contextlib.ExitStack() as stack:
        mp = stack.enter_context(pytest.MonkeyPatch.context())
        for worker in (Observer, Recorder, Janitor):
            mp.setattr(worker, "start", lambda self: None)
        for module in (auth_setup, events):
            mp.setattr(module, "load_or_create_key", lambda state_dir: device_key)
        mp.setattr(plugin_secrets, "read_key_file", lambda path: ("ready", secrets_key))
        yield


# The test client's own threads (its event loop's portal and that loop's worker pool): not the app's.
CLIENT_THREADS = ("asyncio-portal-", "AnyIO worker thread")


@dataclass(frozen=True)
class Process:
    """What the test process holds at one moment: its threads and its open regular files."""

    threads: frozenset[int]
    files: frozenset[tuple[int, int]]


def process_now() -> Process:
    import stat
    import threading

    fd_dir = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
    files = set()
    for name in os.listdir(fd_dir):
        try:
            info = os.fstat(int(name))
        except OSError:  # the listing's own descriptor, closed by now
            continue
        if stat.S_ISREG(info.st_mode):
            files.add((info.st_dev, info.st_ino))
    return Process(frozenset(t.ident or 0 for t in threading.enumerate()), frozenset(files))


@dataclass(frozen=True)
class Built:
    """What building the world left: new threads (by name), new open files, the folder's entries."""

    threads: tuple[str, ...]
    open_files: int
    folder: tuple[str, ...]


def built_since(before: Process, folder: Path) -> Built:
    import threading

    after = process_now()
    names = sorted(
        t.name
        for t in threading.enumerate()
        if (t.ident or 0) not in before.threads and not t.name.startswith(CLIENT_THREADS)
    )
    entries = sorted(
        str(p.relative_to(folder)) + ("/" if p.is_dir() else "") for p in folder.rglob("*")
    )
    return Built(tuple(names), len(after.files - before.files), tuple(entries))


def make_client(tmp: Path) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "uploads",
        config_dir=CONFIG,
        plugin_secrets_key_file=tmp / "plugin-secrets.key",  # never made: `in_memory` gives the key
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
        yield c  # the second admin and the rule's label are made by the first request that needs them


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
    built: Built | None = None  # what building this world left behind (`built_since`)
    seeded: set[str] = field(
        default_factory=set
    )  # the world's seeds made so far, each by the first request that needs it (not at the start)

    def send(self, who: Principal, method: str, url: str, **kw: Any) -> Any:
        if who.id == ADMIN2.id and "admin2" not in self.seeded:
            made = self.admin(
                "POST", "/api/users", json={"id": ADMIN2.id, "displayName": "B", "role": "admin"}
            )
            assert made.status_code == 201, made.text
            self.seeded.add("admin2")
        as_(self.client, who)
        return self.client.request(method, url, **kw)

    def admin(self, method: str, url: str, **kw: Any) -> Any:
        return self.send(WHO["admin"], method, url, **kw)

    def label(self, name: str) -> None:
        """A global label, made once."""
        if f"label:{name}" not in self.seeded:
            made = self.admin("POST", "/api/labels", json={"name": name, "color": "coral"})
            assert made.status_code == 201, made.text
            self.seeded.add(f"label:{name}")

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
