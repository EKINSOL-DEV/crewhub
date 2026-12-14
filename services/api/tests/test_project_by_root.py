"""CL-528: `GET /api/projects/by-root?folder=` is the owner's terminal login's read and nobody else's.
It answers ONE match `{slug, startState}` or null, never a list, never a path; two projects with one root
are a fixed 409. In memory: the app on `:memory:`, no real tool."""

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth import cli_logins as cl
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso, to_iso, utcnow
from owner_id import OWNER_ID

REPO_CONFIG = Path(__file__).resolve().parents[3] / "config"
OWNER = OWNER_ID
SESSION = "s" * 64
ROOT = "/home/me/work/web"


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    settings = Settings(
        state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "uploads",
        config_dir=REPO_CONFIG, watchdog_mode="off",
    )  # fmt: skip
    return create_app(settings)


def test_by_root_is_the_owner_logins_and_answers_one_match_or_none(app: FastAPI) -> None:
    with TestClient(app, base_url="http://localhost") as http:
        db = app.state.chl.db
        with db.write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sessions (token_hash, user_id, created_at, last_seen_at,"
                " expires_at) VALUES (?, ?, ?, ?, ?)",
                (SESSION, OWNER, now_iso(), now_iso(), to_iso(utcnow() + timedelta(days=30))),
            )
            ids = [r[0] for r in conn.execute("SELECT id FROM projects ORDER BY slug LIMIT 2")]
            conn.execute("UPDATE projects SET root_folder = ? WHERE id = ?", (ROOT, ids[0]))
            conn.execute(
                "INSERT INTO project_starts (project_id, owner, repo, state, created_by, created_at)"
                " VALUES (?, 'o', 'r', 'pending', ?, ?)",
                (ids[0], OWNER, now_iso()),
            )
        service = cl.CliLogins(db)
        _, code, _ = service.create_code(OWNER, SESSION, OWNER)
        _, token, _ = service.redeem(code, "laptop zsh", OWNER)
        header = {"authorization": f"Bearer {token}"}
        url = "/api/projects/by-root"

        slug = db.query_one("SELECT slug FROM projects WHERE id = ?", (ids[0],))["slug"]
        got = http.get(url, params={"folder": ROOT}, headers=header)
        assert got.status_code == 200
        assert got.json() == {
            "match": {"slug": slug, "startState": "pending"}
        }  # one match, no path
        # another folder (or a sub folder of it): none
        for other in ("/home/me/work/other", ROOT + "/sub"):
            assert http.get(url, params={"folder": other}, headers=header).json() == {"match": None}
        # the computer's resolved path of the folder (a link, /tmp vs /private/tmp): either value matches
        both = http.get(url, params={"folder": "/home/me/link/web", "real": ROOT}, headers=header)
        assert both.json() == {"match": {"slug": slug, "startState": "pending"}}
        neither = http.get(url, params={"folder": "/a/b", "real": "/c/d"}, headers=header)
        assert neither.json() == {"match": None}
        # not an absolute, plain folder: 400
        for bad in ("web", ROOT + "/../x", ROOT + "/"):
            assert http.get(url, params={"folder": bad}, headers=header).status_code == 400
        assert (
            http.get(url, params={"folder": ROOT, "real": "x"}, headers=header).status_code == 400
        )
        # two live projects with one root: a fixed refusal, never a list
        with db.write() as conn:
            conn.execute("UPDATE projects SET root_folder = ? WHERE id = ?", (ROOT, ids[1]))
        twice = http.get(url, params={"folder": ROOT}, headers=header)
        assert twice.status_code == 409 and twice.json()["error"]["code"] == "ambiguous_root"
        assert ROOT not in twice.text

        # an agent key (here: a lead, an admin) and the owner's web session are refused
        lead = Principal(
            id="loop-lead",
            kind="agent",
            display_name="loop-lead",
            via="key",
            agent_role="lead",
            operator=True,
        )
        app.dependency_overrides[current_principal] = lambda: lead
        refused = http.get(url, params={"folder": ROOT})
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "owner_only"
        owner = Principal(id=OWNER, kind="user", display_name="Owner", via="session", role="admin")
        app.dependency_overrides[current_principal] = lambda: owner
        assert http.get(url, params={"folder": ROOT}).status_code == 403
