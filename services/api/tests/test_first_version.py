"""CL-853: the owner gives a project that an older version made the first version of its roles."""

from dataclasses import replace
from typing import Any

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    first_version,
    project_access_seed,
    project_access_standing,
    projects,
    role_changes,
)
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.domain.restriction import write_event
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from first_filling import seed

OWNER = Principal("ada", "user", "", "session", role="admin")
BOSS = replace(OWNER, id="boss")
MEMBER = "INSERT INTO agent_projects VALUES (?,?,'ada','t')"


@pytest.fixture
def app(project_db: Database) -> AppState:
    """`alpha`, led by `leader`; another admin, two people and the member agent `mate`."""
    with project_db.write() as conn:
        for name in ("boss", "pat", "sam", "mate"):
            kind = "agent" if name == "mate" else "user"
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?,?,?,'t')",
                (name, kind, name.title()),
            )
            if kind == "user":
                conn.execute(
                    "INSERT INTO users (principal_id,role,updated_at) VALUES (?,?,'t')",
                    (name, "admin" if name == "boss" else "member"),
                )
        conn.execute(
            "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('mate','m','lead')"
        )
        conn.execute(MEMBER, ("mate", "pr_1"))
        for admin in ("ada", "boss"):
            conn.execute(
                "INSERT INTO sessions (token_hash,user_id,created_at,last_seen_at,expires_at)"
                " VALUES (?,?,'t','t','2999-01-01T00:00:00Z')",
                (admin, admin),
            )
    app = AppState(Settings.model_construct(owner_user_id="ada"), project_db, Bus())
    _project(app, "gamma")  # before the filling: its roles are the measure
    _fill(app)
    return app


def _project(app: AppState, slug: str, lead: str = "leader") -> str:
    """The lead and the other agent are both members."""
    made = projects.create_project(
        app.db, bus=app.bus, slug=slug, key=slug[:2].upper(), name=slug.title(), lead_id=lead,
        actor_id="ada", strict_lead=True,
    )  # fmt: skip
    with app.db.write() as conn:
        conn.execute(MEMBER, ("mate" if lead == "leader" else "leader", made["id"]))
    return str(made["id"])


def _fill(app: AppState) -> None:
    page = preview_page(app, OWNER, PermissionPreviewRequest())
    seed(app, OWNER, expected_version=page.version)


def _beta(app: AppState, monkeypatch: pytest.MonkeyPatch, lead: str = "leader") -> str:
    """The project as an older version makes it, back for a while after the filling."""
    with monkeypatch.context() as older:
        older.setattr(project_access_seed, "new_project", lambda *_, **__: None)
        return _project(app, "beta", lead)


def _show(app: AppState, by: Principal = OWNER, slug: str = "beta") -> dict[str, Any]:
    with app.db.reading() as reader:
        return first_version.preview(reader, slug, caller=by, owner_user_id="ada").body


def _give(app: AppState, shown: dict[str, Any], session: str = "ada") -> dict[str, Any]:
    return first_version.apply(
        app, "beta", caller=OWNER, session=session, reason="made in between",
        expected_hash=shown["hash"],
    )  # fmt: skip


def _by_hand(app: AppState, change: Any, role: str, who: str, slug: str) -> None:
    with app.db.reading() as reader:
        shown = role_changes.preview(
            reader, slug, who, actor=OWNER, owner_user_id="ada", change=change, role=role
        )
    role_changes.apply(
        app.db, None, slug, who, actor=OWNER, session="ada", owner_user_id="ada", change=change,
        role=role, expected_hash=shown["hash"],
    )  # fmt: skip


def _in_force(app: AppState) -> None:
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO global_features(key,value,updated_at,updated_by)"
            " VALUES ('roles_enforced','true','t','ada')"
        )


def _reason(refused: pytest.ExceptionInfo[ApiError]) -> str:
    return str((refused.value.detail or {}).get("reason"))


@pytest.mark.parametrize("in_force", [False, True])
@pytest.mark.parametrize("archived", [False, True])
def test_the_project_gets_the_same_roles_as_in_the_first_filling(
    app: AppState, monkeypatch: pytest.MonkeyPatch, in_force: bool, archived: bool
) -> None:
    pid = _beta(app, monkeypatch)
    if in_force:
        _in_force(app)
    if archived:
        with app.db.write() as conn:
            conn.execute(
                "UPDATE projects SET archived_at='t', archived_by='ada' WHERE id=?", (pid,)
            )
    shown = _show(app)
    assert shown["inForce"] is in_force and "older version" in shown["olderVersion"]
    assert not shown["leftOut"] and not access.revisions(app.db, pid)
    done = _give(app, shown)
    (gamma,) = app.db.query("SELECT id FROM projects WHERE slug='gamma'")
    given = access.live_roles(app.db, pid)
    assert given and given == access.live_roles(app.db, gamma["id"])
    assert done["granted"] == len(given) and done["inForce"] is in_force
    assert {(a["id"], r) for a in shown["accounts"] for r in a["roles"]} == {
        (g.principal_id, g.role) for g in given
    }
    (first,) = access.revisions(app.db, pid)
    assert (first.plan_kind, first.saved_by) == ("new_project", "ada")
    assert first.note.endswith("made in between")
    (entry,) = app.db.query("SELECT * FROM audit_entries WHERE action=?", (first_version.AUDIT,))
    assert entry["target_id"] == first.operation_id == done["operationId"]
    with pytest.raises(ApiError) as again:
        _show(app)
    assert _reason(again) == "has_first_version"


def test_a_right_that_only_depends_on_the_situation_is_told_as_that(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    with write_tx(app.db) as tx:
        write_event(tx, "pat", "set", "op1", "ada")
        write_event(tx, "pat", "cleared", "op2", "ada")
    _beta(app, monkeypatch)
    right = {"id": "x", "name": "X", "summary": "X", "more": False, "now": "allow"}
    rows = [right | {"after": "conditional"}, right | {"id": "y", "after": "allow"}]
    monkeypatch.setattr(first_version.role_changes, "_compare", lambda *_: (rows, []))
    (pat,) = _show(app)["leftOut"]
    assert [(a["id"], a["after"]) for a in pat["cannot"]] == [("x", "conditional")]


def test_what_a_person_decided_is_not_undone_and_the_way_back_is_true(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pat was restricted and is an ordinary person again. A role of `mate` was taken away."""
    with write_tx(app.db) as tx:
        write_event(tx, "pat", "set", "op1", "ada")
        write_event(tx, "pat", "cleared", "op2", "ada")
        write_event(tx, "sam", "set", "op3", "ada")  # restricted now
    _by_hand(app, "give", "planner", "mate", "alpha")
    _by_hand(app, "take", "planner", "mate", "alpha")
    pid = _beta(app, monkeypatch, lead="mate")
    shown = _show(app)
    assert [p["id"] for p in shown["restricted"]] == ["sam"]
    pat, mate = sorted(shown["leftOut"], key=lambda p: p["id"], reverse=True)
    assert (pat["id"], pat["reason"]) == ("pat", "was_restricted")
    assert pat["roles"] == ["contributor", "planner", "reviewer"]
    assert {a["id"]: a["after"] for a in pat["cannot"]}["ticket.create"] == "deny"
    assert (mate["id"], mate["reason"], mate["roles"]) == ("mate", "role_taken", ["planner"])
    _give(app, shown)
    held = {(r.principal_id, r.role) for r in access.live_roles(app.db, pid)}
    assert {who for who, _ in held} == {"leader", "mate"}
    assert ("mate", "lead_agent") in held and ("mate", "planner") not in held
    assert all(x["name"] for person in shown["leftOut"] for x in person["cannot"])
    for person in shown["leftOut"]:  # an admin really can give each of them back
        for role in person["roles"]:
            assert role in person["roles"] and "Roles" in person["giveBack"]
            _by_hand(app, "give", role, person["id"], "beta")


def test_only_the_owner_and_only_what_was_shown(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    _beta(app, monkeypatch)
    for other in (BOSS, replace(OWNER, via="key"), replace(OWNER, bound_user="ada")):
        with pytest.raises(ApiError) as refused:
            _show(app, other)
        assert refused.value.code == "owner_only"
    shown = _show(app)
    with pytest.raises(ApiError, match="session has ended"):
        _give(app, shown, session="gone")
    with app.db.write() as conn:  # the roles look the same, the account does not
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id='pat'")
    with pytest.raises(ApiError) as stale:
        _give(app, shown)
    assert stale.value.code == "stale"


@pytest.mark.parametrize("off", [False, True])
def test_the_owner_reads_who_stops_it_and_what_helps(
    app: AppState, monkeypatch: pytest.MonkeyPatch, off: bool
) -> None:
    pid = _beta(app, monkeypatch)
    with app.db.write() as conn:
        conn.execute("DELETE FROM agent_projects WHERE agent_id='mate' AND project_id=?", (pid,))
        conn.execute("UPDATE agents SET disabled=? WHERE principal_id='mate'", (off,))
    with pytest.raises(ApiError, match="Mate is not a member of Beta but could write") as stops:
        _show(app)  # also when it is switched off: that does not help, so nothing says it does
    assert _reason(stops) == "agent_not_member" and "off" not in str(stops.value)
    assert str(stops.value).endswith("Make this agent a member of the project first.")

    report = project_access_standing.Snapshot.report

    def a_person_too(self: Any, **how: Any) -> Any:  # no such person is known: made up
        whole = report(self, **how)
        (one,) = whole.projects
        people = [
            replace(p, actions=(replace(p.actions[0], current="allow", proposed="deny"),))
            if p.principal_id == "pat"
            else p
            for p in one.comparison.principals
        ]
        compared = replace(one.comparison, principals=tuple(people))
        return replace(whole, projects=(replace(one, comparison=compared),))

    with monkeypatch.context() as both:
        both.setattr(project_access_standing.Snapshot, "report", a_person_too)
        with pytest.raises(ApiError, match="Mate is not a member.*Pat would also get") as stops:
            _show(app)
        assert _reason(stops) == "rights_would_change"
    assert not access.revisions(app.db, pid)
    with app.db.write() as conn:  # and what it says does help
        conn.execute(MEMBER, ("mate", pid))
    assert _show(app)["hash"]


def _boundary(app: AppState, mode: str) -> None:
    with app.db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO global_features(key,value,revision,updated_at,updated_by)"
            " VALUES ('agent_write_boundary',json_quote(?),"
            " 1 + coalesce((SELECT revision FROM global_features WHERE key='agent_write_boundary'),0),"
            " 't','ada')",
            (mode,),
        )


@pytest.mark.parametrize("mode", ["off", "log"])
def test_an_agent_that_is_no_member_stops_it_only_until_the_boundary_is_on(
    app: AppState, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """The same comparison as the first filling, so what the write boundary refuses counts here too."""
    beta = _beta(app, monkeypatch)
    with app.db.write() as conn:
        conn.execute(
            "DELETE FROM agent_projects WHERE agent_id = 'mate' AND project_id = ?", (beta,)
        )
    _boundary(app, mode)
    with pytest.raises(ApiError, match="Mate is not a member of Beta"):
        _show(app)
    _boundary(app, "on")
    shown = _show(app)
    _boundary(app, mode)  # between the page and the click
    with pytest.raises(ApiError, match="Mate is not a member of Beta"):
        _give(app, shown)
    assert not app.db.query("SELECT 1 FROM project_roles WHERE project_id = ?", (beta,))
    _boundary(app, "on")
    _give(app, _show(app))
    held = app.db.query(
        "SELECT principal_id, role FROM project_roles WHERE project_id = ?", (beta,)
    )
    assert "pat" in {r["principal_id"] for r in held}
    assert {r["role"] for r in held if r["principal_id"] == "mate"} == {"viewer"}  # it only reads


def test_such_a_project_stands_apart_and_a_half_history_stays_refused(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = preview_page(app, OWNER, PermissionPreviewRequest())
    assert before.without_first_version == []
    pid = _beta(app, monkeypatch)
    page = preview_page(app, OWNER, PermissionPreviewRequest())
    assert page.without_first_version == ["beta"] and page.version != before.version
    assert page.total == before.total and page.items == before.items
    with app.db.reading() as reader, pytest.raises(ApiError, match="yet: beta") as waits:
        access.require_first_versions(reader)
    assert _reason(waits) == "no_first_version"
    with app.db.write() as conn:  # a second version without a first: the database refuses it itself
        conn.execute("DROP TRIGGER trg_project_access_revisions_next")
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES (?,2,'half','save','ada','t')",
            (pid,),
        )
    with pytest.raises(ApiError) as half:
        _show(app)
    assert _reason(half) == "unavailable"
    with pytest.raises(ApiError, match="unavailable"):
        preview_page(app, OWNER, PermissionPreviewRequest())


def test_the_contents_page_says_it_cannot_compare_such_a_project(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _beta(app, monkeypatch)
    with pytest.raises(ValueError, match="no first version"):
        project_access_standing.one_project(app.db, pid)
    _give(app, _show(app))
    assert project_access_standing.one_project(app.db, pid).project_id == pid
