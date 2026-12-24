"""Offline agreement of the real SDK 2 implementation with stored automation semantics."""

import ast
import importlib.util
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import automation_replay as replay
from crewhub_loops.domain import automations as rules
from crewhub_loops.domain.feature_catalogue import project_catalogue
from crewhub_loops.domain.feature_enablement import Graph, effective_ids
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks import Dispatcher
from crewhub_loops.hooks.nudge_views import AutomationDecision, AutomationFacts
from crewhub_loops.plugins import bundled, hook_load, loader
from crewhub_loops.plugins.automation_compare import compare, compare_candidate
from crewhub_loops.plugins.errors import PluginError
from test_decision_owner import Unit, manifest_of, marked, module_calling, prepare_with
from test_feature_enablement import switch_plugin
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
    names = {p.name for p in PACKAGE.iterdir()} - {bundled.FINDER_FILE}
    assert names == {"plugin.json", "plugin.py", "i18n", "web"}
    assert [p.name for p in PACKAGE.rglob("*.py")] == ["plugin.py"]  # the only server code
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
    found = loader.discover_plugins(PACKAGE.parent, {"release-report", "watchdog-nudge"})
    left = loader.leave_out(found, ())  # not our own folder, so not the genuine package
    assert (FEATURE, "reserved_id") in [(p.id, p.reason) for p in left]
    assert FEATURE not in {m.id for _, m in found}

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


def stored_event(db, *, moment="created", active=True):
    """The host creates the candidate in memory. An unavailable caller kept it for inspection."""
    ticket = create_ticket(db, None, actor_id="ada", project="alpha", title="Triage")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO labels (id, project_id, name, color, created_at)"
            " VALUES ('triage', ?, 'triage', 'mist', ?)",
            (ticket["project_id"], ticket["created_at"]),
        )
        if moment == "quiet":
            conn.execute("UPDATE tickets SET status = 'review' WHERE id = ?", (ticket["id"],))
        if moment == "assigned":
            conn.execute("UPDATE tickets SET assignee_id = 'leader' WHERE id = ?", (ticket["id"],))
        if moment == "moved":
            conn.execute("UPDATE tickets SET status = 'planned' WHERE id = ?", (ticket["id"],))
    values = {
        "quiet": {"in": "review", "minutes": 15},
        "moved": {"from": "backlog", "to": "planned"},
    }.get(moment, {})
    payload = {
        "quiet": {"status": "review", "minutes": 15},
        "moved": values,
        "assigned": {"changed": ["assignee"], "assignee": {"old": None, "new": "leader"}},
    }.get(moment, {})
    admin = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
    raw = {
        "name": "Triage",
        "when": {"type": moment, **values},
        "actions": [{"type": "add_label", "label": "triage"}],
        "state": "on" if active else "off",
    }
    rules.create_automation(db, None, principal=admin, slug="alpha", raw=raw, skills_dir=Path())
    switch_automations(db, True, 0)
    with write_tx(db) as tx:
        tx.emit(
            "ticket.updated" if moment == "assigned" else f"ticket.{moment}",
            actor_id="ada",
            ticket_id=ticket["id"],
            payload=payload,
        )
        return tx.automation_candidates.pop()


@pytest.mark.parametrize("moment", ["created", "moved", "assigned"])
def test_pause_compare_and_original_sequence_are_read_only_until_the_host_acts(
    project_db, ask, moment
):
    event = stored_event(project_db, moment=moment)
    assert event["type"] == f"ticket.{moment}"
    row = project_db.query_one("SELECT type FROM events WHERE seq = ?", (event["seq"],))
    assert row["type"] == ("ticket.updated" if moment == "assigned" else event["type"])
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
    event = stored_event(project_db, moment="quiet")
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
    found = loader.discover_plugins(PACKAGE.parent)
    assert [(p.id, p.reason) for p in loader.leave_out(found, ())] == [(FEATURE, "reserved_id")]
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


def without_automation_package(absent=()):
    return hook_load.prepare(
        manifests=[],
        sdk2=[],
        load_module=lambda *_: pytest.fail("Unexpected package import"),
        absent=absent,
        decisions_open=True,
    )


def test_deliberate_omission_is_distinct_from_a_missing_package():
    prepared = without_automation_package({FEATURE})
    assert FEATURE in prepared.graph.absent and FEATURE not in prepared.graph.ranks
    assert not prepared.registry.table.impls


@pytest.mark.parametrize("missing", [False, True])
def test_no_package_authority_keeps_the_legacy_observer_and_only_live_writer(project_db, missing):
    def fail(ctx):
        ctx.hooks.register(marked(HOOK))
        raise RuntimeError("unpublished")

    if missing:
        prepared = without_automation_package()
        assert not prepared.unavailable
    else:
        prepared = prepare_with(FEATURE, {FEATURE}, module=module_calling(fail))
        assert prepared.unavailable == {FEATURE: "register_failed"}
    assert FEATURE in prepared.graph.ranks
    assert FEATURE not in prepared.contexts and not prepared.ordered
    assert FEATURE not in prepared.graph.absent
    assert set(prepared.registry.table.impls) == {"on_event"}
    services = {}
    hook_load.activate(prepared, services=services, db=project_db, states=FeatureStateStore())
    dispatcher = services[hook_load.HOOKS_SERVICE_KEY]
    event = stored_event(project_db)
    project = event["project_id"]
    observed = dispatcher.observation.snapshot()
    assert observed["calls"][("on_event", FEATURE, project)] >= 1
    assert not observed["mismatches"]
    with dispatcher.session(Unit({project: {FEATURE}})) as session:
        answer = session.run_targeted(HOOK, FEATURE, project_id=project, facts=None)
        assert answer.status == "missing"
    with write_tx(project_db) as tx:
        tx.automation_candidates.append(event)
    assert [r["outcome"] for r in project_db.query("SELECT outcome FROM automation_runs")] == ["ok"]


@pytest.mark.parametrize(
    "filters",
    [
        {"to": {"id": "guide"}},
        {"to": {"role": None}},
        {"to": {"kind": "agent", "unknown": "lead"}},
        {"by": {"id": None}},
        {"by": {"kind": "user", "id": "origin"}},
        {"madeBy": {"role": "lead"}},
        {"madeBy": None},
        {"template": None},
        {"to.id": "guide"},
        {"agent": "guide"},
    ],
)
def test_unknown_or_malformed_filters_are_refused_before_comparison(filters):
    def unexpected(_):
        pytest.fail("malformed criteria reached the decision package")

    subject = rule(when={"type": "assigned"}, filters=filters)
    assert (
        compare([subject], replace(EVENT, type="assigned"), TICKET, PROJECT, unexpected)
        == "refused"
    )


def test_actor_ids_roles_and_absent_assignment_facts_match_the_runner(ask):
    roles = rule(
        when={"type": "assigned"},
        filters={"to": {"role": "lead"}, "by": {"id": "origin"}, "madeBy": {"kind": "user"}},
    )
    event = replace(EVENT, type="assigned", assignee_role="lead", actor_id="origin")
    for current in (event, replace(event, assignee_role=None), replace(event, actor_id=None)):
        assert compare([roles], current, TICKET, PROJECT, ask) == "match"
    assert (
        compare([rule(filters={"by": {"id": "origin"}})], EVENT, TICKET, PROJECT, ask) == "refused"
    )


@pytest.mark.parametrize("removed", [False, True])
def test_dependency_follows_host_availability_after_a_registration_failure(project_db, removed):
    plugin = manifest_of("consumer")
    plugin.requires.features[FEATURE] = ">=1.0.0 <2.0.0"
    switch_plugin(project_db, "pr_1", plugin.id, True)
    switch_automations(project_db, True, 0)
    state = "removed" if removed else "unavailable"
    registry = loader.PluginRegistry(builtins=[bundled.BuiltinState(FEATURE, state)])
    registry.installed[plugin.id] = loader.Installed(plugin, PACKAGE.parent / plugin.id)
    graph = Graph({plugin.id: plugin}, absent={FEATURE} if removed else set())
    enabled = effective_ids(project_db, FeatureStateStore(), "pr_1", graph)
    assert (plugin.id in enabled) == (FEATURE in enabled) == (not removed)
    rows = {r.id: r for r in project_catalogue(project_db, registry, "pr_1")}
    assert rows[FEATURE].value is True and rows[FEATURE].meta.compatibility.sdk is None
    assert rows[plugin.id].meta.dependencies[0].satisfied == (not removed)
    # The catalogue shows plugin dependencies in metadata only.
    assert rows[plugin.id].reason is None


@pytest.mark.parametrize("invalid", ["{", "[]", '{"unsupported":true}'])
def test_unreadable_rule_never_conceals_other_rules_or_counts_as_parity(project_db, ask, invalid):
    event = stored_event(project_db)
    admin = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
    raw = {
        "name": "Broken",
        "state": "on",
        "when": {"type": "created"},
        "actions": [{"type": "add_label", "label": "triage"}],
    }
    rules.create_automation(
        project_db, None, principal=admin, slug="alpha", raw=raw, skills_dir=Path()
    )
    with project_db.write() as conn:
        conn.execute("UPDATE automations SET filters_json = ? WHERE name = 'Broken'", (invalid,))
    seen = []

    def observe(facts):
        seen.append(len(facts.rules))
        return ask(facts)

    with write_tx(project_db) as tx:
        assert compare_candidate(tx, event, Path(), observe) == "partial"
        assert not tx.query("SELECT 1 FROM automation_runs")
    with project_db.write() as conn:
        conn.execute("UPDATE automations SET actions_json = ?", ('[{"type":"delete"}]',))
    with write_tx(project_db) as tx:
        assert compare_candidate(tx, event, Path(), observe) == "refused"
    assert seen == [1]


def test_comparison_read_failure_is_unavailable_without_aborting_host_work(project_db, monkeypatch):
    event = stored_event(project_db)

    def fail(*args):
        raise sqlite3.OperationalError("cannot read")

    monkeypatch.setattr(rules, "_project_view", fail)
    with write_tx(project_db) as tx:
        assert (
            compare_candidate(tx, event, Path(), lambda _: pytest.fail("unexpected call"))
            == "unavailable"
        )
        assert not tx.query("SELECT 1 FROM automation_runs")
