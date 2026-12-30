"""CL-542: archiving a project refuses, in the domain (so the web's action and the CLI get it alike), a project with open tickets and a project whose lead is running; a clean one archives. In memory (the app on `:memory:`)."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.domain import agents as agents_domain
from crewhub_loops.domain import projects as project_service
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import Tx
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

REPO_CONFIG = Path(__file__).resolve().parents[3] / "config"
OWNER = OWNER_ID


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    settings = Settings(
        state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "uploads",
        config_dir=REPO_CONFIG, watchdog_mode="off",
    )  # fmt: skip
    return create_app(settings)


def test_archive_refuses_open_tickets_and_a_running_lead_and_then_passes(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(app, base_url="http://localhost"):
        db = app.state.chl.db
        with db.write() as conn:
            create_agent_rows(
                Tx(conn), actor_id=OWNER, name="tl", display_name="tl", herdr_session="s"
            )
        for slug, key in (("tp", "TP"), ("other", "OT")):
            project_service.create_project(db, slug=slug, key=key, name=slug, lead_id="tl")

        def archive(slug: str) -> object:
            revision = int(project_service.get_project(db, slug)["revision"])
            return project_service.archive_project(
                db, None, slug, actor_id=OWNER, revision=revision
            )

        def refused(slug: str) -> ApiError:
            with pytest.raises(ApiError) as caught:
                archive(slug)
            return caught.value

        # 1. two open tickets (a Done one does not count): one sentence with the count; nothing changed
        for title in ("first", "second", "finished"):
            create_ticket(db, None, actor_id="tl", project="tp", title=title)
        with db.write() as conn:
            conn.execute("UPDATE tickets SET status = 'done' WHERE title = 'finished'")
        error = refused("tp")
        assert error.code == "project_open_tickets" and error.status == 409
        assert error.message == "Close or move its 2 open tickets first" and error.detail == {
            "openTickets": 2
        }
        assert project_service.get_project(db, "tp")["archived_at"] is None

        # 2. no open ticket left, the lead runs now (the probe's signal: `agents.agent_running_now`) and leads ONLY this project: stop it first
        with db.write() as conn:
            conn.execute(
                "UPDATE tickets SET status = 'done' WHERE project_id = (SELECT id FROM projects WHERE slug = 'tp')"
            )
        with db.write() as conn:
            conn.execute(
                "UPDATE projects SET lead_id = (SELECT principal_id FROM agents WHERE principal_id != 'tl' AND role = 'lead' LIMIT 1) WHERE slug = 'other'"
            )
        monkeypatch.setattr(agents_domain, "agent_running_now", lambda _reader, _name: True)
        error = refused("tp")
        assert (
            error.code == "project_lead_live"
            and error.message
            == "Stop its lead first: it is running now and this is the only live project it leads"
            and error.status == 409
        )
        assert project_service.get_project(db, "tp")["archived_at"] is None

        # 3. a running lead that leads another live project does not block (stopping it would cost the other project its lead); with the lead stopped it archives too
        with db.write() as conn:
            conn.execute("UPDATE projects SET lead_id = 'tl' WHERE slug = 'other'")
        # the owner's confirm card (the delegated request's facts) names that running lead BEFORE the click, and says nothing when the exception does not apply
        from crewhub_loops.domain import request_cards

        assert (
            project_service.archive_lead_note(db, "tp") == "tl is running and leads 1 other project"
        )
        with db.write() as conn:
            facts = request_cards.lines_of_now(Tx(conn), "projects.archive", {"slug": "tp"})
        assert (
            '{"name":"Its lead","value":"\\"tl\\" is running and leads 1 other project.","passing":true}'
            in facts
        )
        row = archive("tp")
        assert row["archived_at"] is not None
        monkeypatch.setattr(agents_domain, "agent_running_now", lambda _reader, _name: False)
        assert archive("other")["archived_at"] is not None
