"""CL-550 (in memory, the app on `:memory:`): the owner's remove card of a lead that still leads LIVE projects says so in one line and ONE confirmation archives them and removes the agent, in one transaction. A project with an open
ticket refuses everything (before the card, and again at the click); a plan that changed meanwhile voids the confirm; a lead of archived projects only is removed as before; the server's real card JSON meets the web's type."""

import json
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.contracts.owner_requests import OwnerRequestOut
from crewhub_loops.domain import owner_requests as engine
from crewhub_loops.domain import projects as project_service
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import Tx
from crewhub_loops.settings import Settings
from test_cli_logins import OWNER, make_login

REPO_CONFIG = Path(__file__).resolve().parents[3] / "config"


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    settings = Settings(
        state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "uploads",
        config_dir=REPO_CONFIG, watchdog_mode="off",
    )  # fmt: skip
    return create_app(settings)


def test_one_confirmation_archives_the_live_projects_a_lead_leads_and_removes_it_and_every_refusal_is_all_or_nothing(
    app: FastAPI,
) -> None:
    with TestClient(app, base_url="http://localhost"):
        db = app.state.chl.db
        _, _, who = make_login(db)
        owner = engine.Principal(
            id=OWNER, kind="user", display_name="n", via="session", role="admin"
        )

        def lead(name: str, *slugs: str) -> None:
            with db.write() as conn:
                create_agent_rows(
                    Tx(conn), actor_id=OWNER, name=name, display_name=name, herdr_session="s"
                )
            for slug in slugs:
                project_service.create_project(
                    db, slug=slug, key=slug.upper(), name=slug, lead_id=name, actor_id=OWNER
                )

        def confirm(name: str) -> dict:
            row = engine.submit(db, None, who, "agent.remove", {"name": name}, OWNER)
            engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
            return engine.execute(db, None, who, row["id"], OWNER)

        def live(slug: str) -> bool:
            return project_service.get_project(db, slug)["archived_at"] is None

        def exists(name: str) -> bool:
            return db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,)) is not None

        # 1. one lead of ONE live project: the card says so in one line (the server's own plan), ONE confirmation archives it and removes the agent; its history keeps the lead's name
        lead("cl-one", "pa")
        row = engine.submit(db, None, who, "agent.remove", {"name": "cl-one"}, OWNER)
        card = json.loads(row["card"]) if isinstance(row["card"], str) else row["card"]
        assert {"name": "live projects", "value": "cl-one leads 1 live project: pa"} in card[
            "fields"
        ]
        assert any("ARCHIVES it first" in w and "pa" in w for w in card["warnings"])
        assert live("pa") and exists("cl-one")  # a card changes nothing
        engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
        done = engine.execute(db, None, who, row["id"], OWNER)
        assert done["archivedProjects"] == ["pa"] and not exists("cl-one") and not live("pa")
        archived = project_service.get_project(db, "pa")
        assert (
            archived["lead_id"] == "cl-one" and archived["archived_by"] == OWNER
        )  # the record still names the removed lead
        assert (
            db.query_one(
                "SELECT COUNT(*) AS n FROM audit_entries WHERE action = 'projects.archive_with_remove' AND target_id = ?",
                (archived["id"],),
            )["n"]
            == 1
        )
        # 2. two projects: both listed and archived together
        lead("cl-two", "pb", "pc")
        row = engine.submit(db, None, who, "agent.remove", {"name": "cl-two"}, OWNER)
        card = json.loads(row["card"]) if isinstance(row["card"], str) else row["card"]
        assert {"name": "live projects", "value": "cl-two leads 2 live projects: pb, pc"} in card[
            "fields"
        ]
        # 3. a plan that changed meanwhile VOIDS the confirm: a project of the plan changed since the card (its revision), or one more live project it leads: nothing is done
        with db.write() as conn:
            conn.execute("UPDATE projects SET revision = revision + 1 WHERE slug = 'pb'")
        engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
        with pytest.raises(ApiError) as voided:
            engine.execute(db, None, who, row["id"], OWNER)
        assert voided.value.code in ("request_stale", "stale", "conflict"), voided.value.code
        assert exists("cl-two") and live("pb") and live("pc")
        again = engine.submit(
            db, None, who, "agent.remove", {"name": "cl-two"}, OWNER
        )  # a fresh card is the new plan
        project_service.create_project(
            db, slug="pd", key="PD", name="pd", lead_id="cl-two", actor_id=OWNER
        )
        engine.decide(db, None, owner, again["id"], approve=True, owner_user_id=OWNER)
        with pytest.raises(ApiError) as added:
            engine.execute(db, None, who, again["id"], OWNER)
        assert added.value.code in ("request_stale", "stale"), (
            added.value.code
        )  # the plan named two projects, three are led now: void, not a refusal of the remove
        assert exists("cl-two") and live("pb") and live("pc") and live("pd")
        # 4. an open ticket in ONE of its projects refuses everything, BEFORE the card (nothing made) ...
        create_ticket(db, None, actor_id=OWNER, project="pc", title="still open")
        before = db.query_one("SELECT COUNT(*) AS n FROM owner_requests")["n"]
        with pytest.raises(ApiError) as refused:
            engine.submit(db, None, who, "agent.remove", {"name": "cl-two"}, OWNER)
        assert (
            refused.value.code == "project_open_tickets" and "open ticket" in refused.value.message
        )
        assert (
            db.query_one("SELECT COUNT(*) AS n FROM owner_requests")["n"] == before
            and exists("cl-two")
            and live("pb")
            and live("pc")
        )
        # ... and AGAIN at the click, when the ticket came after the card: the whole confirmation rolls back (the project before it in the list is not archived either)
        lead("cl-late", "pe", "pf")
        row = engine.submit(db, None, who, "agent.remove", {"name": "cl-late"}, OWNER)
        create_ticket(db, None, actor_id=OWNER, project="pf", title="came later")
        engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
        with pytest.raises(ApiError) as late:
            engine.execute(db, None, who, row["id"], OWNER)
        assert (
            late.value.code in ("project_open_tickets", "conflict")
            and exists("cl-late")
            and live("pe")
            and live("pf")
        )
        # 5. a lead of ARCHIVED projects only is removed as before: no live-project line, no archive
        lead("cl-old", "pg")
        with db.write() as conn:
            conn.execute(
                "UPDATE projects SET archived_at = ?, archived_by = ? WHERE slug = 'pg'",
                ("2026-01-01T00:00:00Z", OWNER),
            )
        row = engine.submit(db, None, who, "agent.remove", {"name": "cl-old"}, OWNER)
        card = json.loads(row["card"]) if isinstance(row["card"], str) else row["card"]
        assert all(f["name"] != "live projects" for f in card["fields"]) and not any(
            "ARCHIVES" in w for w in card["warnings"]
        )
        engine.decide(db, None, owner, row["id"], approve=True, owner_user_id=OWNER)
        assert "archivedProjects" not in engine.execute(
            db, None, who, row["id"], OWNER
        ) and not exists("cl-old")
        # 6. contract: the server's real request JSON (the route's own model) meets the web's type, and the card's plan is in it as the page shows it
        lead("cl-wire", "ph")
        wire = OwnerRequestOut.model_validate(
            engine.submit(db, None, who, "agent.remove", {"name": "cl-wire"}, OWNER)
        ).dump()
        types = (
            (
                Path(__file__).resolve().parents[3]
                / "apps"
                / "web"
                / "src"
                / "api"
                / "types.generated.ts"  # CL-610.2: the web's type is generated; it was a hand copy in ownerLogin.ts
            ).read_text()
        )
        body = re.search(r"export interface OwnerRequestOut \{([^}]*)\}", types)
        assert body is not None
        fields = re.sub(r"/\*\*.*?\*/", "", body.group(1))  # a field's JSDoc is not a key
        read_by_web = {name for name in re.findall(r"(\w+)\??:", fields)}
        assert {"id", "operation", "card", "state"} <= read_by_web
        assert read_by_web <= set(wire), read_by_web - set(
            wire
        )  # every key the page reads is one the server sends
        assert {"name": "live projects", "value": "cl-wire leads 1 live project: ph"} in wire[
            "card"
        ]["fields"]
