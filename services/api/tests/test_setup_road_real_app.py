"""What a person's `crewhub setup` asks the REAL server on a fresh generic install (CL-268 piece 3; the proof is a builder's, turned green by the first-lane rule).

A fresh generic seed (CHL_LEAD_NAME, CHL_LEAD_SESSION, CHL_OWNER_USER_ID), a human admin, the seeded lead's ADMIN key registered, and that key as the
Bearer: exactly the requests the setup road makes for the lead and for the postman. Each status and code is asserted as the server answers today.
"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_HOME
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.domain.agent_validation import agent_home
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
KEY = "chl_" + "A" * 43


@pytest.fixture
def road(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, dict[str, str]]]:
    monkeypatch.setenv("CHL_LEAD_NAME", "atlas")
    monkeypatch.setenv("CHL_AGENT_HOME", TEST_HOME)  # a generic install must say its home (CL-280)
    monkeypatch.setenv("CHL_LEAD_SESSION", "s1")
    monkeypatch.setenv("CHL_OWNER_USER_ID", "admin")
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=GENERIC,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as client:
        db = app.state.chl.db
        now = now_iso()
        with db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('admin', 'user', 'Admin', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES ('admin', 'admin', ?)",
                (now,),
            )
        AgentKeys(db).register("atlas", KEY, scope="admin")
        yield client, {"authorization": f"Bearer {KEY}", "origin": settings.public_url}


def test_the_requests_setup_makes_with_the_leads_admin_key(
    road: tuple[TestClient, dict[str, str]],
) -> None:
    client, headers = road
    lane = {
        "session": "s1",
        "pane": "w1:p1",
        "kind": "claude",
        "accountId": 1,
        "model": "opus",
        "effort": "medium",
        "cwd": agent_home() + "/work",
    }
    seen = {}
    for label, method, path, body in (
        ("find the crewhub lead", "GET", "/api/agents", None),
        ("the lead's keys", "GET", "/api/agents/atlas/keys", None),
        ("the lead's lane", "PUT", "/api/agents/atlas/lane", lane),
        ("the postman's keys", "GET", "/api/agents/postman/keys", None),
        ("the postman's lane", "PUT", "/api/agents/postman/lane", lane),
    ):
        got = client.request(method, path, json=body, headers=headers)
        seen[label] = (got.status_code, (got.json().get("error") or {}).get("code"))
    assert seen == {
        "find the crewhub lead": (200, None),
        "the lead's keys": (200, None),
        "the lead's lane": (
            200,
            None,
        ),  # CL-268 first-lane rule: its own FIRST lane, on a database born fresh
        "the postman's keys": (200, None),
        "the postman's lane": (
            200,
            None,
        ),  # CL-268 first-lane rule: the router `postman`, its FIRST lane
    }, seen


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_setups_whole_road_against_the_real_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person's `crewhub setup` end to end: the REAL app (fresh generic seed with a chosen lead and session, a human admin, the lead's admin key and both
    agents' own keys registered) and the fake herdr. One workspace; the lead's and the postman's FIRST lane accepted (audit `lanes.first` twice); both
    starts proven by the AGENT-scope key's last use; a second run writes no lane; a gone pane with a lane row is the lead-start road."""
    from test_setup_space import POSTMAN, World

    monkeypatch.setenv("CHL_LEAD_NAME", "atlas")
    monkeypatch.setenv(
        "CHL_AGENT_HOME", str(tmp_path / "home")
    )  # a generic install must say its home (CL-280); a real folder, the test makes the lead folder in it
    monkeypatch.setenv("CHL_LEAD_SESSION", "s1")
    monkeypatch.setenv("CHL_OWNER_USER_ID", "admin")
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=GENERIC,
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as client:
        db = app.state.chl.db
        now = now_iso()
        with db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('admin', 'user', 'Admin', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES ('admin', 'admin', ?)",
                (now,),
            )
        own = {"atlas": "chl_" + "B" * 43, POSTMAN: "chl_" + "C" * 43}
        keys = AgentKeys(db)
        keys.register("atlas", KEY, scope="admin")
        for name, key in own.items():
            keys.register(name, key)
        (tmp_path / "world").mkdir()
        world = World(
            tmp_path / "world", monkeypatch, sessions={"s1": {}}, lead="atlas", stub=False
        )
        crewhub = world.crewhub
        admin = {"authorization": f"Bearer {KEY}", "origin": settings.public_url}
        touched: set[str] = set()

        class RealAdmin:
            """The CLI's AdminApi, answered by the real app. An agent that runs in the fake herdr 'runs `crewhub me`' with ITS OWN key before its keys are listed."""

            def __init__(self, *_a: object, **_k: object) -> None:
                pass

            def request(self, method: str, path: str, body: object = None) -> object:
                parts = path.split("/")
                if (
                    method == "GET"
                    and path.endswith("/keys")
                    and parts[3] in own
                    and parts[3] not in touched
                    and world.api.started(parts[3])
                ):
                    touched.add(parts[3])
                    assert (
                        client.get(
                            "/api/auth/me", headers={"authorization": f"Bearer {own[parts[3]]}"}
                        ).status_code
                        == 200
                    )
                got = client.request(method, path, json=body, headers=admin)
                if got.status_code >= 400:
                    error = got.json().get("error", {})
                    raise crewhub.CliError(
                        f"{error.get('code')}: {error.get('message')}",
                        crewhub.EXIT_ERROR,
                        None,
                        got.status_code,
                    )
                return got.json()

        monkeypatch.setattr(crewhub, "AdminApi", RealAdmin)
        home_work = Path(agent_home()) / "work"
        home_work.mkdir(
            parents=True, exist_ok=True
        )  # the lead's folder: the skill goes into its .claude/skills

        def audits(action: str) -> int:
            return int(
                db.query_one("SELECT count(*) AS n FROM audit_entries WHERE action = ?", (action,))[
                    "n"
                ]
            )

        steps = world.setup(cwd=home_work)
        assert [s["answer"] for s in steps if s["answer"] != "ok"] == [], steps
        assert [m["call"] for m in world.config()["created"]] == ["workspace create", "pane split"]
        assert audits("lanes.first") == 2 and audits("lanes.upsert") == 0
        used = db.query(
            "SELECT agent_id FROM agent_keys WHERE scope = 'agent' AND last_used_at IS NOT NULL ORDER BY agent_id"
        )
        assert (
            [r["agent_id"] for r in used] == ["atlas"]
        )  # the lead's OWN key use was on top of its reply; the postman is proven by its reply alone (its key is not asked)

        again = world.setup(
            cwd=home_work
        )  # second run: both listed, nothing created, no lane written
        assert all(s["answer"] in ("ok", "already_running") for s in again)
        assert (
            len(world.config()["created"]) == 2
            and audits("lanes.first") == 2
            and audits("lanes.upsert") == 0
        )

        config = world.config()  # the lead's pane is gone, its lane row exists: the first-lane door is closed, setup points at the lead-start road
        del config["sessions"]["s1"]["atlas"]
        (world.fake / "config.json").write_text(json.dumps(config))
        gone = world.setup(cwd=home_work)
        assert gone[-1]["answer"] == "lane_exists" and "crewhub lead start" in gone[-1]["detail"]
        assert (
            len(world.config()["created"]) == 2
            and audits("lanes.first") == 2
            and audits("lanes.upsert") == 0
        )
