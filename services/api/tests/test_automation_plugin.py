"""CL-860: the bundled plugin decides the rules, core acts. With the setting off nothing changes."""

import json
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import automation_decider, automation_recovery, automations
from crewhub_loops.domain.feature_enablement import Graph
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks.nudge_views import AutomationDecision
from crewhub_loops.plugins import automation_host
from test_automation_candidate import ROOT, stored_event
from test_automation_candidate import dispatcher as dispatcher

ADMIN = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
MEMBER = Principal(id="ada", kind="user", display_name="Ada", via="session", role="member")


@pytest.fixture
def plugin(project_db, dispatcher, monkeypatch):
    """`mode(name)` starts the host with the real package; `gone()` takes the package away."""
    monkeypatch.setattr(dispatcher, "enablement_graph", Graph({}))
    real = dispatcher.registry
    empty = SimpleNamespace(table=SimpleNamespace(impls={}), spec=real.spec)

    def mode(name: str) -> None:
        automation_host.install(project_db, dispatcher, FeatureStateStore(), name)

    yield SimpleNamespace(
        mode=mode,
        gone=lambda: monkeypatch.setattr(dispatcher, "registry", empty),
        back=lambda: monkeypatch.setattr(dispatcher, "registry", real),
    )
    automation_decider.use(project_db, None)


def change(db):
    """A person changes the ticket, and the rule of `stored_event` should add a label."""
    with write_tx(db) as tx:
        ticket = tx.query_one("SELECT id FROM tickets")["id"]
        return tx.emit("ticket.created", actor_id="ada", ticket_id=ticket)


def effects(db):
    return (
        [
            (r["outcome"], json.loads(r["parts_json"]), r["needs_you"])
            for r in db.query("SELECT * FROM automation_runs ORDER BY event_seq")
        ],
        db.query_one("SELECT count(*) FROM ticket_labels")[0],
        [r["type"] for r in db.query("SELECT type FROM events ORDER BY seq")],
    )


def recovery(db):
    return automation_recovery.read(db, "alpha")


@pytest.mark.parametrize("mode", ["off", "compare", "on"])
def test_every_mode_gives_the_same_result(project_db, plugin, mode):
    stored_event(project_db)
    plugin.mode(mode)
    change(project_db)
    runs, labels, _ = effects(project_db)
    assert labels == 1 and [r[0] for r in runs] == ["ok"]
    assert runs[0][1][0]["action"] == "add_label"
    assert recovery(project_db)["waiting"] == 0


def test_an_event_waits_while_the_plugin_is_gone_and_runs_once_when_it_is_back(project_db, plugin):
    stored_event(project_db)
    plugin.mode("on")
    plugin.gone()
    seq = change(project_db)
    assert project_db.query_one("SELECT 1 FROM events WHERE seq = ?", (seq,))  # the change is kept
    assert effects(project_db)[:2] == ([], 0)
    automation_recovery.tick(project_db, None)
    found = recovery(project_db)
    assert found["paused"] and found["waiting"] == 1 and not found["missed"]
    plugin.back()
    automation_recovery.tick(project_db, None)
    automation_recovery.tick(project_db, None)
    assert effects(project_db)[1] == 1 and len(effects(project_db)[0]) == 1
    found = recovery(project_db)
    assert not found["paused"] and found["waiting"] == 0 and not found["missed"]


def test_an_event_of_a_changed_ticket_is_missed_and_only_an_admin_takes_it_off(project_db, plugin):
    stored_event(project_db)
    plugin.mode("on")
    plugin.gone()
    seq = change(project_db)
    with project_db.write() as conn:
        conn.execute("UPDATE tickets SET version = version + 1")
    plugin.back()
    automation_recovery.tick(project_db, None)
    found = recovery(project_db)
    assert found["missed"] == [
        {"sequence": seq, "ticket": "AL-1", "moment": "created", "reason": "changed"}
    ]
    assert effects(project_db)[:2] == ([], 0)

    def dismiss(who, revision):
        return automation_recovery.dismiss(
            project_db, None, principal=who, slug="alpha", sequence=seq, revision=revision
        )

    with pytest.raises(ApiError):
        dismiss(MEMBER, found["revision"])
    with pytest.raises(ApiError, match="changed"):
        dismiss(ADMIN, found["revision"] - 1)
    assert dismiss(ADMIN, found["revision"])["missed"] == []
    automation_recovery.tick(project_db, None)
    assert effects(project_db)[:2] == ([], 0)


def test_a_wrong_answer_applies_nothing_and_the_event_waits(project_db, plugin, monkeypatch):
    stored_event(project_db)
    plugin.mode("on")
    monkeypatch.setattr(
        automation_host.AutomationHost, "_answer", lambda self, reader, project, asked: "difference"
    )
    change(project_db)
    assert effects(project_db)[:2] == ([], 0) and recovery(project_db)["waiting"] == 1


def test_a_wrong_answer_changes_nothing_while_it_is_only_compared(
    project_db, plugin, monkeypatch, dispatcher
):
    stored_event(project_db)
    plugin.mode("compare")
    wrong = SimpleNamespace(status="ok", value=AutomationDecision(rules=()))
    session = type(dispatcher.session(SimpleNamespace()))
    monkeypatch.setattr(session, "run_targeted", lambda *args, **kwargs: wrong)
    change(project_db)
    assert effects(project_db)[1] == 1
    assert automation_decider.of(project_db)._counts == {"difference": 1}


def test_an_event_that_matches_no_filter_is_closed_without_a_run(project_db, plugin):
    stored_event(project_db)
    with project_db.write() as conn:
        conn.execute("""UPDATE automations SET filters_json = '{"kind":"bug"}'""")
        conn.execute("UPDATE tickets SET kind = 'task'")
    plugin.mode("on")
    plugin.gone()
    change(project_db)
    plugin.back()
    automation_recovery.tick(project_db, None)
    assert recovery(project_db)["waiting"] == 0 and not recovery(project_db)["missed"]
    assert effects(project_db)[0] == []


def test_every_draft_rule_of_the_program_can_be_asked(project_db, plugin):
    """A rule the plugin cannot read is refused when it runs, so none we ship may be one."""
    plugin.mode("on")
    host = automation_decider.of(project_db)
    drafts = json.loads((ROOT / "config" / "automation-drafts.json").read_text())
    bodies = [r for r in walk(drafts) if "when" in r and "actions" in r]
    assert bodies
    for body in bodies:
        rule = automations.RuleView(
            id="r",
            name="r",
            position=0,
            when=body["when"],
            filters=body.get("filters", {}),
            actions=tuple(body["actions"]),
            stop_after=bool(body.get("stopAfter")),
        )
        assert host.accepts(rule), body


def walk(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)
