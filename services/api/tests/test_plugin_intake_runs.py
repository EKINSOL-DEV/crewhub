"""One-use lead results, no real provider, remote call, waiting or credentials."""

from collections.abc import Callable
from dataclasses import replace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.domain import intake_advice as advice
from crewhub_loops.domain import intake_service, plugin_intake_runs, plugin_receipts
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.plugin_intake_host import IntakeHost
from crewhub_loops.domain.plugin_intake_runs import OfflineRuns
from crewhub_loops.domain.plugin_permissions import AccessRequest, Change
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import parse_iso
from test_intake_lead import COPY, LEAD
from test_intake_service import ADMIN, PROJECT, REQUESTER, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_intake_host import mount
from test_plugin_permissions import _switch


def setup(
    app: AppState, check: Callable[[Change], object] = lambda _: True
) -> tuple[IntakeHost, AccessRequest]:
    host, proposal = mount(app, check)
    with write_tx(app.db) as tx:
        tx.execute("INSERT INTO project_roles VALUES ('pr_1','leader','lead_triage','auto',1,NULL)")
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Spelling", "Fix a heading")
    return host, proposal


def test_a_current_invitation_is_unique_and_one_use(app: AppState) -> None:
    host, _ = setup(app)
    runs = OfflineRuns(host)
    with pytest.raises(store.ConflictError):
        OfflineRuns(host)
    for wrong in (ADMIN, replace(LEAD, id="another"), replace(LEAD, reader=True)):
        with pytest.raises(ApiError, match="forbidden"):
            runs.offer(wrong, PROJECT, "r1")
    ticket = runs.offer(LEAD, PROJECT, "r1")
    assert ticket.brief.data == advice.RequestText("Spelling", "Fix a heading")
    assert "heading" not in repr(ticket)
    with pytest.raises(store.ConflictError):
        runs.offer(LEAD, PROJECT, "r1")
    with pytest.raises(store.ConflictError):
        runs.record(LEAD, replace(ticket), COPY)
    with pytest.raises(ApiError, match="forbidden"):
        runs.record(replace(LEAD, id="another"), ticket, COPY)
    assert runs.record(LEAD, ticket, COPY) == 2
    with pytest.raises(store.ConflictError):
        runs.record(LEAD, ticket, COPY)
    with write_tx(app.db) as tx:
        item = Intake(tx, TRIAGER, PROJECT, host).triage("r1")
        assert item.lead_state == "review" and item.classes == {"copy"}
        assert not tx.query("SELECT 1 FROM tickets")


def test_a_failed_or_invalid_answer_needs_a_person(app: AppState) -> None:
    host, _ = setup(app)
    runs = OfflineRuns(host)
    with write_tx(app.db) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r2", "Second", "Other request")
    assert runs.failed(LEAD, runs.offer(LEAD, PROJECT, "r1")) == 2
    # The quote is literal for the first request only.
    assert runs.record(LEAD, runs.offer(LEAD, PROJECT, "r2"), COPY) == 2
    with write_tx(app.db) as tx:
        triage = Intake(tx, TRIAGER, PROJECT, host)
        assert triage.triage("r1").lead_state == "lead_failed"
        assert triage.triage("r2").lead_state == "clarify"
        assert not tx.query("SELECT 1 FROM tickets")


@pytest.mark.parametrize("restore", [False, True])
def test_withdrawal_invalidates_a_reply_even_after_new_consent(
    app: AppState, restore: bool
) -> None:
    host, proposal = setup(app)
    runs = OfflineRuns(host)
    ticket = runs.offer(LEAD, PROJECT, "r1")
    plugin_receipts.record(app, ADMIN, proposal, decision="withdraw", expected_revision=2)
    if restore:
        plugin_receipts.record(app, ADMIN, proposal, decision="opt_in", expected_revision=3)
        with pytest.raises(store.ConflictError, match="permissions changed"):
            runs.record(LEAD, ticket, COPY)
    else:
        with pytest.raises(ApiError, match="owner opt-in"):
            runs.record(LEAD, ticket, COPY)
    assert len(store.history(app.db, PROJECT, "r1")) == 1


def test_a_refused_result_is_consumed_without_publishing_a_decision(app: AppState) -> None:
    host, _ = setup(app, lambda change: change.action != "intake.classify")
    runs = OfflineRuns(host)
    ticket = runs.offer(LEAD, PROJECT, "r1")
    with pytest.raises(ApiError, match="Plugin intake refused"):
        runs.record(LEAD, ticket, COPY)
    with pytest.raises(store.ConflictError):
        runs.failed(LEAD, ticket)
    assert len(store.history(app.db, PROJECT, "r1")) == 1


def test_bounded_invitations_expire_at_the_request_deadline(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin_intake_runs, "_MAX_IN_FLIGHT", 1)
    host, _ = setup(app)
    runs = OfflineRuns(host)
    with write_tx(app.db) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r2", "Second", "Other request")
    ticket = runs.offer(LEAD, PROJECT, "r1")
    with pytest.raises(store.UnavailableError):
        runs.offer(LEAD, PROJECT, "r2")
    deadline = parse_iso(store.history(app.db, PROJECT, "r1")[0].created_at) + advice.TIMEOUT
    monkeypatch.setattr(plugin_intake_runs, "utcnow", lambda: deadline)
    monkeypatch.setattr(intake_service, "utcnow", lambda: deadline)
    with pytest.raises(store.ConflictError):
        runs.record(LEAD, ticket, COPY)
    with write_tx(app.db) as tx:
        assert Intake(tx, TRIAGER, PROJECT, host).triage("r1").lead_state == "lead_failed"


def test_replacement_and_close_discard_pending_work(app: AppState) -> None:
    host, _ = setup(app)
    runs = OfflineRuns(host)
    old = runs.offer(LEAD, PROJECT, "r1")
    with write_tx(app.db) as tx:
        Intake(tx, ADMIN, PROJECT, host).publish_policy({"copy": "allow"}, 0)
    current = runs.offer(LEAD, PROJECT, "r1")
    with pytest.raises(store.ConflictError):
        runs.record(LEAD, old, COPY)
    runs.close()
    with pytest.raises(store.UnavailableError):
        runs.record(LEAD, current, COPY)
    renewed = OfflineRuns(host)
    with pytest.raises(store.ConflictError):
        renewed.record(LEAD, current, COPY)
    assert len(store.history(app.db, PROJECT, "r1")) == 1


def test_existing_provider_or_non_memory_application_cannot_opt_in(
    app: AppState, monkeypatch: pytest.MonkeyPatch
) -> None:
    host, _ = setup(app)
    with pytest.raises(store.UnavailableError):
        OfflineRuns(replace(host, resolve_run=lambda *_: None))
    monkeypatch.setattr(app.db, "path", "persistent")
    with pytest.raises(store.UnavailableError):
        OfflineRuns(host)


@pytest.mark.parametrize("change", ["switch", "grant", "runner"])
def test_a_stale_approval_cannot_complete_even_if_the_switch_looks_on(
    app: AppState, change: str
) -> None:
    host, _ = setup(app)
    runs = OfflineRuns(host)
    ticket = runs.offer(LEAD, PROJECT, "r1")
    if change == "switch":
        # Restore the original state with a valid issuer and a newer revision.
        _switch(app, "plugins", False, 1, ADMIN, plugin="intake")
        _switch(app, "features", True, 2, ADMIN, plugin="intake")
    elif change == "grant":
        with app.db.write() as conn:
            conn.execute(
                "INSERT INTO project_access_revisions"
                " (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
                " VALUES ('pr_1',2,'role','save','ada','t')"
            )
            conn.execute(
                "UPDATE project_roles SET to_rev=2 WHERE principal_id='leader'"
                " AND role='lead_triage'"
            )
    else:
        app.services["plugins"].get("intake").guard_dispatch = None
    with pytest.raises((ApiError, store.ConflictError)):
        runs.record(LEAD, ticket, COPY)
    assert len(store.history(app.db, PROJECT, "r1")) == 1
