"""Owner-only standing reports on the isolated, migrated project fixture."""

from dataclasses import replace
from unittest.mock import patch

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.reading import ReadTx
from crewhub_loops.domain import project_access_preview
from crewhub_loops.domain.project_access_standing import compare_stored, preview_stored
from crewhub_loops.settings import Settings

OWNER = Principal("ada", "user", "", "session", role="admin")
SEED = "INSERT INTO project_access_seed VALUES (1, 'seed1', 'ada', 't')"


def _state(db: Database) -> AppState:
    return AppState(Settings.model_construct(owner_user_id=OWNER.id), db, Bus())


def test_owner_session_is_rechecked_before_exposing_any_project_facts(project_db: Database) -> None:
    app = _state(project_db)
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('other','user','Other','t')"
        )
        conn.execute(
            "INSERT INTO users (principal_id,role,updated_at) VALUES ('other','admin','t')"
        )
        conn.execute(SEED)
        conn.execute(  # Deliberately wrong. Only the owner learns this.
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES ('pr_1',1,'odd','conversion','ada','t')"
        )
    for caller in (
        replace(OWNER, id="other"),
        replace(OWNER, kind="agent", via="key"),
        replace(OWNER, kind="pairing", bound_user="ada"),
        replace(OWNER, via="key"),
        replace(OWNER, restricted=True),
    ):
        for report in (preview_stored, compare_stored):
            with pytest.raises(ApiError) as refused:
                report(app, caller)
            assert refused.value.status == 403
    with pytest.raises(ValueError, match="project access revisions"):
        preview_stored(app, OWNER)
    with project_db.write() as conn:
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id='ada'")
    with pytest.raises(ApiError) as disabled:
        preview_stored(app, OWNER)
    assert disabled.value.status == 403


def test_membership_lead_operator_and_rights_keep_their_own_scope(project_db: Database) -> None:
    app = _state(project_db)
    with project_db.write() as conn:
        for actor in ("member", "global", "paused", "readonly"):
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?, 'agent', ?, 't')",
                (actor, actor),
            )
            conn.execute(
                "INSERT INTO agents (principal_id,herdr_session,role,disabled,external,reader)"
                " VALUES (?,?,'lead',?,?,?)",
                (actor, actor, actor == "paused", actor == "readonly", actor == "readonly"),
            )
        conn.execute(
            "UPDATE agents SET is_operator=1,is_crewhub_lead=1 WHERE principal_id='leader'"
        )
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_2','beta','BE','Beta','global','t','t')"
        )
        conn.execute("INSERT INTO agent_projects VALUES ('member','pr_1','ada','t')")
        conn.executemany(
            "INSERT INTO agent_rights VALUES (?,?,?,'project_admin','ada','t',?,?)",
            [
                ("project", "member", "pr_2", None, None),
                ("revoked", "member", "pr_1", "ada", "t"),
                ("everywhere", "global", None, None, None),
            ],
        )
    before = project_db.query_one("SELECT total_changes()")
    with (
        patch.object(project_db, "reading", wraps=project_db.reading) as reading,
        patch.object(
            project_access_preview, "preview", wraps=project_access_preview.preview
        ) as compare,
    ):
        pair = compare_stored(app, OWNER)
        reading.assert_called_once_with()
    result, alternate = pair.ordinary, pair.retained
    assert result.last_restriction_seq == alternate.last_restriction_seq
    assert compare.call_count == 2
    assert compare.call_args_list[0].args[1] is compare.call_args_list[1].args[1]
    for ordinary, retained in zip(result.projects, alternate.projects, strict=True):
        assert ordinary.slug == retained.slug and ordinary.revision == retained.revision
        assert ordinary.comparison.basis == "mapping" and retained.comparison.basis == "retention"
    facts = {a.principal.id: a for a in compare.call_args.args[1][0].standings}
    assert facts["leader"].installation_lead and not facts["global"].installation_lead
    assert facts["readonly"].external and not facts["leader"].external
    by_slug = {
        project.slug: {actor.principal_id: actor for actor in project.comparison.principals}
        for project in alternate.projects
    }
    assert {g.role for g in by_slug["alpha"]["member"].proposed} == {
        "contributor",
        "kept_agent_work",
    }
    assert not by_slug["beta"]["member"].retained_actions
    assert not by_slug["alpha"]["readonly"].retained_actions
    assert before == project_db.query_one("SELECT total_changes()")
    assert result.state == "unseeded" and [p.slug for p in result.projects] == ["alpha", "beta"]
    first, second = (
        {p.principal_id: p for p in project.comparison.principals} for project in result.projects
    )
    assert first["leader"].kinds == ("designated_lead", "operator")
    assert second["leader"].kinds == ("operator",)
    assert first["member"].member and not first["member"].admin_right
    assert second["member"].admin_right and not second["member"].member
    assert first["global"].admin_right and second["global"].admin_right
    assert {g.role for g in second["member"].proposed} == {"viewer", "project_admin"}
    assert first["readonly"].kinds == ("reader",) and not first["readonly"].proposed
    assert not first["paused"].enabled
    assert all(r.proposed == "deny" for r in first["paused"].actions)


def test_empty_seeded_policy_and_latest_restrictions_are_not_replaced_by_defaults(
    project_db: Database,
) -> None:
    app = _state(project_db)
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('person','user','Person','t')"
        )
        conn.execute(
            "INSERT INTO users (principal_id,role,updated_at) VALUES ('person','member','t')"
        )
        conn.execute("INSERT INTO restriction_events VALUES (1,'person','set','op1','ada','t')")
        conn.execute(SEED)
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES ('pr_1',1,'seed1','seed','ada','t')"
        )
    seeded = preview_stored(app, OWNER)
    with pytest.raises(ValueError, match="unseeded"):
        compare_stored(app, OWNER)
    assert seeded.state == "seeded" and seeded.projects[0].revision == 1
    people = {p.principal_id: p for p in seeded.projects[0].comparison.principals}
    assert people["person"].kinds == ("intake_person",)
    assert not people["leader"].proposed
    assert any(r.delta == "loss" for r in people["leader"].actions)
    with project_db.write() as conn:
        conn.execute("INSERT INTO restriction_events VALUES (2,'person','cleared','op2','ada','t')")
        conn.execute(
            "INSERT INTO global_features(key,value,updated_at,updated_by)"
            " VALUES ('roles_enforced','true','t','ada')"
        )
    active = preview_stored(app, OWNER)
    with pytest.raises(ValueError, match="unseeded"):
        compare_stored(app, OWNER)
    assert active.state == "active" and active.last_restriction_seq == 2
    people = {p.principal_id: p for p in active.projects[0].comparison.principals}
    assert people["person"].kinds == ("member",)
    assert all(r.delta == "same" for r in people["leader"].actions)
    assert not people["person"].proposed


@pytest.mark.parametrize("archived", ["'t'", "NULL"])
def test_a_removed_lead_stays_out_also_after_a_restore(project_db: Database, archived: str) -> None:
    app = _state(project_db)
    with project_db.write() as conn:
        conn.execute("DELETE FROM agents WHERE principal_id='leader'")
        conn.execute(f"UPDATE projects SET archived_at={archived} WHERE id='pr_1'")
    (old,) = preview_stored(app, OWNER).projects
    assert old.comparison.archived is (archived != "NULL") and old.retired_lead_id == "leader"
    assert [p.principal_id for p in old.comparison.principals] == ["ada"]


def test_only_a_principal_that_can_act_blocks_the_comparison(project_db: Database) -> None:
    app = _state(project_db)
    with project_db.write() as conn:
        conn.executemany(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?,?,'x','t')",
            [("nobody", "user"), ("nothing", "agent")],
        )
    (project,) = preview_stored(app, OWNER).projects
    assert [p.principal_id for p in project.comparison.principals] == ["ada", "leader"]
    # A session needs only a user record and a key only an agent record, whatever the kind says.
    for record in (
        "INSERT INTO users (principal_id,role,updated_at) VALUES ('leader','member','t')",
        "INSERT INTO users (principal_id,role,updated_at) VALUES ('nothing','admin','t')",
        "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('nobody','s','lead')",
    ):
        with pytest.raises(ValueError, match="Conflicting"), project_db.write() as conn:
            conn.execute(record)
            preview_stored(app, OWNER)
    assert preview_stored(app, OWNER).projects == (project,)


def test_only_live_roles_of_principals_that_exist_contribute(
    project_db: Database,
) -> None:
    app = _state(project_db)
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at,archived_at,archived_by)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t','t','ada')"
        )
        conn.execute(SEED)
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES ('pr_2',1,'seed1','seed','ada','t')"
        )
        conn.execute("INSERT INTO project_roles VALUES ('pr_2','leader','viewer','admin',1,NULL)")
        revision = (
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES ('pr_1',?,?,?,'ada','t')"
        )
        conn.execute(revision, (1, "seed1", "seed"))
        conn.execute("INSERT INTO project_roles VALUES ('pr_1','leader','planner','legacy',1,NULL)")
        conn.execute(revision, (2, "change", "save"))
        conn.execute(
            "UPDATE project_roles SET to_rev=2 WHERE project_id='pr_1' AND principal_id='leader'"
        )
        conn.execute(
            "INSERT INTO project_roles VALUES ('pr_1','leader','contributor','admin',2,NULL)"
        )
        conn.execute(
            "INSERT INTO project_roles VALUES ('pr_1','leader','contributor','legacy',2,NULL)"
        )
    with patch.object(ReadTx, "query", autospec=True, side_effect=ReadTx.query) as reads:
        report, archived = preview_stored(app, OWNER).projects
    # the live roles in one read; the other one only asks which projects have nothing at all
    role_reads = [
        c for c in reads.call_args_list if c.args[1].startswith("SELECT project_id, principal_id")
    ]
    assert len(role_reads) == 1
    assert archived.slug == "beta" and archived.comparison.archived
    other = next(p for p in archived.comparison.principals if p.principal_id == "leader")
    assert [(g.role, g.source) for g in other.proposed] == [("viewer", "admin")]
    assert report.revision == 2 and report.comparison.basis == "stored"
    lead = next(p for p in report.comparison.principals if p.principal_id == "leader")
    assert [(g.role, g.source) for g in lead.proposed] == [
        ("contributor", "admin"),
        ("contributor", "legacy"),
    ]
    with project_db.write() as conn:
        conn.execute("INSERT INTO project_roles VALUES ('pr_1','absent','viewer','admin',2,NULL)")
    assert preview_stored(app, OWNER).projects == (report, archived)
