"""CL-854: a check of a plugin can refuse a write, and can never stop the work. It is closed for
every plugin (`test_plugin_vetoes_closed.py`); here the made-up plugin stands on the list."""

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import ApiError, install_error_handlers
from crewhub_loops.api.routers import plugins, project_access, tickets
from crewhub_loops.api.routers.plugins import list_plugins
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import current_principal
from crewhub_loops.auth.service import SESSION_COOKIE, token_hash
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import (
    plugin_checks,
    plugin_receipts,
    plugin_vetoes,
    role_asks,
    status_rules,
)
from crewhub_loops.domain.feature_enablement import Graph
from crewhub_loops.domain.plugin_checks import Watch
from crewhub_loops.domain.plugin_permissions import AccessRequest, Change
from crewhub_loops.domain.plugins import state_of
from crewhub_loops.domain.tickets import _ask_update, update_ticket
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks.errors import Refusal
from crewhub_loops.plugins import hook_load, loader
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.plugins.hook_context import Sdk2Context
from crewhub_loops.plugins.loader import Installed, PluginRegistry
from test_plugin_permissions import ADMIN, MEMBER, OWNER, _install, _switch
from test_plugin_permissions import app as app

Check = Callable[[Change], Any]
RULES: tuple[tuple[str, str | None], ...] = (
    ("ticket.create", None),
    ("ticket.close", "done"),
    ("release.tag", None),
    ("ticket.milestone", None),
    ("ticket.assign", None),
    ("ticket.subtask", None),
    ("ticket.move_plan", "planned"),
    ("ticket.move_work", "in_progress"),
)
NO = 'The plugin "Demo" refused this change. Nothing was saved.'
FAULT = (
    'The plugin "Demo" has to check this change and gave no usable answer.'
    " Nothing was saved. Try again."
)


@pytest.fixture(autouse=True)
def opened(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin_vetoes, "OPEN_FOR", frozenset({"demo"}))


def manifest(
    rules: tuple[tuple[str, str | None], ...] = RULES,
    must: tuple[str, ...] = (),
    beside: bool = False,
    **more: Any,
) -> PluginManifest:
    """`must`: the actions for which its check is required. `beside`: a second one that never is."""
    guards = ["freeze", *["beside"] * beside]
    asks = [
        {"action": a, "status": s, "guards": guards, "required": ["freeze"] * (a in must)}
        for a, s in rules
    ]
    return PluginManifest.model_validate(
        {
            "id": "demo",
            "title": "Demo",
            "sdk": 2,
            "version": "1.0.0",
            "requires": {"hooks": ">=2.0.0 <3.0.0"},
            "access": {"permissions": asks, **more},
        }
    )


def put_in(
    app: AppState,
    check: Check,
    *,
    allowed: bool = True,
    must: tuple[str, ...] = (),
    beside: Check | None = None,
) -> Installed:
    """The loader's own registration and mount; then the two decisions of people."""
    _install(app)
    asks = manifest(must=must, beside=beside is not None)
    item = Installed(asks, Path())
    registry = PluginRegistry({"demo": item}, enablement_graph=Graph({"demo": asks}))
    ctx = Sdk2Context(asks, app.db, app.bus, APIRouter(), lambda _: None)
    module = ModuleType("demo")

    def register(c: Any) -> None:
        c.hooks.guard("freeze", check)
        if beside is not None:
            c.hooks.guard("beside", beside)

    module.__dict__["register"] = register
    hook_load.collect(asks, module, ctx, 0)
    loader._mount_sdk2(FastAPI(), registry, asks, ctx)
    app.services["plugins"] = registry
    plugin_vetoes.install(app, registry)
    reviewed = item.current_review()
    assert reviewed is not None
    asked = AccessRequest.declared("pr_1", reviewed)
    plugin_receipts.record(app, ADMIN, asked, decision="approve", expected_revision=0)
    if allowed:
        plugin_receipts.record(app, OWNER, asked, decision="opt_in", expected_revision=1)
    return item


def make(app: AppState, who: str = "sam", action: str = "ticket.create", **more: Any) -> None:
    with write_tx(app.db, app.bus) as tx:
        tx.execute("INSERT INTO p_demo_log VALUES (?)", (action,))
        role_asks.ask(tx, who, action, "pr_1", **more)


def saved(app: AppState) -> int:
    return len(app.db.query("SELECT 1 FROM p_demo_log"))


def refused(app: AppState, **more: Any) -> str:
    before = saved(app)
    with pytest.raises(ApiError) as stopped:
        make(app, **more)
    assert saved(app) == before
    assert stopped.value.code == "conflict"
    return stopped.value.message


def told(app: AppState, who: Any = ADMIN) -> list[tuple[str, str, int]]:
    app.services["plugin_secrets"].key_state.return_value = "missing"
    return [(s.title, s.state, s.times) for s in list_plugins(app, who).check_trouble or []]


class Ticks:
    """The clock of the checks. Only a test moves it, so a slow machine changes nothing."""

    def __init__(self) -> None:
        self.now = 0.0
        self.settled = threading.Event()

    def __call__(self) -> float:
        return self.now

    def spend(self, seconds: float) -> bool:
        """What a check that takes this long does."""
        self.now += seconds
        return True


class Answer(Future[bool]):
    """Waits until the check answered, or said that it hangs: then the whole wait goes by."""

    def __init__(self, ticks: Ticks) -> None:
        super().__init__()
        self.ticks, self.settled = ticks, threading.Event()
        ticks.settled = self.settled
        self.add_done_callback(lambda _: self.settled.set())

    def result(self, timeout: float | None = None) -> bool:
        assert timeout is not None
        self.settled.wait(10)  # real time, only for a check that is stuck and did not say so
        if self.done():
            return super().result(0)
        self.ticks.now += timeout
        raise TimeoutError


@pytest.fixture(autouse=True)
def ticks(monkeypatch: pytest.MonkeyPatch) -> Ticks:
    own = Ticks()
    monkeypatch.setattr(plugin_vetoes, "monotonic", own)
    monkeypatch.setattr(plugin_checks, "monotonic", own)
    monkeypatch.setattr(plugin_checks, "Future", lambda: Answer(own))
    return own


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    assert plugin_vetoes.LIMIT_S == 0.5  # what the guide says
    monkeypatch.setattr(plugin_vetoes, "LIMIT_S", 0.01)


@pytest.fixture
def hang(ticks: Ticks) -> Iterator[Check]:
    end = threading.Event()

    def check(_: Change) -> bool:
        ticks.settled.set()
        return end.wait()

    yield check
    end.set()


def test_a_no_refuses_that_write_for_everybody_and_nothing_else(app: AppState) -> None:
    seen: list[Change] = []

    def check(change: Change) -> bool:
        seen.append(change)
        if len(seen) == 1:
            raise Refusal("text of the plugin")
        return False

    item = put_in(app, check)
    assert [refused(app), refused(app), refused(app, who="ada")] == [NO] * 3
    assert seen == [Change("demo", "stable", "pr_1", "ticket.create", None)] * 3
    make(app, action="ticket.edit_text")
    assert len(seen) == 3 and saved(app) == 1  # it did not ask to check that
    assert item.watch is not None and not item.watch.still  # a no is no fault


def test_a_yes_is_asked_once_in_a_write_and_gives_no_right(app: AppState) -> None:
    seen: list[Change] = []
    put_in(app, lambda change: seen.append(change) is None)
    with write_tx(app.db, app.bus) as tx:
        for _ in range(3):
            role_asks.ask(tx, "sam", "ticket.create", "pr_1")
    assert len(seen) == 1
    with pytest.raises(ApiError) as stopped:
        make(app, action="release.tag")  # which the role of this person does not allow
    assert stopped.value.code == "forbidden" and len(seen) == 1  # the roles come first


def crash(_: Change) -> bool:
    raise ValueError("text of the plugin")


def write_inside(app: AppState) -> Check:
    def check(_: Change) -> str:
        try:
            with write_tx(app.db, app.bus):
                return "it could write"
        except RuntimeError as stopped:
            assert "may not write" in str(stopped)
            raise

    return check


@pytest.mark.parametrize("how", ["crash", "no yes or no", "writes"])
def test_after_three_faults_changes_go_through_and_an_admin_sees_it(
    app: AppState, ticks: Ticks, how: str
) -> None:
    check = {"crash": crash, "no yes or no": lambda _: "yes", "writes": write_inside(app)}[how]
    put_in(app, check)
    assert [refused(app) for _ in range(3)] == [FAULT] * 3
    assert ticks.now == 0  # none of them waited for the end of its time
    make(app)
    assert saved(app) == 1
    assert told(app) == [('"Demo"', "failed", 0)] and told(app, MEMBER) == []
    _switch(app, "plugins", False, 1)
    _switch(app, "plugins", True, 2)
    assert told(app) == []
    assert refused(app) == FAULT  # asked again, and the count began at zero


def test_faults_of_more_than_an_hour_ago_do_not_count(app: AppState) -> None:
    item, now = put_in(app, crash), [0.0]
    assert item.watch is not None
    item.watch._clock = lambda: now[0]
    for at in (0.0, 1800.0, 3601.0):
        now[0] = at
        assert refused(app) == FAULT
    assert not item.watch.still
    now[0] = 3700.0
    assert refused(app) == FAULT
    make(app)


@pytest.mark.parametrize("kept", [False, True])
def test_a_check_that_reads_is_told_so_at_once(app: AppState, ticks: Ticks, kept: bool) -> None:
    """The write that asks holds the one connection: a read here would wait for its own write."""
    said: list[str] = []
    ways: list[Any] = []

    def check(_: Change) -> bool:
        try:
            (ways[0] if kept else item.context.read).query("SELECT 1")
        except PluginError as stopped:
            said.append(str(stopped))
        return True

    item: Any = put_in(app, check)
    ways.append(item.context.read)  # taken before, used inside
    make(app)
    assert ticks.now == 0
    assert said == ["plugin demo: a check may not use the database: it decides on `change` alone"]
    assert ways[0].query("SELECT 1")  # outside a check it reads as before


def test_a_check_that_hangs_costs_one_write_the_limit_and_can_be_switched_off(
    app: AppState, quick: None, ticks: Ticks, hang: Check
) -> None:
    """The coordinator's demand: never more than the limit for another write, and off meanwhile."""
    put_in(app, hang)
    assert refused(app) == FAULT
    assert ticks.now == plugin_vetoes.LIMIT_S
    make(app, action="ticket.edit_text")
    _switch(app, "features", False, 1)  # while it still hangs
    assert state_of(app.db, "pr_1", "demo") == (False, 2)
    make(app)
    assert saved(app) == 2
    _switch(app, "plugins", True, 2)
    assert [refused(app) for _ in range(3)] == [FAULT] * 3  # nobody waits for the old question
    make(app)
    assert ticks.now == plugin_vetoes.LIMIT_S


def test_checks_together_get_one_limit_and_the_slowest_has_the_fault(
    app: AppState, quick: None, ticks: Ticks
) -> None:
    slow = put_in(app, lambda _: ticks.spend(0.008))
    other = Watch("other", "Other")
    with write_tx(app.db, app.bus) as tx:
        tx.checks_waited, tx.checks_ran[other] = 0.009, 0.009
        with pytest.raises(ApiError) as stopped:
            role_asks.ask(tx, "sam", "ticket.create", "pr_1")
    assert slow.watch is not None
    assert [len(w._faults) for w in (slow.watch, other)] == [0, 1]
    assert '"Other" has to check' in stopped.value.message  # the name of the one with the fault
    assert stopped.value.detail == {"reason": "plugin_no_answer", "plugin": "other"}


def test_a_slow_yes_is_no_fault_and_admins_get_the_number(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin_checks, "SLOW_S", 0.0)
    item, now = put_in(app, lambda _: True), [0.0]
    assert item.watch is not None
    item.watch._clock = lambda: now[0]
    for _ in range(9):
        make(app)
    assert told(app) == []
    now[0] = 60.0
    make(app)
    assert told(app) == [('"Demo"', "slow", 10)] and told(app, MEMBER) == []
    now[0] = 3601.0
    assert told(app) == [] and not item.watch.still


@pytest.mark.parametrize(
    ("title", "line"),
    [
        ("Demo", '"Demo"'),
        ("One\nTwo\u2028\u202eThree\x00", '"One Two Three"'),
        ('A" refused. "B', '"A refused. B"'),
        ("x" * 60, '"' + "x" * 39 + '…"'),
    ],
)
def test_the_title_of_a_plugin_is_one_short_line_between_quotes(title: str, line: str) -> None:
    assert plugin_vetoes.shown(title) == line


@pytest.mark.parametrize(
    "why", ["log", "off", "switched off", "withdrawn", "revoked", "no admin", "system", "back"]
)
def test_without_every_yes_it_is_not_asked(app: AppState, why: str) -> None:
    put_in(app, lambda _: False)
    assert refused(app) == NO
    more: dict[str, Any] = {}
    asked = AccessRequest.declared("pr_1", app.services["plugins"].get("demo").current_review())
    if why in ("log", "off"):
        value = {"log": '"log"', "off": "false"}[why]
        with app.db.write() as conn:
            conn.execute("UPDATE global_features SET value = ?", (value,))
    elif why == "switched off":
        _switch(app, "plugins", False, 1)
    elif why == "withdrawn":
        plugin_receipts.record(app, OWNER, asked, decision="withdraw", expected_revision=2)
    elif why == "revoked":
        plugin_receipts.record(app, ADMIN, asked, decision="revoke", expected_revision=2)
    elif why == "no admin":
        with app.db.write() as conn:
            conn.execute("UPDATE users SET role = 'member' WHERE principal_id = 'kim'")
    elif why == "system":
        more["who"] = "system"
    else:
        more["takes_back"] = True
    make(app, **more)
    assert saved(app) == 1


def test_an_admin_alone_cannot_let_a_plugin_refuse(app: AppState) -> None:
    put_in(app, lambda _: False, allowed=False)
    make(app)


def test_a_move_is_asked_by_what_it_does_and_an_answer_never(app: AppState) -> None:
    seen: list[tuple[str, str | None]] = []

    def check(change: Change) -> bool:
        seen.append((change.action, change.status))
        return False

    put_in(app, check)
    row = {"project_id": "pr_1", "resolution": None, "resolution_reason": None, "id": "t"}
    before, after = {**row, "status": "review"}, {**row, "status": "done"}
    with pytest.raises(ApiError, match='"Demo" refused'), write_tx(app.db, app.bus) as tx:
        status_rules.require_move(tx, "ada", before, after)  # type: ignore[arg-type]
    assert seen == [("ticket.close", "done")]
    with write_tx(app.db, app.bus) as tx:
        assert status_rules.answer_may_move(tx, "ada", "pr_1")
        status_rules.require_accept(tx, "ada", {**row, "status": "planned"})  # type: ignore[arg-type]
    assert len(seen) == 1


def test_a_ticket_can_always_leave_its_milestone(app: AppState) -> None:
    put_in(app, lambda _: False)
    row: Any = {"project_id": "pr_1", "id": "t"}
    for emptied in ({"milestone_id"}, set[str]()):
        with write_tx(app.db, app.bus) as tx:
            if emptied:
                _ask_update(tx, "ada", row, {"milestone_id"}, claimed=False, emptied=emptied)
                continue
            with pytest.raises(ApiError, match="refused this change"):
                _ask_update(tx, "ada", row, {"milestone_id"}, claimed=False, emptied=emptied)


def test_somebody_can_always_be_taken_off_a_ticket(app: AppState) -> None:
    put_in(app, lambda _: False)
    with app.db.write() as conn:
        for number, parent in ((1, None), (2, "tk_000000000001")):  # the second is a subtask
            conn.execute(
                "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by,"
                " created_at, updated_at, status_changed_at, assignee_id, parent_id,"
                " sub_number)"
                " VALUES (?, ?, 'pr_1', ?, 'T', 'task', 'planned', 'ada', 't', 't', 't', 'leader', ?, ?)",
                (f"tk_{number:012}", f"AL-{number}", number, parent, parent and 1),
            )
    for ref in ("AL-1", "AL-2"):
        edit = partial(update_ticket, app.db, app.bus, ref, actor_id="ada", version=1)
        with pytest.raises(ApiError, match="refused this change"):
            edit(changes={"assignee_id": "ada"})
        assert edit(changes={"assignee_id": None})["assignee_id"] is None


@pytest.mark.parametrize("act", ["off the ticket", "the plugin off", "a role away"])
def test_what_takes_away_always_works_while_a_check_says_no(app: AppState, act: str) -> None:
    """On the real routes. So a check may hold up closing a ticket: these three stay open."""
    put_in(app, lambda _: False)
    ticket = "tk_000000000001"
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by,"
            " created_at, updated_at, status_changed_at, assignee_id)"
            " VALUES (?, 'AL-1', 'pr_1', 1, 'T', 'task', 'planned', 'ada', 't', 't', 't', 'leader')",
            (ticket,),
        )
        conn.execute(
            "INSERT INTO project_roles (project_id, principal_id, role, source, from_rev)"
            " VALUES ('pr_1', 'sam', 'planner', 'admin', 1)"
        )
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at)"
            " VALUES (?, ?, 't', 't', '2999-01-01T00:00:00Z')",
            (token_hash("made up"), ADMIN.id),
        )
    web = FastAPI()
    web.state.chl = app
    install_error_handlers(web)
    for part in (tickets, plugins, project_access):
        web.include_router(part.router)
    web.dependency_overrides[current_principal] = lambda: ADMIN
    c = TestClient(web, base_url="http://localhost", cookies={SESSION_COOKIE: "made up"})
    closed = c.post(
        f"/api/tickets/{ticket}/move", json={"version": 1, "status": "done", "afterId": None}
    )
    assert (closed.status_code, closed.json()["error"]["message"]) == (409, NO)
    if act == "off the ticket":
        done = c.patch(f"/api/tickets/{ticket}", json={"version": 1, "assigneeId": None})
        left = "SELECT 1 FROM tickets WHERE assignee_id IS NOT NULL"
    elif act == "the plugin off":
        done = c.put("/api/projects/alpha/plugins/demo", json={"enabled": False, "revision": 1})
        left = "SELECT 1 FROM project_plugins WHERE project_id = 'pr_1' AND enabled = 1"
    else:
        wanted = {"change": "take", "role": "planner"}
        shown = c.post("/api/projects/alpha/access/sam/roles/preview", json=wanted).json()
        wanted["hash"] = shown["hash"]
        done = c.post("/api/projects/alpha/access/sam/roles", json=wanted)
        left = "SELECT 1 FROM project_roles WHERE role = 'planner' AND to_rev IS NULL"
    assert done.status_code == 200, done.text
    assert app.db.query(left) == []


def test_a_plugin_that_is_gone_is_told_and_stops_nothing(app: AppState) -> None:
    put_in(app, lambda _: False)
    app.services["plugins"] = PluginRegistry()
    plugin_vetoes.install(app, app.services["plugins"])
    make(app)
    assert told(app) == [('"demo"', "gone", 0)] and told(app, MEMBER) == []
    _switch(app, "plugins", False, 1)
    assert told(app) == []


@pytest.mark.parametrize(
    ("rules", "more", "wanted"),
    [
        ((("plugin.hello.say_hello", None),), {}, "plugin.hello.say_hello"),
        ((("comment.create", None),), {}, "comment.create"),
        ((("project.members_remove", None),), {}, "project.members_remove"),
        ((("ticket.archive", None),), {}, "ticket.archive"),
        ((("ticket.close", None),), {}, "ticket.close"),  # it would never be asked
        ((("ticket.close", "review"),), {}, "ticket.close with the status review"),
        (RULES, {"beforeDisable": "freeze"}, "switching the plugin off"),
    ],
)
def test_a_plugin_that_wants_another_check_does_not_run(
    tmp_path: Path, rules: Any, more: Any, wanted: str
) -> None:
    folder = tmp_path / "demo"
    folder.mkdir()
    (folder / "plugin.json").write_text(manifest(rules, **more).model_dump_json(by_alias=True))
    _, misfit = loader._read_checked(folder)
    assert misfit is not None and misfit.reason == "check_not_allowed"
    assert wanted in str(misfit.error)


def test_the_list_holds_nothing_that_takes_access_away() -> None:
    assert sorted(plugin_vetoes.GUARDABLE) == [
        "release.draft",
        "release.publish",
        "release.tag",
        "ticket.assign",
        "ticket.close",
        "ticket.create",
        "ticket.create_done",
        "ticket.mark_ready",
        "ticket.milestone",
        "ticket.move_plan",
        "ticket.move_work",
        "ticket.reject",
        "ticket.reopen",
        "ticket.subtask",
    ]
