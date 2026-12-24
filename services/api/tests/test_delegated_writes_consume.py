"""CL-643: every `@delegated_write` function consumes its confirmed request, and the decorator refuses one that does not.

THE LIST is read from the code: `delegations.DELEGATED_WRITES`, filled by the decorator as each function is defined (every module of `crewhub_loops.domain` is imported below, so a new
decorated function is in it). For each one the test runs the real bind -> verify -> confirm road in memory and shows that a SECOND call with the same confirmed request is refused
(`delegation_used`): had the function not consumed the request, the second call would pass. A decorated function that has no recipe in `RECIPES` fails the test, naming it (a recipe
says how to make one valid call of it: what to create first and what to send). A recipe whose function is gone fails too.

THE ENFORCEMENT (point 1) is shown on a throwaway decorated function that changes rows and skips its guard: the decorator makes it fail closed, in its own transaction, and the write
does not happen. Nothing of a person's call changes (no delegated request), nor does the order of any refusal."""

import dataclasses
import importlib
import inspect
import json
import pkgutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from typing import Any

import pytest

import crewhub_loops.domain as domain_package
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.events import ProjectAccessRevisedPayload
from crewhub_loops.contracts.permission_preview import PermissionPreviewRequest
from crewhub_loops.db.connection import Database, delegated_in_flight
from crewhub_loops.domain import delegations, project_access, project_access_seed, projects
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.domain.request_cards import FIELDS, WORDS
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from world_db import migrated

for module in pkgutil.walk_packages(domain_package.__path__, prefix="crewhub_loops.domain."):
    importlib.import_module(module.name)  # every decorator has run, in nested packages too

OWNER = OWNER_ID
OWNER_P = Principal(id=OWNER, kind="user", display_name="Owner", via="session", role="admin")
LEAD = Principal(
    id="ops-lead",
    kind="agent",
    display_name="ops-lead",
    via="key",
    agent_role="lead",
    key_scope="admin",
)
ASK = dataclasses.replace(LEAD, request_message="dm_1")


def world() -> Database:
    """The owner, the crewhub lead (admin key), a plain lead agent `worker`, the lead's chat thread and the owner's message in it."""
    db = Database(":memory:")
    migrated(db)
    now = now_iso()
    with db.write() as conn:
        for pid, kind in ((OWNER, "user"), ("ops-lead", "agent"), ("worker", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', ?)",
            (OWNER, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES ('ops-lead', 's', 'lead', 1)"
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES ('worker', 's', 'lead', 0)"
        )
        conn.execute(
            "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES ('th1', 'ops-lead', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at) VALUES ('dm_1', 'th1', ?, '{}', 'do it', 'c1', ?)",
            (OWNER, now),
        )
    return db


def as_owner(db: Database, function: Callable[..., Any], **kwargs: Any) -> Any:
    """A PERSON's call of a decorated function (it needs no delegation): what a recipe uses to make what the delegated call works on."""
    return function(**standard(function, db, OWNER_P, OWNER, **kwargs))


def standard(
    function: Callable[..., Any], db: Database, authorization: Principal, actor: str, **kwargs: Any
) -> dict[str, Any]:
    """The arguments every decorated function takes (the ones it names), and the recipe's own."""
    base = {
        "db": db,
        "bus": None,
        "actor_id": actor,
        "owner_user_id": OWNER,
        "authorization": authorization,
    }
    taken = inspect.signature(function).parameters
    return {**{k: v for k, v in base.items() if k in taken}, **kwargs}


def project(db: Database, slug: str = "alpha", **more: Any) -> dict[str, Any]:
    from crewhub_loops.domain import projects

    row = as_owner(
        db,
        projects.create_project,
        slug=slug,
        key=slug[:2].upper(),
        name=slug.title(),
        lead_id="worker",
        herdr_session="s",
        **more,
    )
    return dict(row)


# One recipe per decorated action: `recipe(db) -> the keyword arguments of ONE valid call` (what is not the five standard ones). It creates what the call works on first, as a person.
RECIPES: dict[str, Callable[[Database], dict[str, Any]]] = {}


def recipe(
    action: str,
) -> Callable[[Callable[[Database], dict[str, Any]]], Callable[[Database], dict[str, Any]]]:
    def register(
        function: Callable[[Database], dict[str, Any]],
    ) -> Callable[[Database], dict[str, Any]]:
        RECIPES[action] = function
        return function

    return register


@recipe("agents.create")
def _(db: Database) -> dict[str, Any]:
    return {"name": "fs-x", "display_name": "Fs X", "herdr_session": "s"}


@recipe("agents.patch")
def _(db: Database) -> dict[str, Any]:
    from crewhub_loops.domain import agent_admin

    as_owner(db, agent_admin.create_agent, name="fs-x", display_name="Fs X", herdr_session="s")
    revision = db.query_one("SELECT revision FROM agents WHERE principal_id = 'fs-x'")["revision"]
    return {"name": "fs-x", "revision": revision, "changes": {"display_name": "Fs Y"}}


@recipe("membership.set")
def _(db: Database) -> dict[str, Any]:
    project(db)
    return {"name": "worker", "slug": "alpha", "member": True}


@recipe("features.set")
def _(db: Database) -> dict[str, Any]:
    project(db)
    return {"slug": "alpha", "key": "milestones", "value": True, "revision": 0}


def label(db: Database, **more: Any) -> dict[str, Any]:
    from crewhub_loops.domain import labels

    return dict(as_owner(db, labels.create_label_admin, name="cl643-a", color="coral", **more))


@recipe("labels.create")
def _(db: Database) -> dict[str, Any]:
    return {"name": "cl643-a", "color": "coral"}


@recipe("labels.patch")
def _(db: Database) -> dict[str, Any]:
    made = label(db)
    return {"label_id": made["id"], "revision": made["revision"], "name": "defect"}


@recipe("labels.delete")
def _(db: Database) -> dict[str, Any]:
    made = label(db)
    return {"label_id": made["id"], "revision": made["revision"]}


def with_milestones(db: Database) -> None:
    from crewhub_loops.domain import features

    project(db)
    as_owner(db, features.set_feature, slug="alpha", key="milestones", value=True, revision=0)


def milestone(db: Database) -> dict[str, Any]:
    from crewhub_loops.domain import milestones

    with_milestones(db)
    return dict(
        as_owner(
            db,
            milestones.create_milestone,
            slug="alpha",
            title="One",
            description=None,
            target_date=None,
            owner_id=OWNER,
        )
    )


@recipe("milestones.create")
def _(db: Database) -> dict[str, Any]:
    with_milestones(db)
    return {
        "slug": "alpha",
        "title": "One",
        "description": None,
        "target_date": None,
        "owner_id": OWNER,
    }


@recipe("milestones.patch")
def _(db: Database) -> dict[str, Any]:
    made = milestone(db)
    return {"ref": made["id"], "revision": made["revision"], "changes": {"title": "Two"}}


@recipe("milestones.move")
def _(db: Database) -> dict[str, Any]:
    made = milestone(db)
    return {"ref": made["id"], "revision": made["revision"], "after_id": None}


@recipe("milestones.archive")
def _(db: Database) -> dict[str, Any]:
    from crewhub_loops.domain import milestones

    made = milestone(db)
    done = as_owner(
        db,
        milestones.patch_milestone,
        ref=made["id"],
        revision=made["revision"],
        changes={"state": "done"},
    )
    return {"ref": made["id"], "revision": dict(done)["revision"]}


@recipe("milestones.restore")
def _(db: Database) -> dict[str, Any]:
    from crewhub_loops.domain import milestones

    made = milestone(db)
    done = dict(
        as_owner(
            db,
            milestones.patch_milestone,
            ref=made["id"],
            revision=made["revision"],
            changes={"state": "done"},
        )
    )
    archived = dict(
        as_owner(db, milestones.archive_milestone, ref=made["id"], revision=done["revision"])
    )
    return {"ref": made["id"], "revision": archived["revision"]}


@recipe("projects.create")
def _(db: Database) -> dict[str, Any]:
    return {"slug": "beta", "key": "BE", "name": "Beta", "lead_id": "worker", "herdr_session": "s"}


@recipe("projects.patch")
def _(db: Database) -> dict[str, Any]:
    made = project(db)
    return {"slug": "alpha", "revision": made["revision"], "name": "Alpha 2"}


@recipe("projects.archive")
def _(db: Database) -> dict[str, Any]:
    made = project(db)
    return {"slug": "alpha", "revision": made["revision"]}


@recipe("projects.restore")
def _(db: Database) -> dict[str, Any]:
    from crewhub_loops.domain import projects

    made = project(db)
    archived = dict(as_owner(db, projects.archive_project, slug="alpha", revision=made["revision"]))
    return {"slug": "alpha", "revision": archived["revision"]}


def repo(db: Database, **more: Any) -> Any:
    from crewhub_loops.domain import repo_admin

    project(db)
    return as_owner(db, repo_admin.create_repo, slug="alpha", owner="acme", name="app", **more)


@recipe("repos.create")
def _(db: Database) -> dict[str, Any]:
    project(db)
    return {"slug": "alpha", "owner": "acme", "name": "app"}


@recipe("repos.patch")
def _(db: Database) -> dict[str, Any]:
    made = repo(db)
    return {"slug": "alpha", "repo_id": made.id, "revision": made.revision, "default_branch": "dev"}


@recipe("repos.target")
def _(db: Database) -> dict[str, Any]:
    made = repo(db)
    revision = db.query_one("SELECT revision FROM projects WHERE slug = 'alpha'")["revision"]
    return {"slug": "alpha", "project_revision": revision, "repo_id": made.id}


@recipe("repos.retire")
def _(db: Database) -> dict[str, Any]:
    made = repo(db)
    return {"slug": "alpha", "repo_id": made.id, "revision": made.revision}


@recipe("repos.unretire")
def _(db: Database) -> dict[str, Any]:
    from crewhub_loops.domain import repo_admin

    made = repo(db)
    retired = as_owner(
        db, repo_admin.retire_repo, slug="alpha", repo_id=made.id, revision=made.revision
    )
    return {"slug": "alpha", "repo_id": made.id, "revision": retired.revision}


@recipe("rights.list")
def _(db: Database) -> dict[str, Any]:
    return {}


@recipe("rights.grant")
def _(db: Database) -> dict[str, Any]:
    made = project(db)
    return {"agent_id": "worker", "project_id": made["id"], "right": "project_admin"}


@recipe("rights.revoke")
def _(db: Database) -> dict[str, Any]:
    from crewhub_loops.domain import rights

    made = project(db)
    granted = as_owner(
        db, rights.grant_right, agent_id="worker", project_id=made["id"], right="project_admin"
    )
    return {"right_id": granted["id"]}


# -- the driver: one test per decorated function, read from the code ---------------------------------------------------------------------------------------------------------

LISTED = {w.action: w for w in delegations.DELEGATED_WRITES}


def test_the_list_is_the_code_and_every_decorated_function_has_a_recipe() -> None:
    assert len(delegations.DELEGATED_WRITES) == len(LISTED), "an action is decorated twice"
    missing = sorted(set(LISTED) - set(RECIPES))
    assert not missing, (
        f"decorated, with no recipe in RECIPES (add one: how to make a valid call of it): {missing}"
    )
    orphans = sorted(set(RECIPES) - set(LISTED))
    assert not orphans, f"a recipe for a function that is not decorated any more: {orphans}"


@pytest.mark.parametrize("action", sorted(LISTED))
def test_a_decorated_function_consumes_its_confirmed_request_so_a_second_call_is_refused(
    action: str,
) -> None:
    write = LISTED[action]
    function = delegations_wrapped(write)
    db = world()
    kwargs = RECIPES[action](db)

    def call() -> Any:
        return function(**standard(write.function, db, ASK, "ops-lead", **kwargs))

    with pytest.raises(ApiError) as waiting:  # bound, and waiting for the owner's click
        call()
    assert waiting.value.code == "confirmation_required", (
        action,
        waiting.value.code,
        waiting.value.message,
    )
    ident = waiting.value.detail["delegationId"]  # type: ignore[index]
    with write_tx(db, None) as tx:
        delegations.confirm(tx, ident, OWNER_P, OWNER)  # the owner's click
    call()  # the confirmed request: the write happens, once
    consumed = db.query_one("SELECT consumed_at FROM delegations WHERE id = ?", (ident,))
    assert consumed is not None and consumed["consumed_at"] is not None, (
        f"{action}: the request is not marked consumed"
    )
    with pytest.raises(ApiError) as again:  # the same request again
        call()
    assert again.value.code == "delegation_used", (action, again.value.code)


def delegations_wrapped(write: delegations.DelegatedWrite) -> Callable[..., Any]:
    """The decorated function as the module exposes it (the wrapper), found by its name: the registry holds the function as written."""
    module = importlib.import_module(write.function.__module__)
    return getattr(module, write.function.__name__)  # type: ignore[no-any-return]


def test_delegated_project_and_first_access_revision_share_one_confirmation() -> None:
    with closing(world()) as db:
        app = AppState(Settings.model_construct(owner_user_id=OWNER), db, Bus())
        page = preview_page(app, OWNER_P, PermissionPreviewRequest())
        project_access_seed.seed(app, OWNER_P, expected_version=page.version)
        kwargs = RECIPES["projects.create"](db)

        def create() -> sqlite3.Row:
            return projects.create_project(
                db,
                bus=app.bus,
                actor_id=ASK.id,
                owner_user_id=OWNER,
                authorization=ASK,
                strict_lead=True,
                **kwargs,
            )

        with pytest.raises(ApiError) as waiting:
            create()
        assert waiting.value.code == "confirmation_required"
        ident = waiting.value.detail["delegationId"]
        with write_tx(db) as tx:
            delegations.confirm(tx, ident, OWNER_P, OWNER)

        # A missing revision event must also undo the consumption and the first audit.
        with db.write() as conn:
            conn.execute(
                "CREATE TEMP TRIGGER skip_revision BEFORE INSERT ON events"
                " WHEN NEW.type='project-access.revised' BEGIN SELECT RAISE(IGNORE); END"
            )
        with pytest.raises(ApiError, match="Incomplete"):
            create()
        assert not db.query("SELECT 1 FROM projects")
        assert not db.query("SELECT 1 FROM audit_entries WHERE delegation_id=?", (ident,))
        assert db.query("SELECT 1 FROM delegations WHERE id=? AND consumed_at IS NULL", (ident,))
        with db.write() as conn:
            conn.execute("DROP TRIGGER skip_revision")

        pid = create()["id"]
        (revision,) = project_access.revisions(db, pid)
        assert revision.saved_by == ASK.id
        created, revised = db.query(
            "SELECT type, actor_id, payload FROM events WHERE project_id=? ORDER BY seq", (pid,)
        )
        assert (created["type"], revised["type"]) == ("project.created", "project-access.revised")
        assert created["actor_id"] == revised["actor_id"] == ASK.id
        attribution = {"onBehalfOf": OWNER, "delegationId": ident}
        assert attribution.items() <= json.loads(created["payload"]).items()
        payload = json.loads(revised["payload"])
        assert payload == {
            "projectId": pid,
            "revision": 1,
            "planKind": "new_project",
            "operationId": revision.operation_id,
            **attribution,
        }
        assert ProjectAccessRevisedPayload.model_validate(payload).dump() == payload
        audits = db.query(
            "SELECT action, actor_id, on_behalf_of FROM audit_entries"
            " WHERE delegation_id=? ORDER BY id",
            (ident,),
        )
        assert [tuple(row) for row in audits] == [
            ("delegation.consume", ASK.id, OWNER),
            ("projects.create", ASK.id, OWNER),
        ]
        with pytest.raises(ApiError) as replay:
            create()
        assert replay.value.code == "delegation_used"


# -- the enforcement (point 1) ---------------------------------------------------------------------------------------------------------------------------------------------


def throwaway(consume: bool, bare: bool = False) -> Callable[..., Any]:
    """A decorated function that changes a row; `consume` says whether it runs its guard; `bare` makes it write through a bare `db.write()` (no `Tx`, so no guard is possible). It is taken out of the list again, so the list stays the code's."""
    before = len(delegations.DELEGATED_WRITES)

    @delegations.delegated_write("test.throwaway", "name")
    def write(
        db: Database,
        bus: Any,
        *,
        actor_id: str,
        owner_user_id: str,
        name: str,
        authorization: Any = None,
    ) -> None:
        sql = "INSERT INTO meta (key, value, updated_at) VALUES (?, 'written', ?)"
        if bare:
            with db.write() as conn:
                conn.execute(sql, (f"cl643-{name}", now_iso()))
            return
        with write_tx(db, bus) as tx:
            if consume:
                delegations.authorize_mutation(tx, authorization, actor_id)
            tx.execute(sql, (f"cl643-{name}", now_iso()))

    del delegations.DELEGATED_WRITES[before:]
    return write  # type: ignore[no-any-return]


def attempt(function: Callable[..., Any], db: Database) -> None:
    call = standard(function, db, ASK, "ops-lead", name="x")
    with pytest.raises(ApiError) as waiting, pytest.MonkeyPatch.context() as words:
        words.setitem(WORDS, "test.throwaway", lambda *_: [("Change", "A test.")])
        words.setitem(FIELDS, "test.throwaway", ("name",))
        function(**call)
    with write_tx(db, None) as tx:
        delegations.confirm(tx, waiting.value.detail["delegationId"], OWNER_P, OWNER)  # type: ignore[index]
    function(**call)


def rows(db: Database) -> list[sqlite3.Row]:
    return db.query("SELECT key FROM meta WHERE key = 'cl643-x'")


def test_a_decorated_function_that_skips_its_guard_fails_closed_and_the_write_does_not_happen() -> (
    None
):
    db = world()
    with pytest.raises(ApiError) as refused:
        attempt(throwaway(consume=False), db)
    assert (refused.value.code, refused.value.status) == ("delegation_not_consumed", 500)
    assert rows(db) == []  # rolled back in its own transaction
    unused = db.query_one("SELECT consumed_at FROM delegations WHERE message_id = 'dm_1'")
    assert (
        unused is not None and unused["consumed_at"] is None
    )  # and the request is still there, unused


def test_a_decorated_function_that_writes_through_a_bare_db_write_without_a_guard_fails_closed() -> (
    None
):
    db = world()
    with pytest.raises(ApiError) as refused:
        attempt(throwaway(consume=False, bare=True), db)
    assert (refused.value.code, refused.value.status) == ("delegation_not_consumed", 500)
    assert (
        rows(db) == []
    )  # rolled back: the shared boundary (`Database.write`) refused to commit it
    unused = db.query_one("SELECT consumed_at FROM delegations WHERE message_id = 'dm_1'")
    assert unused is not None and unused["consumed_at"] is None


def test_the_same_function_with_its_guard_writes_and_consumes() -> None:
    db = world()
    attempt(throwaway(consume=True), db)
    assert len(rows(db)) == 1
    used = db.query_one("SELECT consumed_at FROM delegations WHERE message_id = 'dm_1'")
    assert used is not None and used["consumed_at"] is not None
    assert delegated_in_flight.get() is None  # nothing is left set after the call
