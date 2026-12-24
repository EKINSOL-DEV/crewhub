"""CL-917 F2: every road that changes a standing writes its project roles in its own transaction."""

import sqlite3
from collections.abc import Callable
from contextlib import closing

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_check import caller_kinds
from crewhub_loops.auth.service import HOST, AuthService, token_hash
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, agents, projects, rights
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain.held_roles import held_roles
from crewhub_loops.domain.project_access_preview import Project, mapped_grants
from crewhub_loops.domain.project_access_standing import stored_snapshot
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.domain.write_journal import SETUP
from crewhub_loops.seed import config_loader
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import iso_after
from test_role_changes import through

OWNER = Principal("ada", "user", "", "session", role="admin")
PERSON = {"contributor", "planner", "reviewer"}


def _mapping(project: Project) -> set[tuple[str, str, str]]:
    return {
        (grant.principal_id, grant.role, grant.source)
        for actor in project.standings
        for grant in mapped_grants(
            actor,
            caller_kinds(actor.principal, designated_lead=actor.principal.id == project.lead_id),
        )
    }


def seed_from_the_mapping(app: AppState, owner: Principal, at: str = "t") -> None:
    """The first revisions as the seed writes them. The seed itself refuses here: with the rules on,
    the mapping would take work from a lead, which is for the owner to settle first."""
    found = {p.project_id: _mapping(p) for p in stored_snapshot(app, owner).projects}
    with app.db.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1',?,?)", (owner.id, at))
        for project_id, roles in found.items():
            conn.execute(
                "INSERT INTO project_access_revisions (project_id,revision,operation_id,"
                "plan_kind,saved_by,saved_at) VALUES (?,1,'seed1','seed',?,?)",
                (project_id, owner.id, at),
            )
            conn.executemany(
                "INSERT INTO project_roles VALUES (?,?,?,?,1,NULL)",
                [(project_id, *role) for role in sorted(roles)],
            )


def follow_the_mapping(app: AppState, owner: Principal) -> None:
    for project in stored_snapshot(app, owner).projects:
        rows = access.live_roles(app.db, project.project_id)
        assert {(r.principal_id, r.role, r.source) for r in rows} == _mapping(project)


class World:
    """`alpha` and the archived `old`, both led by `leader`, and the real functions around them."""

    def __init__(self, db: Database) -> None:
        self.db, self.bus = db, Bus()
        self.app = AppState(Settings.model_construct(owner_user_id="ada"), db, self.bus)
        self.auth = AuthService(db)
        self.agent("old-lead")
        projects.create_project(
            db, slug="old", key="OL", name="Old", lead_id="old-lead", actor_id="ada"
        )
        with db.write() as conn:
            conn.execute("UPDATE projects SET archived_at='t', archived_by='ada' WHERE slug='old'")

    def seed(self) -> None:
        seed_from_the_mapping(self.app, OWNER)

    def agent(self, name: str, **more: object) -> None:
        agent_admin.create_agent(
            self.db,
            self.bus,
            actor_id="ada",
            owner_user_id="ada",
            name=name,
            display_name=name,
            herdr_session="s",
            authorization=OWNER,
            **more,  # type: ignore[arg-type]
        )

    def revision(self, name: str) -> int:
        row = self.db.query_one("SELECT revision FROM agents WHERE principal_id=?", (name,))
        assert row is not None
        return int(row["revision"])

    def installation_lead(self, name: str) -> None:
        agent_admin.set_lead(
            self.db, self.bus, OWNER, "ada", name=name, revision=self.revision(name)
        )

    def operator(self, name: str, value: bool) -> None:
        agent_admin.set_agent_flag(
            self.db,
            self.bus,
            OWNER,
            "ada",
            name=name,
            flag="is_operator",
            value=value,
            revision=self.revision(name),
        )

    def right(self, name: str, project: str | None) -> None:
        rights.grant_right(
            self.db,
            self.bus,
            actor_id="ada",
            owner_user_id="ada",
            agent_id=name,
            project_id=project,
        )

    def no_right(self, name: str) -> None:
        row = self.db.query_one(
            "SELECT id FROM agent_rights WHERE agent_id=? AND revoked_at IS NULL", (name,)
        )
        assert row is not None
        rights.revoke_right(self.db, self.bus, row["id"], actor_id="ada", owner_user_id="ada")

    def member(self, name: str, value: bool) -> None:
        agents.set_membership(
            self.db, self.bus, name, "alpha", member=value, actor_id="ada", owner_user_id="ada"
        )

    def person(self, name: str, role: str = "member") -> None:
        self.auth.create_user(name, name, role, acting=HOST)

    def role(self, name: str, role: str) -> None:
        self.auth.update_user(name, role=role, acting=HOST)

    def settings_file(self) -> None:
        """The start of the server with a settings file that names two agents and a person."""
        with write_tx(self.db) as tx:
            for name in ("filed", "router-1"):
                config_loader.insert_agent(
                    tx,
                    config_loader.AgentSeed(
                        name=name, session="s", role="router" if name == "router-1" else "lead"
                    ),
                    "t",
                    action=SETUP,
                )
            config_loader.insert_users(
                tx,
                [config_loader.UserSeed(id="kim", display_name="Kim", role="member")],
                "t",
                action=SETUP,
            )

    def revisions(self) -> int:
        rows = self.db.query("SELECT 1 FROM project_access_revisions")
        return len(rows)

    def held(self, name: str) -> set[str]:
        with self.db.reading() as window:
            return {role.id for role in held_roles(window, name, "pr_1")}

    def check(self) -> None:
        """In every project everybody has exactly the roles of the mapping, by the owner's own
        comparison, which reads the standings in another way than the code that wrote them."""
        follow_the_mapping(self.app, OWNER)


STEPS: dict[str, Callable[[World], None]] = {
    "new agent": lambda w: w.agent("mate"),
    "new reading agent": lambda w: w.agent("post", external=True, reader=True),
    "settings file": lambda w: w.settings_file(),
    "member": lambda w: w.member("mate", True),
    "right here": lambda w: w.right("mate", "pr_1"),
    "right everywhere": lambda w: w.right("filed", None),
    "installation lead with a right": lambda w: w.installation_lead("filed"),
    "another installation lead": lambda w: w.installation_lead("leader"),
    "right gone": lambda w: w.no_right("mate"),
    "right everywhere gone": lambda w: w.no_right("filed"),
    "operator": lambda w: w.operator("mate", True),
    "no operator": lambda w: w.operator("mate", False),
    "another lead": lambda w: projects.update_project(
        w.db, w.bus, "alpha", actor_id="ada", lead_id="mate"
    ),
    "no member": lambda w: w.member("mate", False),
    "new project": lambda w: projects.create_project(
        w.db, slug="later", key="LA", name="Later", lead_id="leader", actor_id="ada"
    ),
    "new person": lambda w: w.person("sam"),
    "new admin": lambda w: w.person("boss", "admin"),
    "to admin": lambda w: w.role("sam", "admin"),
    "no admin": lambda w: w.role("sam", "member"),
    "person off": lambda w: w.auth.update_user("sam", disabled=True, acting=HOST),
    "agent off": lambda w: agent_admin.patch_agent(
        w.db,
        w.bus,
        actor_id="ada",
        owner_user_id="ada",
        name="filed",
        changes={"disabled": True},
        revision=w.revision("filed"),
        authorization=OWNER,
    ),
}


@pytest.fixture
def world(project_db: Database) -> World:
    return World(project_db)


def test_after_every_road_the_stored_roles_are_those_of_the_mapping(world: World) -> None:
    world.seed()
    world.check()
    for name, step in STEPS.items():
        step(world)
        try:
            world.check()
        except AssertionError as wrong:
            raise AssertionError(f"the roles do not follow: {name}") from wrong


def test_without_a_seed_every_road_goes_as_before_and_writes_no_role(world: World) -> None:
    for step in STEPS.values():
        step(world)
    assert not world.revisions() and not world.db.query("SELECT 1 FROM project_roles")
    assert not world.db.query("SELECT 1 FROM events WHERE type='project-access.revised'")


def test_a_start_that_changes_nothing_writes_no_revision(world: World) -> None:
    world.seed()
    world.settings_file()
    before = world.revisions()
    world.settings_file()
    assert world.revisions() == before


def _break(world: World, what: str) -> None:
    with world.db.write() as conn:
        conn.execute(
            f"CREATE TRIGGER broken BEFORE {what} BEGIN SELECT RAISE(ABORT, 'broken'); END"
        )


@pytest.mark.parametrize(
    "step", ["new agent", "new person", "operator", "right here", "to admin", "settings file"]
)
def test_a_standing_without_its_roles_is_not_given(world: World, step: str) -> None:
    world.seed()
    for name in ("mate", "sam"):
        if step not in ("new agent", "new person"):
            world.agent(name) if name == "mate" else world.person(name)
    tables = ("principals", "agents", "users", "agent_rights", "project_roles", "events")
    before = {t: [tuple(r) for r in world.db.query(f"SELECT * FROM {t}")] for t in tables}
    _break(world, "INSERT ON project_access_revisions")
    with pytest.raises((sqlite3.Error, ApiError)):
        STEPS[step](world)
    assert before == {t: [tuple(r) for r in world.db.query(f"SELECT * FROM {t}")] for t in tables}


@pytest.mark.parametrize(
    ("given", "taken", "who", "left"),
    [
        ("operator", "no operator", "mate", set()),
        ("right here", "right gone", "mate", {"viewer"}),
        ("to admin", "no admin", "sam", set()),
        ("installation lead with a right", "another installation lead", "filed", {"viewer"}),
    ],
)
def test_a_fault_in_the_roles_never_stops_a_standing_from_being_taken(
    world: World, given: str, taken: str, who: str, left: set[str]
) -> None:
    world.seed()
    for step in ("new agent", "new person", "settings file"):
        STEPS[step](world)
    STEPS[given](world)
    if taken == "another installation lead":  # and the new one loses the role of its right
        world.right("leader", None)
    _break(world, "INSERT ON project_access_revisions")
    STEPS[taken](world)
    standing = world.db.query_one(
        "SELECT coalesce(u.role,'') || coalesce(a.is_operator,0) || coalesce(a.is_crewhub_lead,0)"
        " || (SELECT count(*) FROM agent_rights WHERE agent_id=p.id AND revoked_at IS NULL) AS s"
        " FROM principals p LEFT JOIN users u ON u.principal_id=p.id"
        " LEFT JOIN agents a ON a.principal_id=p.id WHERE p.id=?",
        (who,),
    )
    assert standing is not None and standing["s"] == ("member000" if who == "sam" else "000")
    assert world.held(who) == left


def test_who_is_no_longer_admin_is_a_member_in_the_open_session_at_once(world: World) -> None:
    world.seed()
    world.person("boss", "admin")
    with world.db.write() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash,user_id,created_at,last_seen_at,expires_at)"
            " VALUES (?,'boss','t','t',?)",
            (token_hash("open"), iso_after(3600)),
        )
    for role, held in (("admin", set()), ("member", PERSON)):
        world.role("boss", role)
        session = world.auth.resolve_session("open")
        assert session is not None and session.row.role == role
        assert world.held("boss") == held
    with pytest.raises(ApiError, match="last enabled admin"):
        world.role("ada", "member")


def test_a_role_given_by_hand_that_could_not_be_ended_does_not_come_back(world: World) -> None:
    world.seed()
    STEPS["new agent"](world)
    world.member("mate", True)
    revision = len(access.revisions(world.db, "pr_1")) + 1
    with world.db.write() as conn:
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_1',?,'hand','save','ada','t')",
            (revision,),
        )
        conn.execute(
            "INSERT INTO project_roles VALUES ('pr_1','mate','triager','admin',?,NULL)", (revision,)
        )
    _break(world, "UPDATE ON project_roles WHEN OLD.principal_id='mate'")
    world.member("mate", False)
    with world.db.write() as conn:
        conn.execute("DROP TRIGGER broken")
    world.operator("mate", True)
    world.check()


@pytest.mark.parametrize("action", ["agents.create", "rights.grant", "rights.revoke"])
def test_a_confirmed_standing_leaves_the_same_audit_after_a_seed(action: str) -> None:
    function = asked.delegations_wrapped(asked.LISTED[action])
    audits = []
    for seeded in (False, True):
        with closing(asked.world()) as db:
            app = AppState(Settings.model_construct(owner_user_id=asked.OWNER), db, Bus())
            asked.project(db, "first")
            if seeded:
                seed_from_the_mapping(app, asked.OWNER_P)
            _, audit = through(db, function, **asked.RECIPES[action](db))
            audits.append(audit)
            if seeded:
                follow_the_mapping(app, asked.OWNER_P)
    assert audits[0] == audits[1] and len(audits[0]) == 2
