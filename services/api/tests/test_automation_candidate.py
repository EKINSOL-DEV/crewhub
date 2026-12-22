"""Offline agreement of the real SDK 2 implementation with stored automation semantics."""

import ast
import importlib.util
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import automation_replay as replay
from crewhub_loops.domain import automations as rules
from crewhub_loops.domain.feature_catalogue import project_catalogue
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks import Dispatcher
from crewhub_loops.hooks.nudge_views import AutomationDecision, AutomationFacts
from crewhub_loops.plugins import bundled, hook_load, loader
from crewhub_loops.plugins.automation_compare import compare, compare_candidate
from crewhub_loops.plugins.errors import PluginError
from test_decision_owner import Unit
from test_hook_events import switch_automations
from test_hooks_loading import bare

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "plugins" / "automations"
HOOK = "plan_automations"
FEATURE = "automations"
TICKET = rules.TicketView(
    "DEMO-1",
    "Hidden subject",
    "review",
    "bug",
    "high",
    frozenset({"seen"}),
    "origin",
    "user",
    template="investigate",
)
EVENT = rules.EventView("created", 1, "")
PROJECT = rules.ProjectView(
    "guide",
    frozenset({"extra", "seen"}),
    {"guide": rules.AgentFacts(True, "lead", False, True)},
    frozenset({"debug"}),
    frozenset({"reader"}),
)
LABEL = {"type": "add_label", "label": "extra"}
ASK = {"type": "ask", "agent": "@lead", "instruction": "Hidden request", "skill": "debug"}
SEND = {"type": "send_to", "agent": "guide"}
PERSON = {"type": "ask_person", "person": "@creator", "question": "Hidden question"}
LIST = {"type": "add_checklist", "items": ["Hidden step"]}
REPORT = {"type": "write_report", "title": "Hidden report", "summary": "Hidden note"}
Ask = Callable[[AutomationFacts], object]


def rule(key: str = "r", *actions: dict[str, Any], **kwargs: Any) -> rules.RuleView:
    view = rules.RuleView(
        key, "Hidden name", 0, {"type": "created"}, {}, actions or (LABEL,), False
    )
    return replace(view, **kwargs)


@pytest.fixture(scope="module")
def dispatcher() -> Dispatcher:
    found = loader.discover_plugins(PACKAGE.parent)
    assert FEATURE in found.genuine
    manifest = loader.read_manifest(PACKAGE)
    name = "_checked_automation"
    source = loader._SourceOnly(name, str(PACKAGE / "plugin.py"))
    spec = importlib.util.spec_from_loader(name, source)
    assert spec
    entry = importlib.util.module_from_spec(spec)
    source.exec_module(entry)
    prepared = hook_load.prepare(
        manifests=[manifest],
        sdk1_contexts={},
        sdk2=[(PACKAGE, manifest)],
        make_context=bare,
        load_module=lambda *_: entry,
        isolated=found.genuine,
        decisions_open=True,
    )
    assert set(prepared.registry.table.impls) == {HOOK, "on_event"}
    return Dispatcher(prepared.registry)


@pytest.fixture
def ask(dispatcher: Dispatcher) -> Iterator[Ask]:
    with dispatcher.session(Unit({"p": {FEATURE}})) as session:

        def request(facts: AutomationFacts) -> object:
            answer = session.run_targeted(HOOK, FEATURE, project_id="p", facts=facts)
            assert answer.status == "ok"
            return answer.value

        yield request


def test_only_the_reviewed_builtin_receives_conditions_and_indices(monkeypatch, ask):
    manifest = loader.read_manifest(PACKAGE)
    assert manifest.requires.hooks == ">=2.6.0 <3.0.0" and not manifest.requires.features
    assert not (manifest.commands or manifest.host_tasks or manifest.hosts or manifest.secrets)
    assert not (manifest.contributes.project_tabs or manifest.contributes.ticket_cards)
    assert {p.name for p in PACKAGE.iterdir()} == {"plugin.json", "plugin.py"}
    imports = {
        ast.unparse(node)
        for node in ast.walk(ast.parse((PACKAGE / "plugin.py").read_bytes()))
        if isinstance(node, ast.Import | ast.ImportFrom)
    }
    assert imports == {
        "from typing import Any",
        "from crewhub_loops.hooks import hookimpl",
        "from crewhub_loops.hooks.nudge_views import AutomationAction, AutomationDecision, AutomationFacts, AutomationRule",
    }
    monkeypatch.setattr(bundled, "program_plugins_dir", lambda: PACKAGE.parent / "other")
    with pytest.raises(PluginError) as refused:
        loader.discover_plugins(PACKAGE.parent)
    assert (refused.value.reason, refused.value.plugin) == ("reserved_id", FEATURE)

    def verify(facts):
        assert not any(
            term in repr(facts)
            for term in ("Hidden", "guide", "origin", "extra", "debug", "DEMO-1")
        )
        return ask(facts)

    assert (
        compare(
            [rule("a", LABEL, PERSON, LIST, ASK), rule("b", SEND)], EVENT, TICKET, PROJECT, verify
        )
        == "match"
    )


@pytest.mark.parametrize("event", rules.WHEN_TYPES)
def test_all_event_sources_and_quiet_stretches_match_the_original_planner(event, ask):
    event_view = replace(
        EVENT,
        type=event,
        from_status="planned",
        to_status="review",
        quiet_in="review",
        quiet_minutes=90,
        assignee_id="guide",
        assignee_kind="agent",
        assignee_role="lead",
        actor_id="origin",
        actor_kind="user",
    )
    when: dict[str, Any] = {"type": event}
    filters: dict[str, Any] = {
        "kind": "bug",
        "priority": "high",
        "label": "seen",
        "madeBy": {"id": "origin"},
        "template": "investigate",
    }
    if event == "moved":
        when.update({"from": None, "to": "review"})
    elif event == "assigned":
        filters.update({"to": {"kind": "agent", "role": "lead"}, "by": {"kind": "user"}})
    elif event == "quiet":
        when.update({"in": "review", "minutes": 90})
    action = REPORT if event == "release_published" else LABEL
    planned = [
        rule("e", when=when, position=5),
        rule("c", action, when=when, filters=filters, stop_after=True, position=4),
        rule("b", when=when, filters={"priority": "urgent"}, stop_after=True, position=4),
        rule("a", when={"type": "archived" if event == "created" else "created"}),
    ]

    def verify(facts):
        reply = ask(facts)
        assert reply.rules == (
            (1, "not_touched", ()),
            (2, "would_act", (True,)),
            (3, "stopped", ()),
        )
        return reply

    assert compare(planned, event_view, TICKET, PROJECT, verify) == "match"
    if event == "quiet":
        for change in ({"quiet_in": "planned"}, {"quiet_minutes": 91}):
            assert compare(planned, replace(event_view, **change), TICKET, PROJECT, ask) == "match"
    if event == "moved":
        planned.append(rule("f", when={**when, "from": "backlog"}))
        assert compare(planned, event_view, TICKET, PROJECT, verify) == "match"
    if event == "assigned":
        for change in (
            {"assignee_kind": "user"},
            {"assignee_role": "router"},
            {"actor_kind": "agent"},
        ):
            assert compare(planned, replace(event_view, **change), TICKET, PROJECT, ask) == "match"


@pytest.mark.parametrize(
    "facts",
    [
        rules.AgentFacts(True, "lead", False, True),
        rules.AgentFacts(False, "lead", False, True),
        rules.AgentFacts(True, "lead", True, True),
        rules.AgentFacts(True, "router", False, True),
        rules.AgentFacts(True, "lead", False, False),
        None,
    ],
)
def test_eligibility_one_send_per_event_and_replanning_after_a_failed_rule(facts, ask):
    project = replace(PROJECT, agents={} if facts is None else {"guide": facts})
    first = rule("a", SEND, LABEL, ASK)
    later = rule("b", LABEL, SEND, LIST, PERSON)
    for remaining in ([later, first], [later]):
        assert compare(remaining, EVENT, TICKET, project, ask) == "match"
        assert (
            compare(
                remaining, EVENT, TICKET, replace(project, lead_id=None, skills=frozenset()), ask
            )
            == "match"
        )


@pytest.mark.parametrize(
    "ticket",
    [
        replace(TICKET, open=False),
        replace(TICKET, waiting_on="reader", waiting_on_person=True),
        replace(TICKET, waiting_on="origin"),
        replace(TICKET, checklists=frozenset({"a"}), made_by_kind="agent"),
    ],
)
def test_existing_wait_or_checklist_cannot_be_overwritten(ticket, ask):
    plans = [
        rule("a", PERSON, LIST, {"type": "add_label", "label": "seen"}),
        rule("b", {**PERSON, "person": "reader"}, {"type": "add_label", "label": "missing"}),
        rule("c", {**PERSON, "person": "unknown"}),
    ]
    assert compare(plans, EVENT, ticket, PROJECT, ask) == "match"


def test_invalid_or_incomplete_answers_are_never_agreement(ask, dispatcher):
    enabled = [rule("a"), rule("b")]

    def failing(facts):
        raise ValueError("private message")

    for bad in (
        (),
        ((0, "would_act", (True,)),),
        ((0, "would_act", (True,)), (1, "would_act", (True,))),
        ((1, "would_act", (False,)), (0, "would_act", (True,))),
    ):
        assert (
            compare(
                enabled, EVENT, TICKET, PROJECT, lambda _, plan=bad: AutomationDecision(rules=plan)
            )
            == "difference"
        )
    for bad in (
        (True, "would_act", (True,)),
        (0, "would_act", (1,)),
        (0, "stopped", (False,)),
        (1, "other", ()),
    ):
        with pytest.raises(ValueError):
            AutomationDecision(rules=(bad,))
    assert compare(enabled, EVENT, TICKET, PROJECT, failing) == "unavailable"
    assert compare(enabled, EVENT, TICKET, PROJECT, lambda _: []) == "malformed"
    assert compare([rule("a", {"type": "delete"})], EVENT, TICKET, PROJECT, ask) == "refused"
    with dispatcher.session(Unit({"p": set()})) as session:
        reasons = []

        def disabled(facts):
            reply = session.run_targeted(HOOK, FEATURE, project_id="p", facts=facts)
            reasons.append(reply.reason)
            return reply.value

        assert compare([], EVENT, TICKET, PROJECT, disabled) == "unavailable"
        assert reasons == ["not_enabled"]


def stored_event(db, *, quiet=False, active=True):
    """The host creates the candidate in memory. An unavailable caller kept it for inspection."""
    ticket = create_ticket(db, None, actor_id="ada", project="alpha", title="Triage")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO labels (id, project_id, name, color, created_at)"
            " VALUES ('triage', ?, 'triage', 'mist', ?)",
            (ticket["project_id"], ticket["created_at"]),
        )
        if quiet:
            conn.execute("UPDATE tickets SET status = 'review' WHERE id = ?", (ticket["id"],))
    values = {"in": "review", "minutes": 15} if quiet else {}
    admin = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
    raw = {
        "name": "Triage",
        "when": {"type": "quiet" if quiet else "created", **values},
        "actions": [{"type": "add_label", "label": "triage"}],
        "state": "on" if active else "off",
    }
    rules.create_automation(db, None, principal=admin, slug="alpha", raw=raw, skills_dir=Path())
    switch_automations(db, True, 0)
    with write_tx(db) as tx:
        tx.emit(
            "ticket.quiet" if quiet else "ticket.created",
            actor_id="ada",
            ticket_id=ticket["id"],
            payload={"status": "review", "minutes": 15} if quiet else {},
        )
        return tx.automation_candidates.pop()


def test_pause_compare_and_original_sequence_are_read_only_until_the_host_acts(project_db, ask):
    event = stored_event(project_db)
    with write_tx(project_db) as tx:
        before = tx.conn.total_changes
        assert compare_candidate(tx, event, Path(), None) == "paused"
        saved = replay.capture(tx, event)
        assert saved and replay.admission(tx, saved, available=False) == "paused"
        assert replay.admission(tx, saved, available=True) == "eligible"
        assert compare_candidate(tx, event, Path(), ask) == "match"
        assert tx.conn.total_changes == before
        # The old runner is still the only writer. A duplicate offer uses the same durable key.
        tx.automation_candidates.extend([event, event])
    with write_tx(project_db) as tx:
        assert replay.admission(tx, saved, available=True) == "already_run"
        (run,) = tx.query("SELECT event_seq, outcome FROM automation_runs")
        assert (run["event_seq"], run["outcome"]) == (saved.sequence, "ok")
        assert len(tx.query("SELECT 1 FROM ticket_labels")) == 1


@pytest.mark.parametrize("change", ["ticket", "labels", "assignee", "rule", "project"])
def test_a_missed_event_must_still_match_every_original_condition(project_db, change):
    event = stored_event(project_db)
    with write_tx(project_db) as tx:
        saved = replay.capture(tx, event)
        assert saved
    # Change exactly one field, including changes that did not bump the ticket version.
    with project_db.write() as conn:
        if change == "ticket":
            conn.execute("UPDATE tickets SET version = version + 1 WHERE id = ?", (saved.ticket,))
        elif change == "labels":
            conn.execute("INSERT INTO ticket_labels VALUES (?, 'triage')", (saved.ticket,))
        elif change == "assignee":
            conn.execute("UPDATE tickets SET assignee_id = 'leader' WHERE id = ?", (saved.ticket,))
        elif change == "rule":
            conn.execute("UPDATE automations SET version = version + 1")
    if change == "project":
        switch_automations(project_db, False, 1)
    with write_tx(project_db) as tx:
        assert replay.admission(tx, saved, available=True) == "missed"
        assert not tx.query("SELECT 1 FROM automation_runs")
        if change == "project":
            assert compare_candidate(tx, event, Path(), None) == "off"


def test_an_off_rule_is_not_queued(project_db, ask):
    event = stored_event(project_db, active=False)
    with write_tx(project_db) as tx:
        assert replay.capture(tx, event) is None
        assert compare_candidate(tx, event, Path(), ask) == "off"


def test_no_old_quiet_event_is_replayed(project_db, ask):
    event = stored_event(project_db, quiet=True)
    with write_tx(project_db) as tx:
        assert replay.capture(tx, event) is None
        assert compare_candidate(tx, event, Path(), ask) == "match"
        assert not tx.query("SELECT 1 FROM automation_runs")


def test_full_capacity_plan_still_includes_every_rule_and_action_before_host_limits(ask):
    enabled = [
        rule(f"rule{number:02}", SEND, PERSON, LABEL, ASK, LIST, position=number)
        for number in range(rules.PER_PROJECT)
    ]
    assert compare(enabled, EVENT, TICKET, PROJECT, ask) == "match"
    assert compare([*enabled, rule("overflow")], EVENT, TICKET, PROJECT, ask) == "refused"
    with pytest.raises(ValueError):
        AutomationDecision(rules=((0, "would_act", (True,) * (rules.ACTIONS_MAX + 1)),))
    with pytest.raises(ValueError):
        AutomationDecision(rules=((0, "stopped", ()), (0, "stopped", ())))


def test_changed_package_fails_before_decisions(monkeypatch):
    manifest = loader.read_manifest(PACKAGE)
    read = Path.read_bytes

    def changed(path):
        return read(path) + (b" " if path == PACKAGE / "plugin.py" else b"")

    monkeypatch.setattr(Path, "read_bytes", changed)
    with pytest.raises(PluginError) as first:
        loader.discover_plugins(PACKAGE.parent)
    assert (first.value.reason, first.value.plugin) == ("reserved_id", FEATURE)
    with pytest.raises(PluginError) as late:
        loader._load_module(manifest, PACKAGE)
    assert (late.value.reason, late.value.plugin) == ("bundled_changed", FEATURE)


def test_automation_sdk_appears_only_on_the_existing_switch_when_loaded(project_db):
    registry = loader.PluginRegistry()
    switch_automations(project_db, True, 0)
    before = project_catalogue(project_db, registry, "pr_1")
    registry.installed[FEATURE] = loader.Installed(loader.read_manifest(PACKAGE), PACKAGE)
    after = project_catalogue(project_db, registry, "pr_1")

    (absent,) = [row for row in before if row.id == FEATURE]
    (loaded,) = [row for row in after if row.id == FEATURE]
    assert absent.meta.compatibility.sdk is None
    assert loaded.meta.compatibility.sdk == 2
    assert loaded.value is True and loaded.revision == 1
    assert loaded.model_copy(update={"meta": absent.meta}) == absent
    (scheduled,) = [row for row in after if row.id == "scheduled-tasks"]
    assert scheduled.meta.compatibility.sdk is None
    assert [row for row in after if row.id != FEATURE] == [
        row for row in before if row.id != FEATURE
    ]
