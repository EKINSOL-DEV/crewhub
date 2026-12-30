"""Owner-only comparison on a synthetic app with the real router and session guards."""

from dataclasses import replace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import install_error_handlers
from crewhub_loops.api.routers import permissions
from crewhub_loops.api.security import HostOriginGuard
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import boundary_list, features
from crewhub_loops.domain import project_access_preview as model
from crewhub_loops.settings import Settings

OWNER = Principal("ada", "user", "", "session", role="admin")
URL = "/api/permissions/preview"
ORIGIN = {"Origin": "http://testserver"}


def _shown(db: Database) -> boundary_list.Shown:
    """What the owner's page has on it now."""
    body = boundary_list.read(db).body()
    return boundary_list.Shown(body["since"], body["mark"])


def client(db: Database, principal: Principal = OWNER) -> TestClient:
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(permissions.router)
    app.state.chl = AppState(Settings.model_construct(owner_user_id=OWNER.id), db, Bus())
    app.dependency_overrides[current_principal] = lambda: principal
    return TestClient(HostOriginGuard(app, hosts=["testserver"], origins=[ORIGIN["Origin"]]))


def test_the_owner_must_still_be_an_enabled_admin_in_their_own_browser(
    project_db: Database,
) -> None:
    for caller in (
        replace(OWNER, id="other"),
        replace(OWNER, role="member"),
        replace(OWNER, restricted=True),
        replace(OWNER, via="key"),
        Principal("leader", "agent", "", "key", agent_role="lead", operator=True),
        Principal("leader", "agent", "", "key", key_scope="admin"),
        Principal("terminal", "pairing", "", "key", bound_user=OWNER.id),
    ):
        denied = client(project_db, caller).post(URL, json={}, headers=ORIGIN)
        assert denied.status_code == 403
        assert "alpha" not in denied.text
    own = client(project_db)
    assert own.post(URL, json={}).status_code == 403
    foreign = own.post(URL, json={}, headers={"Origin": "https://other.invalid"})
    assert foreign.status_code == 403 and foreign.json()["error"]["code"] == "origin_forbidden"
    with project_db.write() as conn:
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id='ada'")
    assert own.post(URL, headers=ORIGIN, json={}).status_code == 403


def test_preview_pages_show_changes_and_remaining_conditions_without_standings(
    project_db: Database,
) -> None:
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('outside','agent','Not for the report','t')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('outside','fake-room','lead')"
        )
    own = client(project_db)
    before = project_db.query_one("SELECT total_changes()")
    request = {"limit": 1, "retainAgentWork": True}
    first = own.post(URL, json=request, headers=ORIGIN)
    assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
    page = first.json()
    assert page["basis"] == "mapping" and not page["verified"]
    assert page["total"] == 3 and page["nextOffset"] == 1
    (admin,) = page["items"]
    assert admin["principalId"] == "ada" and admin["project"] == "alpha"
    assert admin["changes"] == []
    assert any(r["id"] == "intake.submit" for r in admin["newChanges"])
    new = {a["id"]: a["name"] for a in page["newActions"]}
    assert new["intake.submit"] == catalogue.action("intake.submit").name
    assert "ticket.create" not in new
    assert {r["id"] for r in admin["newChanges"] if r["kind"] == "action"} <= set(new)
    request.update({"version": page["version"], "offset": page["nextOffset"]})
    second = own.post(URL, json=request, headers=ORIGIN).json()
    (lead,) = second["items"]
    assert second["nextOffset"] == 2 and lead["principalId"] == "leader"
    assert lead["changes"] == []
    request.update({"offset": second["nextOffset"]})
    last = own.post(URL, json=request, headers=ORIGIN)
    assert last.json()["nextOffset"] is None
    (outsider,) = last.json()["items"]
    changes = {r["id"]: r for r in outsider["changes"]}
    assert changes["ticket.reopen"]["conditional"]
    assert changes["ticket.reopen"]["delta"] == "loss"
    assert changes["move:done>review:plain:omitted:same"] == {
        "id": "move:done>review:plain:omitted:same",
        "kind": "transition",
        "name": catalogue.action("ticket.reopen").name,
        "summary": catalogue.action("ticket.reopen").summary,
        "more": catalogue.action("ticket.reopen").more,
        "rule": "move:done>review:open",
        "current": "conditional",
        "proposed": "deny",
        "delta": "loss",
        "conditional": True,
        "retained": "deny",
        "remainingDelta": "loss",
    }
    assert "move:done>review:rejected:omitted:same" not in changes
    assert set(outsider) == {
        "project",
        "archived",
        "principalId",
        "enabled",
        "roles",
        "changes",
        "plannedChanges",
        "newChanges",
    }
    assert "Not for the report" not in last.text and "fake-room" not in last.text
    assert any(
        r["id"] == "ticket.create" and r["remainingDelta"] == "loss" for r in outsider["changes"]
    )
    assert before == project_db.query_one("SELECT total_changes()")


def test_follow_up_pages_need_the_same_version_and_mode(project_db: Database) -> None:
    own = client(project_db)
    version = own.post(URL, headers=ORIGIN, json={"limit": 1}).json()["version"]
    after = {"offset": 1, "version": version}
    assert own.post(URL, headers=ORIGIN, json={**after, "retainAgentWork": True}).status_code == 409
    with project_db.write() as conn:
        conn.execute("UPDATE agents SET disabled=1 WHERE principal_id='leader'")
    stale = own.post(URL, headers=ORIGIN, json=after)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale"


@pytest.mark.parametrize("retain", [False, True])
def test_one_preview_compares_once_until_a_fact_changes(project_db: Database, retain: bool) -> None:
    own = client(project_db)
    request = {"limit": 1, "retainAgentWork": retain}
    with patch.object(model, "_compare", wraps=model._compare) as compare:
        first = own.post(URL, headers=ORIGIN, json=request).json()
        once = compare.call_count
        after = {**request, "offset": 1, "version": first["version"]}
        last = own.post(URL, headers=ORIGIN, json=after).json()
        assert last["nextOffset"] is None and compare.call_count == once
        # The last page has been read, so nothing is kept for the next preview.
        assert own.post(URL, headers=ORIGIN, json=request).json() == first
        assert compare.call_count == 2 * once
        with project_db.write() as conn:
            conn.execute("INSERT INTO agent_projects VALUES ('leader','pr_1','ada','t')")
        assert own.post(URL, headers=ORIGIN, json=after).json()["error"]["code"] == "stale"
        assert compare.call_count == 3 * once
        # The kept comparison never answers somebody who may not see it.
        own.post(URL, headers=ORIGIN, json=request)
        with project_db.write() as conn:
            conn.execute("UPDATE users SET disabled=1 WHERE principal_id='ada'")
        assert own.post(URL, headers=ORIGIN, json=after).status_code == 403


def test_boundary_change_and_return_to_original_mode_both_stale_the_preview(
    project_db: Database,
) -> None:
    own = client(project_db)
    request = {"retainAgentWork": True}
    first = own.post(URL, headers=ORIGIN, json={**request, "limit": 1}).json()
    after = {**request, "offset": first["nextOffset"], "version": first["version"]}
    for revision, mode in enumerate(("on", "log")):
        features.set_global_feature(
            project_db,
            None,
            features.AGENT_WRITE_BOUNDARY,
            mode,
            revision=revision,
            actor_id=OWNER.id,
            owner_user_id=OWNER.id,
            shown=_shown(project_db),
        )
        stale = own.post(URL, headers=ORIGIN, json=after)
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale"
        assert "items" not in stale.json()
        fresh = own.post(URL, headers=ORIGIN, json={**request, "limit": 1}).json()
        assert fresh["agentWriteBoundary"] == mode
        assert fresh["agentWriteBoundaryRevision"] == revision + 1
        assert fresh["version"] != first["version"]
        assert fresh["catalogueCeilingsOnly"] is True and fresh["verified"] is False
        assert fresh["items"] == first["items"]


def test_effective_mode_is_bound_even_if_the_stored_revision_is_unchanged(
    project_db: Database,
) -> None:
    own = client(project_db)
    original = own.post(URL, headers=ORIGIN, json={}).json()
    # Isolate the effective mode input. No feature or project record changes here.
    with patch.object(features, "global_feature_mode", return_value="off"):
        changed = own.post(URL, headers=ORIGIN, json={}).json()
        stale = own.post(URL, headers=ORIGIN, json={"offset": 1, "version": original["version"]})
    assert changed["agentWriteBoundary"] == "off"
    assert changed["agentWriteBoundaryRevision"] == original["agentWriteBoundaryRevision"]
    assert changed["items"] == original["items"]
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale"


def test_invalid_pages_or_proposals_are_rejected(project_db: Database) -> None:
    own = client(project_db)
    invalid_requests: tuple[dict[str, object], ...] = (
        {"limit": 0},
        {"limit": 6},
        {"offset": -1},
        {"offset": 1},
        {"version": "invalid"},
        {"retainAgentWork": 1},
        {"roles": []},
    )
    for invalid in invalid_requests:
        assert own.post(URL, headers=ORIGIN, json=invalid).status_code == 400


def test_incomplete_or_unsupported_policy_returns_a_generic_conflict(project_db: Database) -> None:
    own = client(project_db)
    with project_db.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        conn.execute("DROP TRIGGER trg_project_access_revisions_next")
        conn.execute("DROP TRIGGER trg_project_access_revisions_del")
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES ('pr_1',2,'half','save','ada','t')"
        )
    incomplete = own.post(URL, headers=ORIGIN, json={})
    assert incomplete.status_code == 409
    with project_db.write() as conn:
        conn.execute("DELETE FROM project_access_revisions")
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES ('pr_1',1,'seed1','seed','ada','t')"
        )
    seeded = own.post(URL, headers=ORIGIN, json={}).json()
    assert seeded["basis"] == "stored" and seeded["state"] == "seeded"
    assert seeded["items"][1]["changes"] and all(
        r["retained"] is None for r in seeded["items"][1]["changes"]
    )
    unsupported = own.post(URL, headers=ORIGIN, json={"retainAgentWork": True})
    assert unsupported.status_code == 409 and unsupported.json() == incomplete.json()


@pytest.mark.parametrize("state", ["seeded", "active"])
@pytest.mark.parametrize("initial", ["conversion", "new_project"])
def test_owner_preview_checks_the_first_revision_even_for_projects_on_later_pages(
    project_db: Database, state: str, initial: str
) -> None:
    with project_db.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t')"
        )
        conn.executemany(
            "INSERT INTO project_access_revisions"
            " (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES (?,?,?,?,'ada','t')",
            [
                ("pr_1", 1, "seed1", "seed"),
                ("pr_2", 1, "create", initial),
                ("pr_2", 2, "edit", "save"),
            ],
        )
        if state == "active":
            conn.execute(
                "INSERT INTO global_features(key,value,updated_at,updated_by)"
                " VALUES ('roles_enforced','true','t','ada')"
            )
    before = project_db.query_one("SELECT total_changes()")
    first = client(project_db).post(URL, headers=ORIGIN, json={"limit": 2})
    assert project_db.query_one("SELECT total_changes()") == before
    if initial == "conversion":
        assert first.status_code == 409 and first.json()["error"]["code"] == "conflict"
        assert "items" not in first.json() and "beta" not in first.text
    else:
        assert first.status_code == 200 and first.json()["state"] == state
        assert first.json()["total"] == 4 and first.json()["nextOffset"] == 2
        assert {item["project"] for item in first.json()["items"]} == {"alpha"}


def test_who_can_no_longer_make_a_ticket_in_done_has_one_line_for_it(project_db: Database) -> None:
    """The page refuses a list that holds a change twice, so then nobody sees the comparison."""
    with project_db.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        conn.execute(
            "INSERT INTO project_access_revisions"
            " (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES ('pr_1',1,'create','new_project','ada','t')"
        )
        conn.execute("INSERT INTO principals VALUES ('sam','user','Sam','t')")
        conn.execute("INSERT INTO users (principal_id,role,updated_at) VALUES ('sam','member','t')")
        conn.execute(  # and no Reviewer
            "INSERT INTO project_roles VALUES ('pr_1','sam','contributor','admin',1,NULL)"
        )
    said = client(project_db).post(URL, headers=ORIGIN, json={}).json()
    (sam,) = (row for row in said["items"] if row["principalId"] == "sam")
    changes = [(row["kind"], row["id"]) for row in sam["changes"]]
    assert ("action", "ticket.create_done") in changes
    assert changes.count(("transition", "create:done")) == 1
    assert len(changes) == len(set(changes))


def test_page_boundary_preserves_archived_projects_and_empty_results(project_db: Database) -> None:
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,archived_at,created_at,updated_at)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t','t')"
        )
        conn.execute("UPDATE agents SET disabled=1 WHERE principal_id='leader'")
    own = client(project_db)
    first = own.post(URL, headers=ORIGIN, json={"limit": 3}).json()
    assert first["total"] == 4 and first["nextOffset"] == 3
    assert [(r["project"], r["principalId"]) for r in first["items"]] == [
        ("alpha", "ada"),
        ("alpha", "leader"),
        ("beta", "ada"),
    ]
    last = own.post(URL, headers=ORIGIN, json={"offset": 3, "version": first["version"]}).json()
    assert last["nextOffset"] is None
    (row,) = last["items"]
    assert row["archived"] and row["project"] == "beta"
    assert row["principalId"] == "leader" and not row["enabled"]
    # Before the first roles exist it counts as if on, so it shows what the working project shows.
    working = first["items"][1]
    assert row["changes"] == working["changes"] == []
    assert row["newChanges"] == working["newChanges"] != []
    whole = own.post(URL, headers=ORIGIN, json={}).json()
    assert first["items"] + last["items"] == whole["items"]
    for page in (first, last, whole):
        assert page["agentWriteBoundary"] == "log" and page["agentWriteBoundaryRevision"] == 0
        assert page["catalogueCeilingsOnly"] is True and page["verified"] is False
        assert page["version"] == whole["version"] and page["total"] == 4


def test_a_change_in_a_later_project_invalidates_the_first_projects_page(
    project_db: Database,
) -> None:
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t')"
        )
    own = client(project_db)
    request = {"limit": 2, "retainAgentWork": True}
    first = own.post(URL, headers=ORIGIN, json=request).json()
    assert first["nextOffset"] == 2 and {r["project"] for r in first["items"]} == {"alpha"}
    after = {**request, "offset": first["nextOffset"], "version": first["version"]}
    last = own.post(URL, headers=ORIGIN, json=after).json()
    assert last["nextOffset"] is None and {r["project"] for r in last["items"]} == {"beta"}
    assert last["items"][1]["changes"] == first["items"][1]["changes"]
    with project_db.write() as conn:
        conn.execute("UPDATE projects SET archived_at='t',archived_by='ada' WHERE id='pr_2'")
    stale = own.post(URL, headers=ORIGIN, json=after)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale"


def test_empty_installation_has_an_empty_first_page(project_db: Database) -> None:
    with project_db.write() as conn:
        conn.execute("DELETE FROM projects WHERE id='pr_1'")
    page = client(project_db).post(URL, headers=ORIGIN, json={}).json()
    assert page["items"] == [] and page["nextOffset"] is None and page["total"] == 0
    assert page["fillingObstacles"] == []
