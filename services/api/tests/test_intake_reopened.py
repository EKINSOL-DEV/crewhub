"""CL-856: closed and open again, a requester sees the outcome only until somebody chooses. Numbers
decide, never a time, and what cannot be told is closed. The roads over HTTP: `test_real_door_intake.py`."""

import json
from typing import Any

import pytest

from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import audit, intake_reopened, plugin_receipts, project_access
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.plugin_permissions import AccessRequest
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins import intake_package
from starting_point import StartingPoint
from test_intake_service import ADMIN, PROJECT, REQUESTER, TRIAGER
from test_outside_text import comment
from test_plugin_intake_host import app as app
from test_plugin_intake_host import bind, mount, switch_on
from test_plugin_permissions import _switch

OURS = intake_package.MANIFEST


ON = StartingPoint[None]()


@pytest.fixture
def on(app: AppState) -> AppState:
    """Intake is on for the first time, and one request was accepted."""
    host, request = bind(app, intake_package.validate, ours=OURS)
    app.services["host"] = host
    ON.reach(app.db, lambda: _accepted(app, host, request))
    return app


def _accepted(app: AppState, host: IntakeHost, request: AccessRequest) -> None:
    switch_on(app, request)
    with write_tx(app.db, app.bus) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Title", "Text")
        jo = Intake(tx, TRIAGER, PROJECT, host)
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), "Small")
        jo.accept(jo.triage("r1").scope, "backlog")


def _shown(app: AppState) -> bool:
    with write_tx(app.db) as tx:
        service = Intake(tx, REQUESTER, PROJECT, app.services["host"])
        return service.requester("r1").ticket is not None


def _choose(app: AppState, value: Any = "ticket", opened: str | None = None) -> None:
    with write_tx(app.db, app.bus) as tx:
        service = Intake(tx, ADMIN, PROJECT, app.services["host"])
        now = service.visibility()
        service.set_visibility(value, now.revision, now.opened if opened is None else opened)


def _off_on(app: AppState, revision: int = 1) -> None:
    _switch(app, "plugins", False, revision, ADMIN, plugin="intake")
    _switch(app, "plugins", True, revision + 1, ADMIN, plugin="intake")


def test_a_choice_holds_until_the_next_time_it_is_closed(on: AppState) -> None:
    assert _shown(on)
    _choose(on, "outcome")
    assert not _shown(on)
    _choose(on)
    assert _shown(on)
    _off_on(on)
    assert not _shown(on)
    _choose(on)
    assert _shown(on)
    _off_on(on, 3)
    assert not _shown(on)


def test_removed_and_restored_as_a_plugin_would_count_too(on: AppState) -> None:
    """Not possible for Intake today (`bundled_removals` refuses it): the lines such a road writes."""
    _choose(on)
    for step, outcome in (("remove", "removed"), ("restore", "restored")):
        with write_tx(on.db) as tx:
            audit.record(
                tx,
                actor_id=ADMIN.id,
                action=f"plugins.builtin.{step}",
                target_id="intake",
                evidence={"plugin": "intake", "revision": 1},
                outcome=outcome,
            )
        assert not _shown(on)
        _choose(on)
        assert _shown(on)


@pytest.mark.parametrize("version", ["0.1.0", "0.2.0"])
@pytest.mark.parametrize("chosen", [True, False])
def test_a_new_version_keeps_what_was_chosen(on: AppState, version: str, chosen: bool) -> None:
    if chosen:
        _off_on(on)
        _choose(on)
    newer = OURS.model_dump(by_alias=True) | {"version": version}
    on.services["host"], _ = bind(
        on, intake_package.validate, ours=PluginManifest.model_validate(newer)
    )
    assert _shown(on)


def test_the_page_of_another_admin_opens_nothing(on: AppState) -> None:
    """It was read before Intake was closed, and the number of the setting did not move since."""
    with write_tx(on.db) as tx:
        old = Intake(tx, ADMIN, PROJECT, on.services["host"]).visibility().opened
    _off_on(on)
    for opened in (old, "", "0.0", "999.999"):
        with pytest.raises(store.ConflictError):
            _choose(on, "ticket", opened)
    assert not _shown(on)
    _choose(on, "outcome", old)  # showing less waits for nothing


def test_a_clock_that_goes_back_opens_nothing(
    on: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    _choose(on)
    for clock in ("1999-01-01T00:00:00Z", "2099-01-01T00:00:00Z"):
        for module in (audit, store):
            monkeypatch.setattr(module, "now_iso", lambda clock=clock: clock)
        with write_tx(on.db) as tx:
            row = tx.query_one("SELECT revision FROM project_plugins")
        assert row is not None
        _off_on(on, row["revision"])
        assert not _shown(on), clock
        _choose(on)
        assert _shown(on), clock


@pytest.mark.parametrize(
    "after", [None, {}, {"line": 0, "event": 0}, {"line": 10**9, "event": 0}, {"line": "1"}, 7]
)
def test_what_cannot_be_told_is_closed(on: AppState, after: object) -> None:
    """A choice of before, of another copy of the database, or damaged."""
    payload = {"visibility": "ticket"} | ({} if after is None else {"after": after})
    with write_tx(on.db) as tx:
        tx.execute(
            "INSERT INTO p_intake_history VALUES (?,'e','@visibility',1,'publish_policy','ada',?,'t')",
            (PROJECT, json.dumps(payload)),
        )
    assert not _shown(on)
    _choose(on)
    assert _shown(on)


def test_without_a_line_that_it_was_ever_switched_on_it_is_closed(app: AppState) -> None:
    with write_tx(app.db) as tx:
        assert not intake_reopened.shows_ticket(tx, PROJECT)


def test_the_numbers_count_what_a_requester_would_read(
    on: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    def write(*names: str) -> None:
        with write_tx(on.db) as tx:
            ticket = tx.query_one("SELECT * FROM tickets")
            for name in names:
                comment(tx, ticket, ADMIN.id, name)

    def told() -> tuple[int, int] | None:
        with write_tx(on.db) as tx:
            choose = Intake(tx, ADMIN, PROJECT, on.services["host"]).visibility().choose
        return choose and (choose.accepted, choose.comments)

    write("before")
    with write_tx(on.db) as tx:
        tx.execute("UPDATE comments SET created_at='2000-01-01T00:00:00Z'")
    assert told() is None
    _off_on(on)
    with write_tx(on.db) as tx:
        tx.execute("UPDATE comments SET created_at='2000-01-01T00:00:00Z'")
    assert told() == (1, 0)
    write("one", "two")
    with write_tx(on.db) as tx:
        tx.execute(
            "UPDATE comments SET created_at='2999-01-01T00:00:00Z' WHERE body_text IN ('one','two')"
        )
        tx.execute("UPDATE comments SET deleted_at='t' WHERE body_text='two'")
    monkeypatch.setattr(audit, "now_iso", lambda: "2999-06-01T00:00:00Z")
    _off_on(on, 3)  # closed twice without a choice: counted from the first time
    assert told() == (1, 1)
    _choose(on, "outcome")
    assert told() is None


def test_an_approval_given_twice_before_the_first_time_on_is_still_the_first_time(
    app: AppState,
) -> None:
    host, request = bind(app, intake_package.validate, ours=OURS)
    for n, decision in enumerate(("approve", "revoke", "approve", "opt_in")):
        plugin_receipts.record(app, ADMIN, request, decision=decision, expected_revision=n)  # type: ignore[arg-type]
    _switch(app, "plugins", True, 0, ADMIN, plugin="intake")
    with write_tx(app.db) as tx:
        assert Intake(tx, REQUESTER, PROJECT, host).shows_ticket()


def test_a_consent_given_again_counts_though_no_line_said_that_it_had_lapsed(on: AppState) -> None:
    """As after another owner: the old consent stops by itself, and Intake with it."""
    _choose(on)
    review = on.services["plugins"].get("intake").current_review()
    request = AccessRequest.declared(PROJECT, review)
    plugin_receipts.record(on, ADMIN, request, decision="opt_in", expected_revision=2)
    assert not _shown(on)


def test_a_project_archived_before_intake_was_ever_on_is_the_first_time_too(app: AppState) -> None:
    with write_tx(app.db) as tx:
        for step in ("archived", "restored"):
            tx.emit(f"project.{step}", actor_id="ada", project_id=PROJECT, payload={})
    host, _ = mount(app, intake_package.validate, ours=OURS)
    with write_tx(app.db, app.bus) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Title", "Text")
        jo = Intake(tx, TRIAGER, PROJECT, host)
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), "Small")
        jo.accept(jo.triage("r1").scope, "backlog")
        rina = Intake(tx, REQUESTER, PROJECT, host)
        assert rina.requester("r1").ticket is not None
        tx.emit("project.restored", actor_id="ada", project_id=PROJECT, payload={})
        assert rina.requester("r1").ticket is None


def test_the_look_at_the_archive_costs_the_same_with_more_accepted_requests(app: AppState) -> None:
    with write_tx(app.db) as tx:
        tx.emit("project.restored", actor_id="ada", project_id=PROJECT, payload={})
    host, _ = mount(app, intake_package.validate, ours=OURS)
    asked = []
    for name in ("r1", "r2", "r3"):
        with write_tx(app.db, app.bus) as tx:
            Intake(tx, REQUESTER, PROJECT, host).submit(name, "Title", "Text")
            jo = Intake(tx, TRIAGER, PROJECT, host)
            jo.clarify(jo.triage(name).scope, frozenset({"copy"}), "Small")
            jo.accept(jo.triage(name).scope, "backlog")
        lines: list[str] = []
        with write_tx(app.db) as tx:
            tx.conn.set_trace_callback(lines.append)
            assert intake_reopened.shows_ticket(tx, PROJECT)
            tx.conn.set_trace_callback(None)
        asked.append(len(lines))
    assert asked[0] == asked[1] == asked[2]


def test_the_switch_of_the_project_roles_counts(on: AppState) -> None:
    """Nothing switches it yet. Whoever builds that writes the line of `set_global_feature`."""
    _choose(on)
    for revision, value in enumerate((False, True), 2):
        with write_tx(on.db) as tx:
            tx.execute(
                "UPDATE global_features SET value=? WHERE key='roles_enforced'",
                (json.dumps(value),),
            )
            audit.record(
                tx,
                actor_id=ADMIN.id,
                action=audit.GLOBAL_FEATURE_SET,
                target_id=project_access.ENFORCED_KEY,
                evidence={"revision": revision, "value": value},
                outcome="set",
            )
    assert not _shown(on)
    _choose(on)
    assert _shown(on)
