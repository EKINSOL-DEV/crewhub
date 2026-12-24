"""CL-860: the bundled plugin decides the rules, core acts. With the setting off nothing changes."""

import itertools
import json
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import (
    automation_decider,
    automation_quiet,
    automation_recovery,
    automation_run,
    automations,
)
from crewhub_loops.domain import automation_recovery_store as store
from crewhub_loops.domain.feature_enablement import Graph
from crewhub_loops.domain.feature_states import FeatureStateStore
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.hooks.nudge_views import AutomationDecision
from crewhub_loops.plugins import automation_host
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow
from test_automation_candidate import ROOT, stored_event, switch_automations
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


def change(db, ticket=None):
    """A person changes the ticket, and the rule of `stored_event` should add a label."""
    with write_tx(db) as tx:
        ticket = ticket or tx.query_one("SELECT id FROM tickets")["id"]
        return tx.emit("ticket.created", actor_id="ada", ticket_id=ticket)


def test_a_plugin_that_runs_along_is_asked_beside_the_write(project_db, plugin, monkeypatch):
    """It hangs: the change and its rule are saved, and answer. Switched off meanwhile: no false difference."""
    stored_event(project_db)
    plugin.mode("compare")
    host = automation_decider.of(project_db)
    put, go, threads = host._put, threading.Event(), []

    def hangs(*asked):
        threads.append(threading.get_ident())
        go.wait(5)
        return put(*asked)

    monkeypatch.setattr(host, "_put", hangs)
    change(project_db)
    assert effects(project_db)[1] == 1 and host.beside.asked == 0
    switch_automations(project_db, False, 1)
    go.set()
    assert host.beside.settle(5) and (host.beside.asked, host.beside.differed) == (1, 0)
    assert threads and threading.get_ident() not in threads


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


def test_a_damaged_rule_beside_it_never_costs_a_waiting_event_its_good_rule(project_db, plugin):
    """An event is one unit: the failed run of the damaged rule waits along with it. Kept alone, it
    would say that the event ran already."""
    stored_event(project_db)
    raw = {
        "name": "Damaged",
        "state": "on",
        "when": {"type": "created"},
        "actions": [{"type": "add_label", "label": "triage"}],
    }
    automations.create_automation(
        project_db, None, principal=ADMIN, slug="alpha", raw=raw, skills_dir=ROOT
    )
    with project_db.write() as conn:
        conn.execute("UPDATE automations SET filters_json = '{' WHERE name = 'Damaged'")
    plugin.mode("on")
    plugin.gone()
    change(project_db)
    assert effects(project_db)[:2] == ([], 0) and recovery(project_db)["waiting"] == 1
    plugin.back()
    automation_recovery.tick(project_db, None)
    runs, labels, _ = effects(project_db)
    assert labels == 1 and sorted(r[0] for r in runs) == ["failed", "ok"]


def test_an_event_of_an_archived_project_waits_until_the_project_is_back(project_db, plugin):
    stored_event(project_db)
    plugin.mode("on")
    plugin.gone()
    change(project_db)
    plugin.back()
    for archived_at, labels in (("2026-01-02T00:00:00.000Z", 0), (None, 1)):
        with project_db.write() as conn:
            conn.execute("UPDATE projects SET archived_at = ?", (archived_at,))
        automation_recovery.tick(project_db, None)
        assert effects(project_db)[1] == labels
        assert recovery(project_db)["waiting"] == 1 - labels and not recovery(project_db)["missed"]


@pytest.mark.parametrize("mode", ["off", "compare", "on"])
def test_every_mode_gives_the_same_result_for_a_quiet_ticket(project_db, plugin, mode):
    """Core notices it. Without an answer nothing is kept: the next check finds it again."""
    stored_event(project_db, moment="quiet")
    plugin.mode(mode)
    later = utcnow() + timedelta(hours=1)
    automation_quiet.reset()
    if mode == "on":
        plugin.gone()
        automation_quiet.tick(project_db, None, now=later)
        assert effects(project_db)[:2] == ([], 0) and recovery(project_db)["waiting"] == 0
        plugin.back()
    for _ in range(2):  # a stretch counts once
        automation_quiet.tick(project_db, None, now=later)
        assert effects(project_db)[1] == 1 and [r[0] for r in effects(project_db)[0]] == ["ok"]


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


@pytest.mark.parametrize(("days", "runs"), [(6, True), (8, False)])
def test_an_event_waits_a_week_and_is_then_listed_as_missed(
    project_db, plugin, monkeypatch, days, runs
):
    stored_event(project_db)
    plugin.mode("on")
    plugin.gone()
    seq = change(project_db)
    at = parse_iso(project_db.query_one("SELECT ts FROM events WHERE seq = ?", (seq,))["ts"])
    assert recovery(project_db)["first_expires"] == to_iso(at + timedelta(days=7))
    monkeypatch.setattr(store, "utcnow", lambda: at + timedelta(days=days))
    expired = [{"sequence": seq, "ticket": "AL-1", "moment": "created", "reason": "expired"}]
    away = recovery(project_db)  # also while the package is still gone
    assert (away["waiting"], away["missed"]) == ((1, []) if runs else (0, expired))
    plugin.back()
    automation_recovery.tick(project_db, None)
    automation_recovery.tick(project_db, None)
    assert len(effects(project_db)[0]) == (1 if runs else 0)
    found = recovery(project_db)
    assert (found["waiting"], found["first_expires"]) == (0, None)
    assert found["missed"] == ([] if runs else expired)


@pytest.mark.parametrize("state", ["proposed", "draft", "off", "on"])
def test_only_a_rule_that_is_on_makes_a_waiting_event_missed(project_db, plugin, state):
    stored_event(project_db)
    plugin.mode("on")
    plugin.gone()
    change(project_db)
    with write_tx(project_db) as tx:
        columns = [c["name"] for c in tx.query("PRAGMA table_info(automations)")]
        rule = dict(tx.query_one("SELECT * FROM automations"))
        rule |= {"id": "atm_later", "state": state, "position": 9, "name": "Later"}
        marks = ",".join("?" * len(columns))
        tx.execute(f"INSERT INTO automations VALUES ({marks})", [rule[c] for c in columns])
    plugin.back()
    automation_recovery.tick(project_db, None)
    found = recovery(project_db)
    assert found["waiting"] == 0
    assert [m["reason"] for m in found["missed"]] == (["changed"] if state == "on" else [])
    assert len(effects(project_db)[0]) == (0 if state == "on" else 1)


@pytest.mark.parametrize("refs", ["{}", '["later"]', '{"rules": ["later"], "sequence": 1}'])
def test_an_event_that_cannot_be_read_holds_up_no_other(project_db, plugin, refs):
    stored_event(project_db)
    plugin.mode("on")
    plugin.gone()
    first = change(project_db)
    raw = project_db.query_one("SELECT * FROM automation_recovery")
    with write_tx(project_db) as tx:  # as a later version may have written it
        guard = tx.query_one(
            "SELECT sql FROM sqlite_master WHERE name = 'automation_recovery_fixed_update'"
        )
        tx.execute("DROP TRIGGER automation_recovery_fixed_update")
        tx.execute("UPDATE automation_recovery SET event_refs = ?", (refs,))
        tx.execute(guard["sql"])
    assert raw["event_seq"] == first
    with write_tx(project_db) as tx:
        ticket = tx.query_one("SELECT id FROM tickets")["id"]
        second = tx.emit("ticket.created", actor_id="ada", ticket_id=ticket)
    assert recovery(project_db)["waiting"] == 2  # the page still opens
    plugin.back()
    automation_recovery.tick(project_db, None)
    found = recovery(project_db)
    assert found["waiting"] == 0
    assert [(m["sequence"], m["reason"]) for m in found["missed"]] == [(first, "unreadable")]
    assert found["missed"][0]["ticket"] is not None and found["missed"][0]["moment"] == "created"
    assert [r["event_seq"] for r in project_db.query("SELECT event_seq FROM automation_runs")] == [
        second
    ]
    done = automation_recovery.dismiss(
        project_db, None, principal=ADMIN, slug="alpha", sequence=first, revision=found["revision"]
    )
    assert done["missed"] == []


def test_a_wrong_answer_applies_nothing_and_the_event_waits(project_db, plugin, monkeypatch):
    stored_event(project_db)
    plugin.mode("on")
    monkeypatch.setattr(
        automation_host.AutomationHost,
        "_put",
        lambda self, unit, project, asked: ("difference", ""),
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
    assert automation_decider.of(project_db).beside.settle(5)
    assert automation_decider.of(project_db)._counts == {"difference": 1}


def test_an_event_that_keeps_waiting_never_keeps_the_turn_of_another(
    project_db, plugin, monkeypatch
):
    monkeypatch.setattr(automation_run, "MAX_EVENTS", 8)
    stored_event(project_db)
    with project_db.write() as conn:  # project 2, with a ticket and a rule of its own
        for table, key, new in (
            ("projects", "id", {"id": "pr_2", "slug": "beta", "key": "BE"}),
            ("tickets", "project_id", {"id": "tk_2", "key": "BE-1", "project_id": "pr_2"}),
            ("automations", "project_id", {"id": "au_2", "project_id": "pr_2"}),
            ("automation_settings", "project_id", {"project_id": "pr_2"}),
        ):
            row = dict(conn.execute(f"SELECT * FROM {table} WHERE {key} = 'pr_1'").fetchone())
            row |= new
            marks = ",".join("?" * len(row))
            conn.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({marks})", [*row.values()])
    plugin.mode("on")
    plugin.gone()
    first = project_db.query_one("SELECT id FROM tickets WHERE project_id = 'pr_1'")["id"]
    with write_tx(project_db) as tx:
        held = [tx.emit("ticket.created", actor_id="ada", ticket_id=first) for _ in range(8)]
    good = [change(project_db, first), change(project_db, "tk_2")]
    plugin.back()
    check = automation_host.AutomationHost.check

    def sometimes(self, reader, project, enabled, event, *rest):
        if event.seq in held:
            raise automation_decider.UndecidedError("difference")
        check(self, reader, project, enabled, event, *rest)

    monkeypatch.setattr(automation_host.AutomationHost, "check", sometimes)
    clock = itertools.count(0, 0.6)  # every look at the clock is later: one event in a round
    monkeypatch.setattr(automation_recovery, "time", SimpleNamespace(monotonic=clock.__next__))

    def ran():
        return {r[0] for r in project_db.query("SELECT event_seq FROM automation_runs")}

    for _ in range(2):
        automation_recovery.tick(project_db, None)
    assert ran() == {good[1]}  # project 2 is next, however many wait in project 1
    for _ in range(8):
        automation_recovery.tick(project_db, None)
    assert ran() == set(good)
    assert recovery(project_db)["waiting"] == len(held)


DAMAGED = (
    "no text of ours",
    "null",
    "[]",
    '{"to":5}',
    '{"to":{"role":[]}}',
    '{"by":{}}',
    '{"madeBy":[]}',
    '{"madeBy":{"id":null}}',
    '{"kind":[]}',
    '{"label":5}',
    '{"unknown":true}',
)


@pytest.mark.parametrize("mode", ["off", "compare", "on"])
@pytest.mark.parametrize("place", [0, 9])
def test_a_damaged_filter_stops_only_its_own_rule(project_db, plugin, mode, place):
    stored_event(project_db)
    raw = {
        "name": "Damaged",
        "state": "on",
        "when": {"type": "created"},
        "actions": [{"type": "add_label", "label": "triage"}],
    }
    automations.create_automation(
        project_db, None, principal=ADMIN, slug="alpha", raw=raw, skills_dir=ROOT
    )
    plugin.mode(mode)
    ran = (
        "SELECT a.name, r.outcome FROM automation_runs r JOIN automations a"
        " ON a.id = r.automation_id WHERE r.event_seq = ?"
    )
    for filters in DAMAGED:
        with project_db.write() as conn:
            conn.execute("UPDATE automations SET position = 5")
            conn.execute(
                "UPDATE automations SET position = ?, filters_json = ? WHERE name = 'Damaged'",
                (place, filters),
            )
        seq = change(project_db)
        assert dict(tuple(r) for r in project_db.query(ran, (seq,))) == {
            "Triage": "ok",
            "Damaged": "failed",
        }, filters
        assert unreadable(project_db) == {"Triage": False, "Damaged": True}, filters


def unreadable(db):
    """What the page says of each automation."""
    project = automations.get_project(db, "alpha")
    return {
        a["name"]: bool(a["unreadableFilters"]) for a in automations.list_automations(db, project)
    }


@pytest.mark.parametrize(
    ("stored", "chosen"),
    [
        ('{"priority":"high","label":7}', {"priority": "high", "label": "triage"}),
        ('{"priority":"high","later":true}', {"priority": "low"}),
        ("no text of ours", {"kind": "bug"}),
    ],
)
def test_nothing_is_saved_until_a_damaged_filter_is_chosen_again(project_db, stored, chosen):
    """Otherwise the rule would run for every ticket from then on, because of another name."""
    stored_event(project_db)
    with project_db.write() as conn:
        conn.execute("UPDATE automations SET filters_json = ?", (stored,))
    project = automations.get_project(project_db, "alpha")
    [shown] = automations.list_automations(project_db, project)
    damaged = shown["unreadableFilters"]
    readable = {k: v for k, v in shown["filters"].items() if k not in damaged}
    before = tuple(project_db.query_one("SELECT * FROM automations"))
    body = {k: shown[k] for k in ("when", "actions", "stopAfter", "state")} | {"name": "Another"}

    def save(filters):
        return automations.update_automation(
            project_db,
            None,
            principal=ADMIN,
            slug="alpha",
            automation_id=shown["id"],
            version=shown["version"],
            raw=body | {"filters": filters},
            skills_dir=ROOT,
        )

    for not_chosen in (shown["filters"], readable, {}):
        with pytest.raises(ApiError) as refused:
            save(not_chosen)
        [why] = refused.value.detail["errors"]
        assert (why["path"], why["message"]) == ("filters", automations.CHOOSE_FILTERS_AGAIN)
        assert tuple(project_db.query_one("SELECT * FROM automations")) == before
    assert save(chosen)["filters"] == chosen


def test_damaged_actions_are_said_and_chosen_again_before_a_save(project_db):
    stored_event(project_db)
    good = {"type": "add_label", "label": "triage"}
    other = {"type": "ask", "agent": "@lead", "instruction": "Look at it"}
    with project_db.write() as conn:
        conn.execute(
            """UPDATE automations SET filters_json = '{"label":7}', actions_json = ?""",
            (json.dumps([good, {"type": "of a later version"}]),),
        )
    project = automations.get_project(project_db, "alpha")
    [shown] = automations.list_automations(project_db, project)
    assert (shown["unreadableFilters"], shown["unreadableActions"]) == (["label"], [1])
    body = {k: shown[k] for k in ("name", "when", "stopAfter", "state")}

    def problems(filters, actions):
        raw = body | {"filters": filters, "actions": actions}
        found = automations.validate(project_db, project, raw, ROOT, editing=shown["id"])
        return [p.message for p in found.problems]

    both = [automations.CHOOSE_FILTERS_AGAIN, automations.CHOOSE_ACTIONS_AGAIN]
    for actions in (shown["actions"], [good], [], "no list", ["no action"]):
        assert problems({}, actions) == both, actions
    assert problems({"kind": "bug", "label": "triage"}, [other]) == []


def test_a_damaged_filter_never_stops_the_removal_of_an_agent(project_db):
    stored_event(project_db)
    for filters in DAMAGED:
        with project_db.write() as conn:
            conn.execute("UPDATE automations SET filters_json = ?", (filters,))
        with write_tx(project_db) as tx:
            gone = automations.pause_for_removed_agent(tx, "leader", actor_id="ada")
        assert gone == ([], []), filters


DAMAGED_ACTIONS = ("no text of ours", "null", "5", '{"agent":[]}', '["leader"]', "[5, null]")


@pytest.mark.parametrize("filters", ["{}", '{"madeBy":{"id":"leader"}}', "no text of ours"])
def test_damaged_actions_never_stop_the_removal_of_an_agent(project_db, filters):
    stored_event(project_db)
    names = json.loads(filters).get("madeBy") if filters.startswith("{") else None
    for actions in DAMAGED_ACTIONS:
        with project_db.write() as conn:
            conn.execute(
                "UPDATE automations SET state = 'on', filters_json = ?, actions_json = ?",
                (filters, actions),
            )
        with write_tx(project_db) as tx:
            gone = automations.pause_for_removed_agent(tx, "leader", actor_id="ada")
        assert bool(gone[0]) == bool(names), actions
        [row] = project_db.query("SELECT state, actions_json FROM automations")
        assert tuple(row) == ("off" if names else "on", actions)
        why = {automation_run._refused(a) for a in automations._stored_actions(actions)}
        assert why == {"refused: the actions of this automation cannot be read"}, actions


@pytest.mark.parametrize(
    ("part", "damage"),
    [("filters_json", d) for d in DAMAGED] + [("actions_json", d) for d in DAMAGED_ACTIONS],
)
def test_a_damaged_automation_goes_off_and_away_but_never_on(project_db, part, damage):
    stored_event(project_db)
    with project_db.write() as conn:
        conn.execute(f"UPDATE automations SET {part} = ?", (damage,))
    project = automations.get_project(project_db, "alpha")

    def switch(state):  # what the list sends: all of it, with another state
        [shown] = automations.list_automations(project_db, project)
        body = {k: shown[k] for k in ("name", "when", "filters", "actions", "stopAfter")}
        return automations.update_automation(
            project_db,
            None,
            principal=ADMIN,
            slug="alpha",
            automation_id=shown["id"],
            version=shown["version"],
            raw=body | {"state": state, "position": shown["position"]},
            skills_dir=ROOT,
        )

    assert switch("off")["state"] == "off"
    with pytest.raises(ApiError, match="cannot be read, so it does not run"):
        switch("on")
    [row] = project_db.query(f"SELECT state, {part}, id, version FROM automations")
    assert tuple(row)[:2] == ("off", damage)
    for enabled in (False, True):
        now = automations.settings(project_db, "pr_1")["version"]
        done = automations.put_settings(
            project_db, None, principal=ADMIN, slug="alpha", enabled=enabled, version=now
        )
        assert done["enabled"] is enabled
    automations.delete_automation(
        project_db,
        None,
        principal=ADMIN,
        slug="alpha",
        automation_id=row["id"],
        version=row["version"],
    )
    assert automations.list_automations(project_db, project) == []


@pytest.mark.parametrize("mode", ["off", "on"])
def test_after_an_older_version_an_automation_runs_again_by_itself(
    project_db, plugin, monkeypatch, mode
):
    stored_event(project_db)
    with project_db.write() as conn:
        conn.execute("""UPDATE automations SET filters_json = '{"kind":"task"}'""")
        conn.execute("UPDATE tickets SET kind = 'task'")
    plugin.mode(mode)
    before = tuple(project_db.query_one("SELECT * FROM automations"))
    with monkeypatch.context() as older:  # it does not know this filter yet
        older.setattr(automations, "_WORD_FILTERS", ("priority", "label", "template"))
        change(project_db)
        assert unreadable(project_db) == {"Triage": True}
    assert tuple(project_db.query_one("SELECT * FROM automations")) == before
    change(project_db)
    assert [run[0] for run in effects(project_db)[0]] == ["failed", "ok"]
    assert unreadable(project_db) == {"Triage": False}


def test_no_filter_that_any_version_could_write_is_called_unreadable(project_db):
    """Every version since the first one, 14/10: the names and the words only ever grew."""
    stored_event(project_db)
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO ticket_templates (name, label, body_json, created_by, created_at,"
            " updated_by, updated_at) VALUES ('Bug report', 'Bug', '{}', 'ada', 't', 'ada', 't')"
        )
    kinds = [{"kind": kind} for kind in ("user", "agent")]
    who = [*kinds, {"id": "ada"}, {"id": "leader"}]
    roles = [{"role": role} for role in ("lead", "router", "probe")]
    words = {
        "kind": ["task", "feature", "bug", "question", "grill"],
        "priority": ["urgent", "high", "normal", "low"],
        "label": ["triage"],
        "template": ["Bug report"],
        "madeBy": who,
        "by": who,
        "to": [*kinds, *roles, *(kind | role for kind in kinds for role in roles)],
    }
    alone = [{name: value} for name, values in words.items() for value in values]
    together = [
        dict(zip(words, values, strict=True)) for values in itertools.product(*words.values())
    ]
    for filters in [{}, *alone, *together[:: len(together) // 200]]:
        problems = []
        kept = automations._check_filters(project_db, "pr_1", filters, problems, "assigned")
        assert (kept, problems) == (filters, [])  # this version still accepts it, as it was
        assert not automations.unreadable_filters(kept), filters
    assert set(words) == set(automations.schema()["filters"]), "a new filter: add its words here"


def test_the_faster_reading_of_the_events_gives_the_same_events(project_db):
    """Beside the query it replaced, which looked for the runs of every event for each event."""
    stored_event(project_db)
    rule = project_db.query_one("SELECT id FROM automations")["id"]
    ticket = project_db.query_one("SELECT id FROM tickets")["id"]
    now, long_ago = to_iso(utcnow()), "2020-01-01T00:00:00.000Z"
    refs = {
        "its rule ran": {"ticket": ticket, "rules": [[rule, 1, "t", "on"]]},
        "the rule was off": {"ticket": ticket, "rules": [[rule, 1, "t", "off"]]},
        "of another ticket": {"ticket": "other", "rules": [[rule, 1, "t", "on"]]},
        "without a rule": {"ticket": ticket, "rules": []},
        "of a later version": {"ticket": ticket, "rules": ["later", {"id": rule}, None]},
        "one of the two": {"ticket": ticket, "rules": ["later", [rule, 1, "t", "on"]]},
        "nothing": {},
    }
    cases = itertools.product(refs.values(), (now, long_ago), (True, False))
    ends = (None, "missed", "expired", "ran", "no_action", "dismissed")
    with write_tx(project_db) as tx:
        for (kept, at, ran), end in itertools.product(cases, ends):
            seq = tx.emit("ticket.updated", actor_id="ada", ticket_id=ticket)
            tx.execute("UPDATE events SET ts = ? WHERE seq = ?", (at, seq))
            store._append(tx, "pr_1", seq, "waiting", event_at=at, refs=json.dumps(kept))
            if end == "dismissed":
                store._append(tx, "pr_1", seq, "missed")
            if end:
                actor = "ada" if end == "dismissed" else "system"
                store._append(tx, "pr_1", seq, end, actor=actor)
            if ran:
                tx.execute(
                    "INSERT INTO automation_runs (id, automation_id, project_id, ticket_id,"
                    " event_seq, ts, outcome, parts_json) VALUES (?, ?, 'pr_1', ?, ?, 't', 'ok', '[]')",
                    (f"run_{seq}", rule, ticket, seq),
                )
    before = store._RESERVED.replace("a.project_id = ?", "a.project_id = first.project_id", 1)
    before = f" NOT EXISTS ({before} AND a.event_seq = first.event_seq GROUP BY a.revision)"

    def shown():
        when = store.cutoff()
        found = [store.records(project_db, "pr_1", missed_by=by) for by in (None, when)]
        return [[r.sequence for r in some] for some in found], store.waiting(
            project_db, "pr_1", when
        )

    with pytest.MonkeyPatch.context() as old:
        old.setattr(automation_run, "MAX_EVENTS", 1000)
        now_shown = shown()
        old.setattr(store, "_UNRESERVED", before)
        assert shown() == now_shown
    assert now_shown[0][0] and now_shown[0][1] and now_shown[1][0]


@pytest.mark.parametrize("later", [False, True])
def test_who_became_lead_later_changes_nothing_about_an_event_that_waited(
    project_db, plugin, later
):
    """The rule would not have acted then, so it does not act now either."""
    stored_event(project_db, moment="assigned")
    with project_db.write() as conn:
        conn.execute("""UPDATE automations SET filters_json = '{"to":{"role":"lead"}}'""")
        conn.execute("UPDATE agents SET role = 'probe' WHERE principal_id = 'leader'")
    plugin.mode("on")
    plugin.gone()
    with write_tx(project_db) as tx:
        ticket = tx.query_one("SELECT id FROM tickets")["id"]
        payload = {"changed": ["assignee"], "assignee": {"old": None, "new": "leader"}}
        tx.emit("ticket.updated", actor_id="ada", ticket_id=ticket, payload=payload)
    assert recovery(project_db)["waiting"] == 1
    if later:
        with project_db.write() as conn:
            conn.execute("UPDATE agents SET role = 'lead' WHERE principal_id = 'leader'")
    plugin.back()
    automation_recovery.tick(project_db, None)
    found = recovery(project_db)
    assert effects(project_db)[:2] == ([], 0) and found["waiting"] == 0
    assert [m["reason"] for m in found["missed"]] == (["changed"] if later else [])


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
