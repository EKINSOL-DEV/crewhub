"""CL-291: GET /api/models answers the `models` array of config/models.json, nothing else of the file, and an empty list when the file is missing or odd."""

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_HOME
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
FILE = {
    "format": 1,
    "note": "must not leave",
    "programs": {"claude": {"version": "9"}},
    "models": [
        {
            "kind": "claude",
            "model": "opus",
            "label": "Opus",
            "efforts": ["low", "medium"],
            "secret": "x",
        },
        {"kind": "opencode", "model": "provider/model-1", "efforts": []},
        {"kind": "bash", "model": "rm", "efforts": []},  # not a program: left out
    ],
}


def get(tmp: Path, config: Path) -> dict:
    settings = Settings(
        state_dir=tmp, db_path=Path(":memory:"), uploads_dir=tmp / "uploads", config_dir=config,
        watchdog_mode="off",
    )  # fmt: skip
    app = create_app(settings)
    app.dependency_overrides[current_principal] = lambda: ADMIN
    with TestClient(app, base_url="http://localhost") as client:
        warm = client.get(
            "/api/models", headers={"origin": settings.public_url}
        )  # first call: lazy setup
        assert warm.status_code == 200
        reply = client.get("/api/models", headers={"origin": settings.public_url})
        assert reply.status_code == 200  # the end state only: the set's own ceiling guards time
        return reply.json()


EXPECTED = [
    {"kind": "claude", "model": "opus", "label": "Opus", "efforts": ["low", "medium"]},
    {"kind": "opencode", "model": "provider/model-1", "label": None, "efforts": []},
]


@pytest.mark.parametrize(
    "case",
    ["the folders file", "its own file comes first", "an unreadable file", "no file"],
)
def test_the_route_answers_the_files_list_and_nothing_else_of_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """CL-466: one test per case (four app starts in one test were 90 ms)."""
    monkeypatch.setenv("CHL_AGENT_HOME", TEST_HOME)  # the generic install asks for it
    config = tmp_path / "config"
    generic = config / "generic"  # the generic install: its file is the folder above
    shutil.copytree(GENERIC, generic)
    (config / "models.json").write_text(json.dumps(FILE))
    if case == "the folders file":
        want = EXPECTED
    elif case == "its own file comes first":
        (generic / "models.json").write_text(json.dumps({"models": EXPECTED[:1]}))
        want = EXPECTED[:1]
    elif case == "an unreadable file":
        (generic / "models.json").unlink(missing_ok=True)
        (config / "models.json").write_text("{not json")  # an empty list, never a 500
        want = []
    else:
        (generic / "models.json").unlink(missing_ok=True)
        (config / "models.json").unlink()
        want = []
    assert get(tmp_path, generic) == {"models": want}
