"""CL-853: the one place where a write asks the roles, and what a change that the owner confirmed covers there.
The confirmed requests go over the real road (bind, click, verify, consume); the question is put inside their own transaction."""

import ast
import asyncio
import contextlib
import inspect
import re
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import Request

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import caller
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.authorize import admin_route_allowed
from crewhub_loops.auth.deps import bound_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations, held_roles, project_access, projects, role_asks
from crewhub_loops.domain.tx import Tx, write_tx


def switch(db: Database, value: str) -> None:
    with db.write() as conn:
        if not conn.execute("SELECT 1 FROM project_access_seed").fetchall():
            conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','x','t')")
        conn.execute(
            "INSERT INTO global_features (key,value,updated_at,updated_by) VALUES ('roles_enforced',?,'t',?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (value, asked.OWNER),
        )


@pytest.fixture
def db() -> Iterator[Database]:
    with closing(asked.world()) as world:
        yield world


def ids(db: Database) -> dict[str, str]:
    return {r["slug"]: r["id"] for r in db.query("SELECT id, slug FROM projects")}


def carry(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    question: Callable[[Tx], None],
    **kwargs: Any,
) -> None:
    """One request over the real road, with `question` right after it was used up, in its transaction."""
    write = asked.LISTED[action]

    def call() -> None:
        asked.delegations_wrapped(write)(
            **asked.standard(write.function, db, asked.ASK, asked.ASK.id, **kwargs)
        )

    with pytest.raises(ApiError) as waiting:
        call()
    with write_tx(db) as tx:
        delegations.confirm(
            tx, str(waiting.value.detail["delegationId"]), asked.OWNER_P, asked.OWNER
        )  # type: ignore[index]
    line = delegations.system_line

    def then(tx: Tx, *args: Any) -> None:
        line(tx, *args)
        question(tx)

    monkeypatch.setattr(delegations, "system_line", then)
    call()


def yes(tx: Tx, action: str, project: str, thing: str | None = None) -> bool:
    before = len(role_asks.answers(tx))
    role_asks.ask(tx, asked.ASK.id, action, project, thing=thing)
    (answer,) = role_asks.answers(tx)[before:]
    assert answer.why == ("confirmed" if answer.allowed else "no role")
    return answer.allowed


def test_the_table_is_the_list_of_requests_and_the_list_of_routes() -> None:
    assert set(role_asks.CONFIRMED) == set(asked.LISTED)
    of_a_project = {a.id for a in catalogue.ACTIONS if a.scope == "project"}
    roads = {
        action
        for (method, path), actions in catalogue.ROADS.items()
        if admin_route_allowed(method, re.sub(r"\{[^}]+\}", "1", path))
        for action in actions
    }
    assert {a for row in role_asks.CONFIRMED.values() for a in row} == roads & of_a_project


def test_every_field_of_a_project_edit_has_its_action() -> None:
    """A new field that is not in the table covers nothing; here it is noticed."""
    taken = set(inspect.signature(projects.update_project).parameters)
    no_field = {
        "db",
        "bus",
        "slug",
        "actor_id",
        "revision",
        "known_types",
        "reserved",
        "after_commit",
        "owner_user_id",
        "authorization",
    }
    assert taken - no_field == set(role_asks.PATCH_FIELDS)
    assert set(role_asks.PATCH_FIELDS.values()) == set(role_asks.CONFIRMED["projects.patch"])


CASES = {
    "color": ({"color": "coral"}, "project.configure"),
    "no icon": ({"icon": None}, "project.configure"),
    "lead": ({"lead_id": "ops-lead"}, "project.lead"),
    "folder": ({"extra_folders": ["/srv/x"]}, "project.admin_fields"),
}


@pytest.mark.parametrize("name", CASES)
def test_a_confirmed_field_covers_its_own_action_in_its_own_project_only(
    db: Database, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    fields, mine = CASES[name]
    asked.project(db)
    asked.project(db, "beta")
    switch(db, '"log"')
    at, seen = ids(db), []

    def question(tx: Tx) -> None:
        seen.extend(a for a in role_asks.CONFIRMED["projects.patch"] if yes(tx, a, at["alpha"]))
        assert not yes(tx, mine, at["beta"])
        assert not yes(tx, mine, at["alpha"], "something in it")
        assert not yes(tx, "project.labels", at["alpha"])

    revision = db.query("SELECT revision FROM projects WHERE slug='alpha'")[0]["revision"]
    carry(db, monkeypatch, "projects.patch", question, slug="alpha", revision=revision, **fields)
    assert seen == [mine]


def things(db: Database, action: str) -> dict[str, Any]:
    if action.startswith("labels."):  # the recipe's own label is for all projects
        asked.project(db)
        make = asked.LISTED["labels.create"].function
        label = asked.as_owner(db, make, name="Mine", color="coral", project_slug="alpha")
        more = {"name": "Other"} if action == "labels.patch" else {}
        return {
            "kwargs": {
                "label_id": label["id"],
                "project_slug": "alpha",
                "revision": label["revision"],
                **more,
            },
            "mine": label["id"],
        }
    kwargs = asked.RECIPES[action](db)
    table = {"labels": "labels", "repos": "project_repos", "milestones": "milestones"}[
        action.partition(".")[0]
    ]
    mine = str(
        kwargs.get("label_id")
        or kwargs.get("repo_id")
        or db.query(f"SELECT id FROM {table}")[0]["id"]
    )
    return {"kwargs": kwargs, "mine": mine}


@pytest.mark.parametrize(
    "action",
    [
        "labels.patch",
        "labels.delete",
        "repos.patch",
        "repos.retire",
        "milestones.patch",
        "milestones.archive",
    ],
)
def test_a_confirmed_thing_covers_no_other_thing_in_the_same_project(
    db: Database, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    made = things(db, action)
    switch(db, '"log"')
    at, (does,) = ids(db), role_asks.CONFIRMED[action]
    said: list[bool] = []

    def question(tx: Tx) -> None:
        said.extend(
            [
                yes(tx, does, at["alpha"], made["mine"]),
                yes(tx, does, at["alpha"], "another"),
                yes(tx, does, at["alpha"]),
            ]
        )

    carry(db, monkeypatch, action, question, **made["kwargs"])
    assert said == [True, False, False]


@pytest.mark.parametrize("member", [True, False])
def test_a_membership_covers_that_agent_that_project_and_that_direction(
    db: Database, monkeypatch: pytest.MonkeyPatch, member: bool
) -> None:
    asked.project(db)
    asked.project(db, "beta")
    switch(db, '"log"')
    at = ids(db)
    does, other = "project.members_add", "project.members_remove"
    if not member:
        does, other = other, does

    def question(tx: Tx) -> None:
        assert yes(tx, does, at["alpha"], "worker")
        assert not yes(tx, does, at["alpha"], "ops-lead")
        assert not yes(tx, does, at["beta"], "worker")
        assert not yes(tx, other, at["alpha"], "worker")
        role_asks.ask(tx, "worker", does, at["alpha"], thing="worker")  # somebody else, beside it
        assert not role_asks.answers(tx)[-1].allowed

    carry(db, monkeypatch, "membership.set", question, name="worker", slug="alpha", member=member)


def test_a_label_for_all_projects_covers_nothing_in_a_project_even_one_named_global(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked.project(db, "global")
    switch(db, '"log"')
    at = ids(db)
    said: list[bool] = []
    carry(
        db,
        monkeypatch,
        "labels.create",
        lambda tx: said.append(yes(tx, "project.labels", at["global"])),
        name="Zed",
        color="coral",
    )
    assert said == [False]


def test_a_new_project_covers_its_lead_only_when_a_lead_was_asked() -> None:
    assert role_asks._asked("projects.create", {"lead_id": "worker"}) == {"project.lead"}
    assert role_asks._asked("projects.create", {"lead_id": None}) == set()
    assert role_asks._asked("projects.new_kind", {}) == set()


def test_the_admin_key_without_a_request_may_nothing_and_a_confirmed_one_ends_with_its_transaction(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked.project(db)
    switch(db, "true")
    at = ids(db)["alpha"]
    carry(
        db,
        monkeypatch,
        "projects.patch",
        lambda tx: role_asks.ask(tx, asked.ASK.id, "project.configure", at),
        slug="alpha",
        revision=1,
        name="New",
    )
    token = caller.current.set(asked.LEAD)
    try:
        with pytest.raises(ApiError) as no, write_tx(db) as tx:
            role_asks.ask(tx, asked.ASK.id, "project.configure", at)
    finally:
        caller.current.reset(token)
    assert (no.value.code, no.value.detail) == (
        "forbidden",
        {"reason": "no_role", "action": "project.configure"},
    )
    assert not db.query("SELECT 1 FROM project_roles WHERE principal_id='ops-lead'")


def test_an_admin_key_holds_no_role_of_its_agent_for_the_status_rules_either(db: Database) -> None:
    asked.project(db)
    at = ids(db)["alpha"]
    with db.write() as conn:
        conn.execute("UPDATE projects SET lead_id='ops-lead' WHERE id=?", (at,))
    with write_tx(db) as tx:
        assert held_roles.kinds_and_roles(tx, "ops-lead", at)[0] == ("designated_lead",)
        token = caller.current.set(asked.LEAD)
        try:
            assert held_roles.kinds_and_roles(tx, "ops-lead", at) == (("admin_key",), ())
            assert held_roles.kinds_and_roles(tx, "worker", at)[0] == ("agent",)
        finally:
            caller.current.reset(token)


@pytest.mark.parametrize(
    ("stored", "position"),
    [
        ("true", "on"),
        ('"log"', "log"),
        ("false", "off"),
        ("1", None),
        ('"on"', None),
        ("null", None),
    ],
)
def test_only_two_values_do_something_and_log_is_off_for_everybody_else(
    db: Database, stored: str, position: str | None
) -> None:
    """Any other value, or one of the two before the roles are filled in, is unreadable: that is
    never off."""

    def said(read: Callable[[Database], str]) -> str | None:
        try:
            return read(db)
        except project_access.SwitchUnreadableError:
            return None

    assert (said(project_access.position), said(project_access.access_state)) == ("off", "unseeded")
    with db.write() as conn:  # before the first filling
        conn.execute(
            "INSERT INTO global_features (key,value,updated_at,updated_by)"
            " VALUES ('roles_enforced',?,'t',?)",
            (stored, asked.OWNER),
        )
    assert said(project_access.position) == ("off" if stored == "false" else None)
    assert said(project_access.access_state) == ("unseeded" if stored == "false" else None)
    switch(db, stored)
    assert said(project_access.position) == position
    state = None if position is None else "active" if position == "on" else "seeded"
    assert said(project_access.access_state) == state


def test_off_reads_nothing_log_refuses_nothing_and_on_refuses(db: Database) -> None:
    asked.project(db)
    at = ids(db)["alpha"]

    caught: list[str] = []

    def ask(who: str, action: str = "ticket.create") -> tuple[bool, ...]:
        with write_tx(db) as tx:
            role_asks.ask(tx, who, action, at)
            caught.extend(a.why for a in role_asks.answers(tx))
            return tuple(a.allowed for a in role_asks.answers(tx))

    assert ask("worker") == ask("worker", "ticket.typo") == ()
    switch(db, '"log"')
    assert ask("worker") == (False,)
    assert ask(asked.OWNER) == (True,)
    assert ask("system") == ()
    assert ask("nobody") == (False,)
    before = len(caught)
    ask("worker", "project.create_archive")
    ask("worker", "ticket.typo")
    assert caught[before:] == ["fault", "fault"]
    switch(db, "true")
    assert ask(asked.OWNER) == (True,)
    with pytest.raises(ApiError):
        ask("worker")
    with pytest.raises(ValueError, match="no action of a project"):
        ask("worker", "project.create_archive")
    with pytest.raises(KeyError):
        ask("worker", "ticket.typo")


@pytest.mark.parametrize("damaged", ["project_access.live_roles_of", "role_contents.in_project"])
def test_roles_that_cannot_be_read_stop_only_who_needs_one_and_only_when_on(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    damaged: str,
) -> None:
    asked.project(db)
    at = ids(db)["alpha"]
    switch(db, '"log"')
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES (?,1,'seed1','seed','x','t')",
            (at,),
        )
        conn.execute(
            "INSERT INTO project_roles VALUES (?,'worker','contributor','legacy',1,NULL)", (at,)
        )

    def ask(who: str) -> list[str]:
        with write_tx(db) as tx:
            role_asks.ask(tx, who, "ticket.create", at)
            return [a.why for a in role_asks.answers(tx)]

    assert ask("worker") == ask(asked.OWNER) == ["role"]

    def broken(*_: object) -> None:
        raise RuntimeError("no")

    monkeypatch.setattr(f"crewhub_loops.domain.{damaged}", broken)
    assert (ask("worker"), ask(asked.OWNER)) == (["fault"], ["role"])
    switch(db, "true")
    assert ask(asked.OWNER) == ["role"]  # an admin needs no role, so nothing is read
    caplog.clear()
    with pytest.raises(ApiError) as refused:
        ask("worker")
    assert (refused.value.code, refused.value.status) == ("roles_unreadable", 503)
    assert refused.value.message == (
        "The roles of this project cannot be read, so nothing was saved. Tell an admin of crewhub."
    )
    assert not refused.value.detail  # the cause stands in the log only
    assert "RuntimeError: no" in caplog.text


def test_every_request_that_logs_in_leaves_its_caller_for_the_write() -> None:
    async def login() -> bool:
        request = Request({"type": "http", "method": "POST", "headers": []})
        await bound_principal(request, asked.LEAD)
        return caller.current.get() is asked.LEAD

    assert asyncio.run(login())
    assert caller.current.get() is None


def wrong_words(source: str) -> list[str]:
    """Every use of the module `role_asks` in a file that is not `role_asks.ask(tx, who, "<an action of a project>", ...)`."""
    of_a_project = {a.id for a in catalogue.ACTIONS if a.scope == "project"}
    tree = ast.parse(source)
    good, wrong = set(), []
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        if ast.unparse(call.func) == "role_asks.ask":
            good.add(id(call.func))
            word = call.args[2] if len(call.args) > 2 else None
            if not isinstance(word, ast.Constant) or word.value not in of_a_project:
                wrong.append(ast.unparse(call))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "ask" and id(node) not in good:
            if "role_asks" in ast.unparse(node):
                wrong.append(ast.unparse(node))
        if isinstance(node, ast.ImportFrom | ast.Import):
            whole = isinstance(node, ast.Import) or str(node.module).endswith("role_asks")
            wrong += [n.name for n in node.names if "role_asks" in n.name and n.asname]
            wrong += [ast.unparse(node)] if whole and "role_asks" in ast.unparse(node) else []
    return wrong


def test_every_caller_names_an_action_of_a_project_in_so_many_words() -> None:
    """While the roles are off or on `log` a wrong word does nothing, so nobody would notice it."""
    good = 'role_asks.ask(tx, who, "ticket.create", project)'
    assert wrong_words(good) == []
    for bad in (
        good.replace("ticket.create", "ticket.typo"),
        good.replace("ticket.create", "project.create_archive"),
        good.replace('"ticket.create"', "word"),
        "from crewhub_loops.domain.role_asks import ask",
        "from crewhub_loops.domain import role_asks as r",
        "import crewhub_loops.domain.role_asks",
        "later = role_asks.ask",
    ):
        assert wrong_words(bad), bad
    source = Path(role_asks.__file__).parents[1]
    texts = {f: f.read_text() for f in source.rglob("*.py") if f.name != "role_asks.py"}
    found = {str(f): wrong_words(t) for f, t in texts.items() if "role_asks" in t}
    assert not {f: w for f, w in found.items() if w}


@pytest.mark.parametrize("who", [asked.OWNER, "worker"])
def test_an_account_that_is_off_gets_no_yes_an_admin_included(db: Database, who: str) -> None:
    asked.project(db)
    at = ids(db)["alpha"]
    switch(db, '"log"')
    table = "users" if who == asked.OWNER else "agents"
    for off in (0, 1):
        with db.write() as conn:
            conn.execute(f"UPDATE {table} SET disabled=? WHERE principal_id=?", (off, who))
        with write_tx(db) as tx:
            role_asks.ask(tx, who, "ticket.create", at)
            (answer,) = role_asks.answers(tx)
            assert answer.allowed == (who == asked.OWNER and not off)
            kinds, roles = held_roles.kinds_and_roles(tx, who, at)
            assert (kinds == ()) == bool(off) and (roles == () or not off)


@pytest.mark.parametrize("by_name", [False, True])
def test_a_part_that_is_taken_back_takes_its_answers_with_it(db: Database, by_name: bool) -> None:
    """Both roads of a savepoint, one inside the other and with a name that is used twice."""
    asked.project(db)
    at = ids(db)["alpha"]
    switch(db, '"log"')

    def ask(tx: Tx, action: str) -> None:
        role_asks.ask(tx, "worker", action, at)

    def part(tx: Tx, action: str, inner: str | None, fails: bool) -> None:
        def body() -> None:
            ask(tx, action)
            if inner is not None:
                part(tx, inner, None, not fails)
            if fails:
                raise KeyError(action)

        if not by_name:
            with contextlib.suppress(KeyError), tx.savepoint():
                body()
            return
        tx.execute("SAVEPOINT same")
        try:
            body()
        except KeyError:
            tx.execute("ROLLBACK TO SAVEPOINT same")
        tx.execute("RELEASE SAVEPOINT same")

    with write_tx(db) as tx:
        ask(tx, "ticket.create")
        part(tx, "ticket.assign", "ticket.progress", fails=True)  # the inner one was kept: gone too
        part(tx, "ticket.set_fields", "ticket.link", fails=False)  # only the inner one is gone
        ask(tx, "comment.create")
        assert [a.action for a in role_asks.answers(tx)] == [
            "ticket.create",
            "ticket.set_fields",
            "comment.create",
        ]


def test_a_refusal_stays_when_the_part_around_it_is_taken_back(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked.project(db)
    at = ids(db)["alpha"]
    monkeypatch.setattr(project_access, "position", lambda _: "on")
    with write_tx(db) as tx:
        with pytest.raises(ApiError), tx.savepoint():
            role_asks.ask(tx, asked.OWNER, "ticket.create", at)
            role_asks.ask(tx, "worker", "ticket.create", at)
        (answer,) = role_asks.answers(tx)
        assert (answer.actor_id, answer.refused) == ("worker", True)


def test_a_confirmed_request_belongs_to_its_transaction_and_to_the_part_that_stays(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked.project(db)
    switch(db, '"log"')
    at, first, use = ids(db)["alpha"], [], delegations.authorize_mutation

    def twice(tx: Tx, authorization: Any, who: str) -> Any:
        with pytest.raises(ApiError, match="back"), tx.savepoint():
            use(tx, authorization, who)
            raise ApiError("conflict", "back")
        assert not yes(tx, "project.configure", at)  # the request is unused again
        return use(tx, authorization, who)

    def question(tx: Tx) -> None:
        if tx in first:
            assert yes(tx, "project.configure", at)
        first.append(tx)  # held on to: it is not cleaned up while the second one asks

    monkeypatch.setattr(delegations, "authorize_mutation", twice)
    carry(db, monkeypatch, "projects.patch", question, slug="alpha", revision=1, name="New")
    assert len(first) == 2
    with write_tx(db) as second:
        assert delegations.confirmed(first[0], asked.ASK.id) is not None
        assert not yes(second, "project.configure", at)


def test_an_empty_release_changes_nothing_and_covers_nothing() -> None:
    assert role_asks._asked("projects.patch", {"release": {}, "name": "New"}) == {
        "project.configure"
    }
    assert role_asks._asked("projects.patch", {"release": {"repo": "r"}}) == {
        "project.admin_fields"
    }
