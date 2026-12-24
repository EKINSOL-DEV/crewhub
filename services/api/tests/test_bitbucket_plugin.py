"""CL-259 step 5 (C), in memory, the REAL app with the plugin from the repo's `plugins/bitbucket` and a fake host client that answers the task with a host key made in the test: the
list, each word as its state, who may couple the project, the plugin off, one open task, project B never sees project A's repository, and the kept answer that survives a
failed refresh. CL-768: the plugin asks THIS computer (the install's working host); nobody picks a machine and `p_bitbucket_machine` is never written."""

import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.auth.permission_roles import ROLES
from crewhub_loops.domain import held_roles, project_access, role_asks
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.usefixtures(
    "bitbucket_only_schema"
)  # CL-875: its apps load only the bitbucket plugin; conftest builds that route set's schema once per worker, in the setup
ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
MEMBER = Principal(
    id="member-a", kind="user", display_name="Member A", via="session", role="member"
)  # CL-752: the tests' seed member, by role
KEY = "chh_" + "T" * 43
A, B = "crewhub-loops", "acme-ops"
OLD = "2020-01-01T00:00:00.000Z"


def pr(n: int, title: str) -> dict[str, Any]:
    return {"id": n, "title": title, "author": "Member A", "source": f"feat-{n}", "target": "main", "state": "OPEN",
            "created": "2026-10-07T10:00:00Z", "updated": "2026-10-07T11:00:00Z", "url": f"https://bitbucket.org/ws/ra/pull-requests/{n}"}  # fmt: skip


class World:
    def __init__(self, client: TestClient, origin: str) -> None:
        self.client, self.origin = client, origin
        self.db = client.app.state.chl.db  # type: ignore[attr-defined]
        self.host, _, _ = HostKeys(self.db).enroll("mac", host_key_digest(KEY), local=True)
        self.who = ADMIN
        client.app.dependency_overrides[current_principal] = lambda: self.who  # type: ignore[attr-defined]
        for slug in (A, B):
            self.switch_on(slug)

    def as_(self, who: Principal) -> "World":
        self.who = who
        return self

    def switch_on(self, slug: str) -> None:
        was, self.who = self.who, ADMIN
        seen = self.client.get(f"/api/plugins?project={slug}").json()["plugins"]
        revision = next(p["revision"] for p in seen if p["id"] == "bitbucket")
        r = self.client.put(
            f"/api/projects/{slug}/plugins/bitbucket", json={"enabled": True, "revision": revision}
        )
        assert r.status_code == 200, r.text
        self.who = was

    def call(self, method: str, path: str, **kw: Any) -> Any:
        return self.client.request(
            method, f"/api/plugins/bitbucket{path}", headers={"origin": self.origin}, **kw
        )

    def couple(self, slug: str = A, repo: str = "ra") -> None:
        got = self.as_(ADMIN).call(
            "PUT", f"/projects/{slug}/repo", json={"workspace": "ws", "repo": repo}
        )
        assert got.status_code == 200, got.text

    def report_twg(self, installed: bool | None) -> None:
        body: dict[str, Any] = {"v": 2, "seq": 1, "observedAt": now_iso(), "doctorVersion": "crewhub-cli", "host": {"label": "mac", "os": "darwin", "arch": "arm64"},
                                "herdr": {"installed": False}, "docker": {"installed": False}, "tailscale": {"installed": False}, "tools": [], "folders": []}  # fmt: skip
        if installed is not None:
            body["twg"] = {"installed": installed}
        got = self.client.put(
            f"/api/hosts/{self.host}/report",
            json=body,
            headers={"authorization": f"Bearer {KEY}", "origin": self.origin},
        )
        assert got.status_code in (200, 204), got.text

    def machine_answers(self, word: str, prs: list[dict[str, Any]] | None = None) -> None:
        headers = {"authorization": f"Bearer {KEY}", "origin": self.origin}
        tasks = self.client.get(f"/api/hosts/{self.host}/tasks", headers=headers).json()["tasks"]
        assert len(tasks) == 1, tasks
        body: dict[str, Any] = {"word": word, "version": 1}
        if word == "ok":
            body["result"] = {"pullRequests": prs or []}
        got = self.client.post(
            f"/api/hosts/{self.host}/tasks/{tasks[0]['id']}/answer", json=body, headers=headers
        )
        assert got.status_code == 204, got.text

    def get_prs(self, slug: str = A, who: Principal | None = None) -> dict[str, Any]:
        got = self.as_(who or MEMBER).call("GET", f"/projects/{slug}/pull-requests")
        assert got.status_code == 200, got.text
        return got.json()

    def age(self) -> None:
        """Everything the plugin kept is older than 30 s."""
        with self.db.write() as conn:
            conn.execute(
                "UPDATE p_bitbucket_last SET asked_at = ?, last_word_at = ?, kept_at = CASE WHEN kept_at IS NULL THEN NULL ELSE ? END",
                (OLD, OLD, OLD),
            )

    def tasks(self) -> int:
        return int(self.db.query_one("SELECT count(*) AS n FROM host_tasks")["n"])


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    plugins = tmp_path / "plugins"
    shutil.copytree(ROOT / "plugins" / "bitbucket", plugins / "bitbucket")
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=ROOT / "config",
        plugins_dir=plugins,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as client:
        yield World(client, settings.public_url)


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_two_pull_requests_become_the_list_and_nothing_is_asked_twice(world: World) -> None:
    world.report_twg(True)
    world.couple()
    first = world.get_prs()
    assert (
        first["coupled"]
        and first["taskOpen"]
        and first["pullRequests"] is None
        and first["thisComputer"] == {"twgInstalled": True}
    )
    assert world.get_prs()["taskOpen"] and world.tasks() == 1  # a second look: the same open task
    world.machine_answers("ok", [pr(44, "Fix it"), pr(45, "<b>Markup stays text</b>")])
    done = world.get_prs()
    assert not done["taskOpen"] and done["lastWord"] == "ok" and done["keptAt"]
    assert [p["title"] for p in done["pullRequests"]] == ["Fix it", "<b>Markup stays text</b>"]
    assert (
        world.get_prs()["pullRequests"] == done["pullRequests"] and world.tasks() == 1
    )  # fresh: no new ask
    assert (
        world.as_(MEMBER).call("POST", f"/projects/{A}/refresh").json()["taskOpen"] is False
    )  # too soon after an answer for a refresh by hand? 5 s gap
    world.age()
    assert (
        world.as_(MEMBER).call("POST", f"/projects/{A}/refresh").json()["taskOpen"] is True
        and world.tasks() == 2
    )
    assert world.db.query_one("SELECT count(*) AS n FROM p_bitbucket_machine")["n"] == 0, (
        "CL-768: nothing writes the old machine choice"
    )


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_each_word_is_a_state_and_the_kept_list_survives_a_failed_refresh(world: World) -> None:
    world.report_twg(True)
    world.couple()
    world.get_prs()
    world.machine_answers("ok", [pr(44, "Kept")])
    assert world.get_prs()["lastWord"] == "ok"
    for word in (
        "no_twg",
        "not_signed_in",
        "timeout",
        "too_big",
        "failed",
        "unknown_task",
        "bad_values",
    ):
        world.age()
        assert world.get_prs()["taskOpen"]
        world.machine_answers(word)
        seen = world.get_prs()
        assert seen["lastWord"] == word and not seen["taskOpen"], word
        assert [p["title"] for p in seen["pullRequests"]] == ["Kept"], (
            word
        )  # the kept answer survives
    world.age()
    world.get_prs()
    with world.db.write() as conn:  # nobody answered in time
        conn.execute("UPDATE host_tasks SET requested_at = ? WHERE state <> 'answered'", (OLD,))
    gone = world.get_prs()
    assert gone["lastWord"] == "expired" and [p["title"] for p in gone["pullRequests"]] == ["Kept"]


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_only_an_admin_couples_and_nobody_sees_a_list_an_id_or_a_label_of_a_computer(
    world: World,
) -> None:
    assert (
        world.as_(MEMBER)
        .call("PUT", f"/projects/{A}/repo", json={"workspace": "ws", "repo": "ra"})
        .status_code
        == 403
    )
    assert (
        world.as_(ADMIN)
        .call("PUT", f"/projects/{A}/repo", json={"workspace": "-x", "repo": "ra"})
        .status_code
        == 400
    )  # the core's name rule
    assert (
        world.as_(ADMIN)
        .call("PUT", f"/projects/{A}/repo", json={"workspace": "ws", "repo": "a/b"})
        .status_code
        == 400
    )
    for who in (ADMIN, MEMBER):  # CL-768: the machine choice is gone, for an admin too
        assert (
            world.as_(who)
            .call("PUT", f"/projects/{A}/machine", json={"hostId": world.host})
            .status_code
            == 405
        )
    world.report_twg(False)
    admin = world.as_(ADMIN).call("GET", f"/projects/{A}/machine").json()
    member = world.as_(MEMBER).call("GET", f"/projects/{A}/machine").json()
    assert admin == {"thisComputer": {"twgInstalled": False}, "canChange": True}
    assert member == {"thisComputer": {"twgInstalled": False}, "canChange": False}
    assert world.host not in str(admin) + str(member) and "mac" not in str(admin) + str(member)


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_the_plugin_off_for_a_project_is_refused_and_twg_missing_asks_nothing(world: World) -> None:
    was, world.who = world.who, ADMIN
    revision = next(
        p["revision"]
        for p in world.client.get(f"/api/plugins?project={B}").json()["plugins"]
        if p["id"] == "bitbucket"
    )
    world.client.put(
        f"/api/projects/{B}/plugins/bitbucket", json={"enabled": False, "revision": revision}
    )
    world.who = was
    for method, path in (
        ("GET", "repo"),
        ("GET", "machine"),
        ("GET", "pull-requests"),
        ("POST", "refresh"),
    ):
        assert world.as_(MEMBER).call(method, f"/projects/{B}/{path}").status_code == 409, path
    world.report_twg(False)
    world.couple()
    seen = world.get_prs()
    assert (
        seen["thisComputer"]["twgInstalled"] is False
        and not seen["taskOpen"]
        and world.tasks() == 0
    )  # twg is known to be missing: nothing is asked
    # an older doctor says nothing: the task is asked and this computer's answer decides
    with world.db.write() as conn:
        conn.execute("UPDATE host_reports SET twg_installed = NULL")
    assert world.get_prs()["taskOpen"] and world.tasks() == 1


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_project_b_never_sees_project_a_not_even_through_busy(world: World) -> None:
    world.report_twg(True)
    world.couple(A, "secret-repo-of-a")
    world.couple(B, "repo-of-b")
    assert world.get_prs(A)["taskOpen"]
    busy = world.get_prs(B)
    assert busy["busy"] and not busy["taskOpen"] and busy["pullRequests"] is None
    assert (
        "secret-repo-of-a" not in str(busy) and world.tasks() == 1
    )  # the open task is A's; B got no value of it
    world.machine_answers("ok", [pr(1, "A's pull request")])
    assert world.get_prs(B)["pullRequests"] is None  # A's list is A's
    assert [p["title"] for p in world.get_prs(A)["pullRequests"]] == ["A's pull request"]
    assert (
        world.as_(MEMBER).call("GET", f"/projects/{B}/pull-requests").json()["busy"] is False
    )  # nothing open for B's turn, it asks for itself


def test_the_repo_asks_the_right_on_repositories_beside_the_admin(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-853: the role comes beside what the road asks today, so it lets in nobody new, also not
    with every role there is."""
    asked: list[str] = []
    ask = role_asks.ask

    def listen(tx: Any, who: str, action: str, project: str, **more: Any) -> None:
        asked.append(action)
        ask(tx, who, action, project, **more)

    monkeypatch.setattr(role_asks, "ask", listen)
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    monkeypatch.setattr(held_roles, "_held", lambda *_: ROLES)
    lead = Principal(
        id="web-lead",
        kind="agent",
        display_name="web-lead",
        via="key",
        agent_role="lead",
        key_scope="agent",
    )
    body = {"workspace": "ws", "repo": "ra"}
    agent = replace(lead, id="web-helper", agent_role=None)
    for who, status in ((MEMBER, 403), (lead, 403), (agent, 403), (ADMIN, 200)):
        got = world.as_(who).call("PUT", f"/projects/{A}/repo", json=body)
        assert got.status_code == status, got.text
        kept = world.db.query_one("SELECT repo FROM p_bitbucket_repos")
        assert (kept is not None) == (status == 200)
    assert asked == ["project.repos"]
