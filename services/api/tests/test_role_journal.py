"""CL-853: every road that changes who has a role tells the write journal which rows and by what."""

import ast
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

import crewhub_loops
import test_first_version as first
import test_lead_triage_follows as triage
import test_plugin_intake_host as host
import test_restriction_conversion as people
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.service import HOST, Acting, AuthService
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agents,
    lead_triage,
    owner_requests,
    project_access_seed,
    projects,
    restriction,
    write_journal,
)
from crewhub_loops.domain.tutorial import start as start_tutorial
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.seed import importer
from test_project_access_seed import _config
from test_standing_roles import OWNER, STEPS, World
from test_write_journal import _break as break_journal

TABLES = {"project_access_revisions", "project_roles"}
# After each revision a row that no road named, by the database itself: right after the scope.
PLANTED = """CREATE TRIGGER planted AFTER INSERT ON events
 WHEN NEW.type='project-access.revised' BEGIN
 INSERT INTO project_roles (project_id,principal_id,role,source,from_rev)
 SELECT project_id,'ghost'||NEW.seq,'viewer','legacy',max(revision)
 FROM project_access_revisions WHERE project_id=NEW.project_id; END"""
SETUP, OWN = ("setup",), ("own state",)
USERS, MAKE, LEAD = ("settings.users",), ("project.create_archive",), ("project.lead",)
MANAGE, FIRST, SWITCH = ("project.manage_access",), ("project.first_roles",), ("plugin.switch",)

app = host.app
on = triage.on
member = people.member


@pytest.fixture
def said(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """The action of every new revision, as the journal gets it."""
    found: list[tuple[str, ...]] = []
    real = write_journal.authorize

    def listen(tx: Any, actions: Any, rows: Any, *, own_state: bool = False) -> Any:
        found.append(OWN if own_state else actions)
        return real(tx, actions, rows, own_state=own_state)

    monkeypatch.setattr(restriction, "authorize", listen)
    monkeypatch.setattr(project_access_seed, "authorize", listen)
    return found


def plant(db: Database, planted: bool) -> None:
    write_journal.sandbox(db)
    if planted:
        with db.write() as conn:
            conn.execute(PLANTED)


def journal(kind: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for (table, _, k), n in write_journal.counts().items():
        if table in TABLES and k == kind:
            out[table] = out.get(table, 0) + n
    return out


def walk(
    db: Database,
    said: list[tuple[str, ...]],
    road: Callable[[], object],
    action: tuple[str, ...],
    *,
    revisions: int | None = None,
    planted: bool = False,
) -> None:
    """The road writes its roles by this action alone, each row in its own kind of count."""
    write_journal.reset_process_state()
    said.clear()
    road()
    assert said and set(said) == {action}, (said, action)
    rows = journal("setup" if action == SETUP else "covered")
    assert rows["project_access_revisions"] == len(said)
    assert not journal("covered" if action == SETUP else "setup")
    assert journal("uncovered") == ({"project_roles": len(said)} if planted else {})


# What each step of the world is. The rest of them changes no role here.
ACTIONS: dict[str, tuple[str, ...]] = {
    "new agent": IDENTITY,
    "settings file": SETUP,
    "member": ("project.members_add",),
    "right here": IDENTITY,
    "right everywhere": IDENTITY,
    "installation lead with a right": IDENTITY,
    "another installation lead": IDENTITY,
    "right gone": IDENTITY,
    "right everywhere gone": IDENTITY,
    "operator": IDENTITY,
    "no operator": IDENTITY,
    "another lead": LEAD,
    "new project": MAKE,
    "new person": SETUP,
    "to admin": IDENTITY,
    "no admin": IDENTITY,
}


@pytest.mark.parametrize("planted", [False, True])
def test_every_change_of_a_standing_names_its_rows(
    project_db: Database, said: list[tuple[str, ...]], planted: bool
) -> None:
    plant(project_db, planted)
    world = World(project_db)
    world.seed()
    for name, step in STEPS.items():
        if name in ACTIONS:
            walk(project_db, said, lambda s=step: s(world), ACTIONS[name], planted=planted)
        else:
            said.clear()
            step(world)
            assert not said, name


@pytest.mark.parametrize("planted", [False, True])
def test_every_other_road_names_its_rows(
    on: AppState,  # noqa: F811
    said: list[tuple[str, ...]],
    planted: bool,
) -> None:
    plant(on.db, planted)

    def go(road: Callable[[], object], action: tuple[str, ...]) -> None:
        walk(on.db, said, road, action, planted=planted)

    def joined(value: bool) -> None:
        agents.set_membership(
            on.db, None, "mate", "alpha", member=value, actor_id="ada", owner_user_id="ada"
        )

    def removed() -> None:
        """The run of the owner's confirmed request; nothing of it is kept for the next road."""
        row = projects.get_project(on.db, "alpha")
        plan = {"slug": "alpha", "revision": row["revision"]}
        request: Any = {"target": "mate", "expect": json.dumps({"archive": [plan]})}
        with on.db.write() as conn:
            conn.execute("UPDATE projects SET lead_id='mate' WHERE id='pr_1'")
        with pytest.raises(StopIteration), write_tx(on.db) as tx:
            restriction.roles_given(tx, "mate", "pr_1", actor_id="ada", action=IDENTITY)
            lead_triage.follow(tx, "pr_1", actor_id="ada", trigger="lead", action=IDENTITY)
            owner_requests._agent_remove_run(tx, request, "ada")
            write_journal.observe(tx)
            raise StopIteration
        with on.db.write() as conn:
            conn.execute("UPDATE projects SET lead_id='leader' WHERE id='pr_1'")

    def archived(change: Any) -> None:
        row = on.db.query_one("SELECT revision FROM projects WHERE id='pr_1'")
        assert row is not None
        change(
            on.db,
            None,
            "alpha",
            revision=row["revision"],
            actor_id=triage.ADMIN.id,
            authorization=triage.ADMIN,
        )

    go(lambda: triage._lead(on, "mate"), LEAD)
    go(lambda: triage._lead(on, "leader"), LEAD)
    go(lambda: joined(True), ("project.members_add",))
    go(lambda: joined(False), ("project.members_remove",))
    go(lambda: triage._agent(on, disabled=True), IDENTITY)
    go(lambda: triage._agent(on, disabled=False), IDENTITY)
    go(lambda: archived(projects.archive_project), MAKE)
    go(lambda: archived(projects.restore_project), MAKE)
    go(removed, IDENTITY)  # with an archive in it, but the owner said yes to a removal
    go(lambda: triage._intake(on, False, 1), SWITCH)
    go(lambda: triage._intake(on, True, 2), SWITCH)
    host_road = triage.AgentKeys(on.db).update_agent
    go(lambda: host_road("leader", disabled=True, herdr_session=None), IDENTITY)


@pytest.mark.parametrize("planted", [False, True])
def test_the_first_roles_and_those_by_hand_name_their_rows(
    project_db: Database,
    said: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
    planted: bool,
) -> None:
    plant(project_db, planted)
    roads: list[AppState] = []
    go: Callable[..., None] = lambda road, action: walk(  # noqa: E731
        project_db, said, road, action, planted=planted
    )
    go(lambda: roads.append(first.app.__wrapped__(project_db)), FIRST)  # type: ignore[attr-defined]
    app = roads[0]
    first._beta(app, monkeypatch)
    go(lambda: first._give(app, first._show(app)), FIRST)
    go(lambda: first._by_hand(app, "give", "triager", "sam", "beta"), MANAGE)
    go(lambda: first._by_hand(app, "take", "triager", "sam", "beta"), MANAGE)
    with patch.object(importer, "load_config", return_value=_config()):
        go(lambda: importer.import_missing(project_db, Path("fixture")), SETUP)
    projects.update_project(project_db, None, "gamma", actor_id="ada", lead_id="leader")
    go(
        lambda: agents.remove_agent(project_db, None, actor=OWNER, name="third"),
        IDENTITY,
    )


@pytest.mark.parametrize("planted", [False, True])
def test_a_restriction_names_the_rows_it_ends_and_gives(
    member: Database,  # noqa: F811
    said: list[tuple[str, ...]],
    planted: bool,
) -> None:
    plant(member, planted)
    people._seed(member)
    mark = restriction.preview_marking(member, "pat", "ada", "ada")["hash"]
    walk(member, said, lambda: people._mark(member, mark), USERS, planted=planted)
    shown = people._preview(member, people.CHOSEN)["hash"]
    walk(
        member, said, lambda: people._convert(member, people.CHOSEN, shown), USERS, planted=planted
    )


@pytest.mark.parametrize("planted", [False, True])
def test_a_request_of_a_person_never_counts_as_setup(
    project_db: Database, said: list[tuple[str, ...]], planted: bool
) -> None:
    plant(project_db, planted)
    world = World(project_db)
    world.seed()
    acting = Acting("ada", "ada")
    with patch("crewhub_loops.domain.user_access.authorize_create"):
        walk(
            project_db,
            said,
            lambda: world.auth.create_user("kim", "Kim", "member", None, acting=acting),
            USERS,
            planted=planted,
        )
    walk(
        project_db,
        said,
        lambda: AuthService(project_db).create_user("lou", "Lou", "member", None, acting=HOST),
        SETUP,
        planted=planted,
    )


def test_who_becomes_or_stops_being_admin_counts_under_the_right_for_admins(
    project_db: Database, said: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    world, acting = World(project_db), Acting("ada", "ada")
    world.seed()
    world.auth.create_user("kim", "Kim", "member", None, acting=acting)
    assert set(said) == {USERS}
    admins = ("settings.users_admin",)
    change = world.auth.update_user
    walk(project_db, said, lambda: change("kim", role="admin", acting=acting), admins)
    both: Any = {"role": "member", "display_name": "Kimberly"}  # the heaviest of the two
    walk(project_db, said, lambda: change("kim", **both, acting=acting), admins)
    asked: list[tuple[str, ...]] = []  # a new admin gets no role row, so look at what is said
    monkeypatch.setattr(
        restriction, "standing_given", lambda *_, action, **__: asked.append(action)
    )
    world.auth.create_user("boss", "Boss", "admin", None, acting=acting)
    assert asked == [admins]


@pytest.mark.parametrize("planted", [False, True])
def test_the_roles_of_the_tutorial_are_somebodys_own(
    project_db: Database, said: list[tuple[str, ...]], planted: bool
) -> None:
    plant(project_db, planted)
    world = World(project_db)
    world.installation_lead("old-lead")
    world.seed()
    walk(
        project_db,
        said,
        lambda: start_tutorial(project_db, None, actor_id="ada", config_dir=CONFIG),
        OWN,
        planted=planted,
    )


CONFIG = Path(crewhub_loops.__file__).parents[4] / "config/generic"
PLACES = {
    "SETUP": {
        "auth/service.py::AuthService.create_user",  # only the operator's command
        "seed/config_loader.py::seed_all",
        "seed/importer.py::import_missing",
    },
    "OWN_STATE": {
        "domain/project_access_seed.py::_first_revision",  # these two only hand it on
        "domain/restriction.py::_revise",
        "domain/tutorial.py::start",
    },
}


def test_only_these_places_name_setup_or_an_own_state() -> None:
    """Setup is what runs without a person; a new place is a decision. No action has its name."""
    package = Path(crewhub_loops.__file__).parent
    found: dict[str, set[str]] = {name: set() for name in PLACES}

    def look(node: ast.AST, file: str, inside: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            word = getattr(child, "id", None) or getattr(child, "attr", None)
            named = getattr(getattr(child, "func", None), "id", None) in ("approval", "Approval")
            parts = child.args if named else getattr(child, "elts", None)
            alone = parts if isinstance(parts, list) and len(parts) == 1 else ()
            for part in alone:  # the word itself in place of its name
                word = {"setup": "SETUP", "own state": "OWN_STATE"}.get(
                    getattr(part, "value", None) or "", word
                )
            if word in found:
                found[word].add(f"{file}::{'.'.join(inside)}")
            named = isinstance(child, (ast.FunctionDef, ast.ClassDef))
            look(child, file, (*inside, child.name) if named else inside)  # type: ignore[attr-defined]

    for file in package.rglob("*.py"):
        text = file.read_text()
        where = file.relative_to(package).as_posix()
        if where != "domain/write_journal.py" and ("write_journal" in text or '"setup"' in text):
            look(ast.parse(text), where, ())
    assert found == PLACES
    from crewhub_loops.auth.permission_catalogue import ACTIONS as CATALOGUE

    assert not {a.id for a in CATALOGUE} & {*SETUP, *OWN}


def test_a_wrong_word_of_our_own_is_refused_and_one_of_a_plugin_is_only_counted(
    project_db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    ours = {"__name__": "crewhub_loops.domain.anything", "approval": write_journal.approval}
    for word in ("own_state", "setup ", "", "project.manage_acces"):
        with pytest.raises(ValueError):
            eval(f"approval({word!r})", ours)
    write_journal.sandbox(project_db)
    World(project_db).seed()
    write_journal.reset_process_state()
    # a plugin's: it shows by name, and stops nothing
    slip: Any = ("some-plugin.close", *write_journal.approval(["ticket.close"]))  # type: ignore[arg-type]
    with write_tx(project_db) as tx:
        restriction._revise(
            tx, "pr_1", "leader", "op_x", "save", "ada", (), ("triager",), action=slip
        )
    assert journal("uncovered") == {"project_access_revisions": 1, "project_roles": 1}
    assert not journal("covered") and write_journal.unknown_words() == [
        "(no action at all) (test_role_journal)",
        "some-plugin.close",
    ]
    assert "some-plugin" not in caplog.text  # the name is for an admin, on the page
    assert [r.levelname for r in caplog.records if "action unknown" in r.getMessage()] == [
        "ERROR"
    ] * 2


def _words(text: str) -> tuple[list[str], bool]:
    """The words a module makes an approval of, and whether it does only that, in the one way that
    a reader sees: a direct call, outside every function, of a word that stands there."""
    tree, words, fine = ast.parse(text), [], True
    direct: set[ast.AST] = set()

    def look(node: ast.AST, inside: bool) -> None:
        nonlocal fine
        for child in ast.iter_child_nodes(node):
            called = getattr(child, "func", None)
            if "approval" in (getattr(called, "id", None), getattr(called, "attr", None)):
                assert isinstance(child, ast.Call) and called is not None
                direct.add(called)
                word = child.args[0].value if isinstance(child.args[0], ast.Constant) else None
                fine = fine and not inside and isinstance(word, str)
                words.append(str(word))
            elif isinstance(child, ast.alias):
                fine = fine and not (child.name == "approval" and child.asname)
            elif child not in direct:
                named = {getattr(child, k, None) for k in ("id", "attr", "value")}
                fine = fine and "approval" not in {n for n in named if isinstance(n, str)}
            function = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            look(child, inside or function)

    look(tree, False)
    return words, fine


def _names_it(text: str) -> bool:
    """Whether a module reaches `write_journal.approval`: by its name, or through the module."""
    imported, modules = False, {"write_journal"}
    for node in ast.walk(tree := ast.parse(text)):
        if isinstance(node, ast.ImportFrom):
            for name in node.names:
                if name.name == "write_journal":
                    modules.add(name.asname or name.name)
                elif str(node.module).endswith("write_journal"):
                    imported = imported or name.name in ("approval", "*")
    return imported or any(
        isinstance(n, ast.Attribute)
        and n.attr == "approval"
        and getattr(n.value, "id", "") in modules
        for n in ast.walk(tree)
    )


def test_the_words_come_from_the_code_alone_so_no_data_can_stop_the_start() -> None:
    package = Path(crewhub_loops.__file__).parent
    seen: list[str] = []
    for file in (*package.rglob("*.py"), *(package.parents[3] / "plugins").rglob("*.py")):
        text = file.read_text()
        if "write_journal" in text and "approval" in text and _names_it(text):
            words, fine = _words(text)
            assert fine, file
            seen += words
    assert len(seen) >= 10 and set(seen) <= write_journal._ACTIONS


@pytest.mark.parametrize(
    "text",
    [
        "from x import approval as known",
        "known = approval",
        "words = list(map(approval, given))",
        "known = write_journal.approval",
        "known = getattr(write_journal, 'approval')",
        "USERS = approval(given)",
        "def later():\n    return approval('ticket.close')",
    ],
)
def test_a_word_cannot_come_in_by_another_way(text: str) -> None:
    assert not _words(text)[1]


def _all_kinds(world: World) -> None:
    for name in ("new agent", "member", "right here", "operator", "another lead"):
        STEPS[name](world)
    STEPS["new person"](world)


@pytest.mark.parametrize("fault", [TypeError, ValueError])
def test_a_fault_at_naming_never_stops_giving_or_taking(
    project_db: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: type[Exception],
) -> None:
    def broken(*_: object, **__: object) -> str:
        raise fault("planted")

    write_journal.sandbox(project_db)
    world = World(project_db)
    world.seed()
    write_journal.reset_process_state()
    monkeypatch.setattr(restriction, "row_key", broken)
    monkeypatch.setattr(project_access_seed, "row_key", broken)
    for name, step in STEPS.items():
        step(world)
        if name != "person off":  # nothing of the roles stays behind or is missing
            world.check()
    assert write_journal.status()["state"] == "on"
    assert not journal("covered") and not journal("setup") and journal("uncovered")
    for road in ("roles of a project", "first roles"):
        assert caplog.text.count(f"({road}, {fault.__name__})") == 1
    assert "planted" not in caplog.text


@pytest.mark.parametrize("part", ["wj_own", "wj_active"])
def test_a_broken_journal_never_stops_taking_away(project_db: Database, part: str) -> None:
    write_journal.sandbox(project_db)
    world = World(project_db)
    world.seed()
    _all_kinds(world)
    world.role("sam", "admin")
    for n, name in enumerate(("right gone", "no operator", "no admin")):
        write_journal.reset_process_state()
        world.agent(f"other-{n}")  # an ordinary write: the journal is there again
        break_journal(project_db, part)
        STEPS[name](world)
        world.check()
        assert write_journal.status()["state"] == "failed"
    write_journal.reset_process_state()
