"""CL-327 (the owner, the real desktop app): the app expects the first account to have the owner id 'owner', they typed 'chosen', and the page said a
fixed sentence without the reason. The server puts the expected id in the refusal's details, only AFTER the setup code was accepted (a wrong code
learns nothing), and the refusal consumes nothing. In memory, the real app, a fresh generic install."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_HOME
from crewhub_loops.api.main import create_app
from crewhub_loops.auth import setup_token
from crewhub_loops.settings import Settings

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"


def test_the_refusal_names_the_expected_id_only_after_the_code_was_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHL_LEAD_NAME", "atlas")
    monkeypatch.setenv("CHL_LEAD_SESSION", "s1")
    monkeypatch.setenv("CHL_AGENT_HOME", TEST_HOME)
    monkeypatch.setenv("CHL_OWNER_USER_ID", "owner")
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=GENERIC,
        watchdog_mode="off",
    )
    app = create_app(settings)
    headers = {"origin": settings.public_url}
    with TestClient(app, base_url="http://localhost", headers=headers) as client:
        code, _ = setup_token.issue(app.state.chl.db)
        body = {"token": code, "id": "chosen", "name": "Chosen", "password": "correct horse"}
        # a wrong code: the token error and nothing about the expected id
        wrong_code = client.post("/api/setup/admin", json={**body, "token": "chs_" + "A" * 43})
        assert wrong_code.status_code == 401
        assert "owner" not in wrong_code.text and "expected" not in wrong_code.text
        # the right code and another id: refused, the expected id in the DETAILS, no input repeated
        refused = client.post("/api/setup/admin", json=body)
        error = refused.json()["error"]
        assert refused.status_code == 400
        assert error["detail"] == {"field": "id", "reason": "owner", "expected": "owner"}
        assert "chosen" not in error["message"].lower()  # the typed id is not repeated
        # the refusal consumed nothing: the same code makes the account with the expected id
        made = client.post("/api/setup/admin", json={**body, "id": "owner"})
        assert made.status_code == 201, made.text
