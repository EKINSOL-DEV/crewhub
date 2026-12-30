"""CL-853: a creation covers its new row and exact labels, through every calling route."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.permission_transitions import CREATIONS
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, milestone_members, milestones, releases, tutorial
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, create_ticket_in_tx
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.seed import features as seed
from test_park_kept_every_writer import world


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Database]:
    monkeypatch.delenv(wj.ENV, raising=False)
    database, _ = world()
    wj.reset_process_state()
    yield database
    database.close()


@pytest.fixture
def creations(monkeypatch: pytest.MonkeyPatch) -> list[wj.Scope]:
    scopes: list[wj.Scope] = []
    observe = wj.observe

    def capture(tx: Tx) -> None:
        for scope in tx.write_scopes.values():
            if any(e.table == "tickets" and e.operation == "insert" for e in scope.footprint):
                scopes.append(scope)
        observe(tx)

    monkeypatch.setattr(wj, "observe", capture)
    return scopes


def _assert_insert_needs_every_action(scope: wj.Scope) -> None:
    """Replay the actual footprint with each ticket action missing in turn."""
    insert = scope.footprint[0]
    required = tuple(a for a in scope.actions if a != "ticket.mark_ready")

    def covered(candidate: wj.Scope) -> bool:
        return wj._covered(
            candidate, "tickets", "insert", insert.object_id, None, "*", insert.value
        )

    assert covered(wj.Scope(required, scope.footprint))
    for missing in required:
        partial = tuple(a for a in scope.actions if a != missing)
        assert not covered(wj.Scope(partial, scope.footprint)), missing
    assert not covered(wj.Scope(scope.actions, scope.footprint, own_state=True))


def test_nested_creations_keep_their_own_status_actor_project_and_labels(
    db: Database, creations: list[wj.Scope]
) -> None:
    with write_tx(db) as tx:
        parent = create_ticket_in_tx(
            tx,
            actor_id="lead",
            project="demo",
            title="Parent",
            status="planned",
            label_ids=["lb_smoke", "lb_smoke"],
        )
        child = create_ticket_in_tx(
            tx,
            actor_id="nick",
            project="demo",
            title="Child",
            parent=parent["id"],
            status="done",
            rule_overrides={"review_max_rounds": 3},
        )
    assert parent["created_by"] == "lead" and child["created_by"] == "nick"
    assert parent["project_id"] == child["project_id"]
    assert child["parent_id"] == parent["id"]
    first, second = creations
    assert first.actions == ("ticket.create", "ticket.move_plan")
    assert set(second.actions) == {
        "ticket.create_done",
        "ticket.subtask",
        "ticket.create_override_rules",
    }
    _assert_insert_needs_every_action(first)
    _assert_insert_needs_every_action(second)
    assert [(e.object_id, e.value, e.key) for e in first.footprint] == [
        (parent["id"], "planned", None),
        (parent["id"], None, "lb_smoke"),
    ]
    assert [(e.object_id, e.value) for e in second.footprint] == [(child["id"], "done")]
    assert wj.counts() == {
        ("tickets", "insert", "covered"): 2,
        ("ticket_labels", "insert", "covered"): 1,
    }


def test_ready_has_its_own_action_and_a_system_seed_cannot_borrow_one(
    db: Database, creations: list[wj.Scope], monkeypatch: pytest.MonkeyPatch
) -> None:
    create_ticket(
        db,
        None,
        project="demo",
        actor_id="lead",
        title="Ready",
        status="in_progress",
        label_ids=["lb_awaiting_deploy"],
    )
    feature = seed.SeedFeature(title="Feature", seed_id="example", labels=["smoke"])
    monkeypatch.setattr(seed, "load_features", lambda path: {"demo": [feature]})
    assert seed.seed_features(db, Path("unused"), dry_run=True).created == ["demo/example"]
    assert seed.seed_features(db, Path("unused")).created == ["demo/example"]
    assert seed.seed_features(db, Path("unused")).existing == ["demo/example"]
    regular, system = creations
    assert regular.actions == ("ticket.create", "ticket.move_work", "ticket.mark_ready")
    ticket, ready = regular.footprint
    assert ticket.actions == ("ticket.create",)
    _assert_insert_needs_every_action(regular)
    assert not ready.permits(wj.Scope(("ticket.create", "ticket.move_work"), regular.footprint))
    assert ready.permits(wj.Scope(("ticket.mark_ready",), regular.footprint))
    assert ready.actions == ("ticket.mark_ready",) and ready.key == "lb_awaiting_deploy"
    assert system.actions == ("seed_feature",) and not system.own_state
    seeded, smoke = system.footprint
    assert seeded.value == "backlog" and seeded.object_id == smoke.object_id
    assert (
        smoke.key == "lb_smoke"
        and smoke.required_actions == seeded.required_actions == system.actions
    )
    assert wj.counts() == {
        ("tickets", "insert", "covered"): 2,
        ("ticket_labels", "insert", "covered"): 2,
    }


def test_initial_wait_and_ready_need_distinct_actions_on_the_same_ticket(
    db: Database, creations: list[wj.Scope]
) -> None:
    ticket = create_ticket(
        db,
        None,
        project="demo",
        actor_id="lead",
        title="Check deployment",
        status="in_progress",
        waiting_on_id="nick",
        label_ids=["lb_smoke", "lb_awaiting_deploy"],
    )
    assert ticket["waiting_on_id"] == "nick" and ticket["waiting_asker_id"] is None
    (scope,) = creations
    insert, ready, smoke = scope.footprint
    assert all(entry.object_id == ticket["id"] for entry in scope.footprint)
    assert insert.required_actions == ("ticket.create", "ticket.move_work", "ticket.set_wait")
    assert scope.actions == (*insert.required_actions, "ticket.mark_ready")
    _assert_insert_needs_every_action(scope)
    without_ready = wj.Scope(insert.required_actions, scope.footprint)
    assert insert.permits(without_ready)
    assert ready.key == "lb_awaiting_deploy" and not ready.permits(without_ready)
    assert smoke.key == "lb_smoke" and smoke.permits(without_ready)
    assert wj.counts() == {
        ("tickets", "insert", "covered"): 1,
        ("ticket_labels", "insert", "covered"): 2,
    }


def test_seeded_ready_needs_both_import_actions(
    db: Database, creations: list[wj.Scope], monkeypatch: pytest.MonkeyPatch
) -> None:
    feature = seed.SeedFeature(
        title="Feature", seed_id="example", status="review", labels=["awaiting-deploy"]
    )
    monkeypatch.setattr(seed, "load_features", lambda path: {"demo": [feature]})
    seed.seed_features(db, Path("unused"))
    (scope,) = creations
    ticket, ready = scope.footprint
    assert ticket.value == "review" and ticket.required_actions == ("seed_feature",)
    assert ready.key == "lb_awaiting_deploy" and ready.object_id == ticket.object_id
    assert scope.actions == ("seed_feature", "seed_feature_ready")
    for action in (*scope.actions, "ticket.mark_ready"):
        assert not ready.permits(wj.Scope((action,), scope.footprint))
    assert not ready.permits(wj.Scope(scope.actions, scope.footprint, own_state=True))
    assert wj.counts() == {
        ("tickets", "insert", "covered"): 1,
        ("ticket_labels", "insert", "covered"): 1,
    }


def test_generic_system_and_conflicting_seed_calls_stay_uncovered(
    db: Database, strict_on: None, creations: list[wj.Scope]
) -> None:
    wj.sandbox(db)
    with write_tx(db) as tx:
        for actor, fields in [
            ("system", {"seed_id": "unmarked"}),
            ("system", {"creation_road": "feature_seed"}),
            ("system", {"creation_road": "feature_seed", "seed_id": "bad id"}),
            (
                "system",
                {"creation_road": "feature_seed", "seed_id": "extra", "extra": lambda *_: None},
            ),
            (
                "system",
                {"creation_road": "feature_seed", "seed_id": "assigned", "assignee_id": "lead"},
            ),
            ("nick", {"creation_road": "feature_seed", "seed_id": "other"}),
        ]:
            options: dict[str, Any] = dict(fields)
            create_ticket_in_tx(
                tx,
                actor_id=actor,
                project="demo",
                title="Direct",
                label_ids=["lb_smoke"],
                **options,
            )
    assert len(creations) == 6 and all(
        not scope.actions and not scope.own_state for scope in creations
    )
    assert wj.counts() == {
        ("tickets", "insert", "uncovered"): 6,
        ("ticket_labels", "insert", "uncovered"): 6,
    }


def test_quick_ask_milestone_and_release_carrier_keep_their_actions(
    db: Database, creations: list[wj.Scope]
) -> None:
    for feature in (features.MILESTONES, features.RELEASES):
        features.set_feature(db, None, "demo", feature, True, revision=0, actor_id="nick")
    ms = milestones.create_milestone(db, None, "demo", actor_id="nick", title="M", owner_id="a1")
    done = create_ticket(db, None, project="demo", actor_id="nick", title="Finished", status="done")
    creations.clear()
    create_ticket(
        db,
        None,
        actor_id="nick",
        project="demo",
        title="Ask",
        kind="question",
        assignee_id="lead",
        quick_ask=True,
    )
    milestone_members.create_held_ticket(
        db, None, ms["id"], actor_id="a1", title="Prepared", label_ids=["lb_smoke"]
    )
    create_ticket(
        db, None, actor_id="a1", project="demo", title="Held", milestone_id=ms["id"], held=True
    )
    draft = releases.create_release(
        db,
        None,
        "demo",
        actor_id="nick",
        snapshot=[(done["id"], done["version"])],
        public_url="https://example.invalid",
    )
    quick, prepared, held, carrier = creations
    assert quick.actions == ("ticket.quick_ask",)
    assert prepared.actions == ("milestone.members",)
    assert set(held.actions) == {"ticket.create", "milestone.members"}
    _assert_insert_needs_every_action(held)
    assert carrier.actions == ("release.draft",)
    assert {e.object_id for e in carrier.footprint} == {draft["ticket_id"]}
    release_label = db.query_one(
        "SELECT id FROM labels WHERE project_id IS NULL AND name = 'release'"
    )
    assert {e.key for e in carrier.footprint} == {None, release_label["id"]}
    assert wj.counts()[("ticket_labels", "insert", "covered")] == 2


def test_tutorial_trigger_labels_use_actual_global_ids_only_for_that_project(
    db: Database, monkeypatch: pytest.MonkeyPatch, creations: list[wj.Scope]
) -> None:
    with db.write() as conn:
        conn.execute("UPDATE labels SET id = 'lb_existing' WHERE id = 'lb_smoke'")
    monkeypatch.setattr(tutorial, "_lead_id", lambda tx: "lead")
    sample = tutorial.SampleTicket(title="Example", seed_id="demo")
    monkeypatch.setattr(tutorial, "load_sample", lambda path: [sample])
    tutorial.start(db, None, actor_id="nick", config_dir=Path("unused"))
    create_ticket(db, None, project="tutorial", actor_id="nick", title="Real question")
    create_ticket(db, None, project="demo", actor_id="nick", title="Outside")
    seed, real, outside = creations
    assert seed.own_state and not seed.actions
    assert not real.own_state and real.actions == ("ticket.create",)
    for scope in (seed, real):
        assert {e.key for e in scope.footprint} == {None, "lb_existing", "lb_tutorial"}
    assert len(outside.footprint) == 1
    assert wj.counts()[("ticket_labels", "insert", "covered")] == 4


def test_another_ticket_an_extra_label_and_a_later_reinsert_are_uncovered(
    db: Database, monkeypatch: pytest.MonkeyPatch, strict_on: None
) -> None:
    other = create_ticket(db, None, project="demo", actor_id="nick", title="Other")
    execute = Tx.execute
    insert = "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, ?)"

    def inject(tx: Tx, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Cursor:
        cursor = execute(tx, sql, params)
        if sql.startswith("INSERT INTO tickets "):
            execute(tx, insert, (other["id"], "lb_smoke"))
            execute(tx, insert, (params[0], "lb_tutorial"))
        return cursor

    def late(tx: Tx, row: sqlite3.Row) -> None:
        tx.execute(
            "DELETE FROM ticket_labels WHERE ticket_id = ? AND label_id = 'lb_smoke'", (row["id"],)
        )
        tx.execute(insert, (row["id"], "lb_smoke"))

    monkeypatch.setattr(Tx, "execute", inject)
    wj.sandbox(db)  # Deliberately inject extra writes here.
    wj.reset_process_state()
    create_ticket(
        db, None, project="demo", actor_id="nick", title="New", label_ids=["lb_smoke"], extra=late
    )
    assert wj.counts() == {
        ("tickets", "insert", "covered"): 1,
        ("ticket_labels", "insert", "covered"): 1,
        ("ticket_labels", "insert", "uncovered"): 3,
        ("ticket_labels", "delete", "uncovered"): 1,
    }


def test_rejected_override_rolls_back_both_inserts_and_the_counter(db: Database) -> None:
    with pytest.raises(ApiError) as error:
        create_ticket(
            db,
            None,
            project="demo",
            actor_id="a1",
            title="Forbidden",
            label_ids=["lb_smoke"],
            rule_overrides={"review_max_rounds": 3},
        )
    assert error.value.code == "overrides_people_only"
    assert not db.query("SELECT 1 FROM tickets") and not db.query("SELECT 1 FROM ticket_labels")
    assert db.query_one("SELECT next_number FROM projects WHERE slug = 'demo'")[0] == 1
    assert not wj.counts()


@pytest.mark.parametrize(
    "mapping",
    [
        ("ticket.move_plan",),
        ("ticket.move_plan", "ticket.create"),
        ("ticket.create",),
        ("ticket.create", "ticket.create_done"),
        ("ticket.create", "ticket.move_work"),
    ],
)
def test_inconsistent_status_mapping_covers_neither_the_new_row_nor_its_labels(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    strict_on: None,
    creations: list[wj.Scope],
    mapping: tuple[str, ...],
) -> None:
    wj.sandbox(db)
    monkeypatch.setitem(CREATIONS, "planned", mapping)
    made = create_ticket(
        db,
        None,
        project="demo",
        actor_id="nick",
        title="Plan",
        status="planned",
        label_ids=["lb_awaiting_deploy"],
    )
    assert made["status"] == "planned"
    assert not creations[0].actions
    assert wj.counts() == {
        ("tickets", "insert", "uncovered"): 1,
        ("ticket_labels", "insert", "uncovered"): 1,
    }


def test_conflicting_creation_routes_and_system_callers_cannot_claim_user_actions(
    db: Database, strict_on: None, creations: list[wj.Scope]
) -> None:
    wj.sandbox(db)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " SELECT 'other-system', 'system', 'Import', created_at FROM principals WHERE id = 'system'"
        )
    with write_tx(db) as tx:

        def direct(actor: str = "nick", **fields: Any) -> None:
            create_ticket_in_tx(tx, actor_id=actor, project="demo", title="Direct", **fields)

        direct(quick_ask=True, status="done", kind="question", assignee_id="lead")
        direct(quick_ask=True, creation_road="release.draft", kind="question", assignee_id="lead")
        direct(creation_road="milestone.members")
        direct(creation_road="release.draft", status="done")
        direct("lead", quick_ask=True, kind="question", assignee_id="lead")
        direct("legacy-import")
        direct("other-system")
    assert len(creations) == 7
    assert all(not scope.actions and not scope.own_state for scope in creations)
    assert wj.counts() == {("tickets", "insert", "uncovered"): 7}


def test_tutorial_creation_continues_if_only_the_journal_label_lookup_fails(
    db: Database, strict_on: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    wj.sandbox(db)
    monkeypatch.setattr(tutorial, "_lead_id", lambda tx: "lead")
    sample = tutorial.SampleTicket(title="Example", seed_id="demo")
    monkeypatch.setattr(tutorial, "load_sample", lambda path: [sample])
    query = Tx.query

    def failed_lookup(tx: Tx, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        if sql.startswith("SELECT id FROM labels WHERE project_id IS NULL"):
            raise sqlite3.OperationalError("diagnostic unavailable")
        return query(tx, sql, params)

    monkeypatch.setattr(Tx, "query", failed_lookup)
    tutorial.start(db, None, actor_id="nick", config_dir=Path("unused"))
    assert {row["label_id"] for row in db.query("SELECT label_id FROM ticket_labels")} == {
        "lb_smoke",
        "lb_tutorial",
    }
    assert "tutorial labels" in caplog.text and "diagnostic unavailable" not in caplog.text
    assert wj.counts() == {
        ("tickets", "insert", "covered"): 1,
        ("ticket_labels", "insert", "uncovered"): 2,
    }


def test_unknown_creator_kind_keeps_the_write_but_grants_no_coverage(
    db: Database, strict_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    wj.sandbox(db)
    query = Tx.query_one

    def failed_kind(tx: Tx, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        if sql.startswith("SELECT kind FROM principals WHERE id = ?"):
            raise sqlite3.OperationalError("diagnostic unavailable")
        return query(tx, sql, params)

    monkeypatch.setattr(Tx, "query_one", failed_kind)
    row = create_ticket(db, None, actor_id="nick", project="demo", title="Still created")
    assert (
        db.query_one("SELECT title FROM tickets WHERE id = ?", (row["id"],))[0] == "Still created"
    )
    assert wj.counts() == {("tickets", "insert", "uncovered"): 1}


def test_a_direct_agent_call_cannot_claim_a_human_release_draft(
    db: Database, strict_on: None, creations: list[wj.Scope]
) -> None:
    """The API rejects this actor. A direct internal call must remain visible as uncovered."""
    features.set_feature(db, None, "demo", features.RELEASES, True, revision=0, actor_id="nick")
    done = create_ticket(db, None, project="demo", actor_id="nick", title="Finished", status="done")
    creations.clear()
    wj.sandbox(db)
    draft = releases.create_release(
        db,
        None,
        "demo",
        actor_id="lead",
        snapshot=[(done["id"], done["version"])],
        public_url="https://example.invalid",
    )
    assert len(creations) == 1
    assert not creations[0].actions and not creations[0].own_state
    rows, off = wj.sandbox_take()
    assert not off
    assert sorted((table, op, obj) for table, op, obj, _ in rows) == [
        ("ticket_labels", "insert", draft["ticket_id"]),
        ("tickets", "insert", draft["ticket_id"]),
        ("tickets", "update", done["id"]),
    ]


def test_tutorial_setup_stops_if_the_label_lookup_loses_the_transaction(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tutorial, "_lead_id", lambda tx: "lead")
    sample = tutorial.SampleTicket(title="Example", seed_id="demo")
    monkeypatch.setattr(tutorial, "load_sample", lambda path: [sample])
    query = Tx.query

    def rolled_back(tx: Tx, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        if sql.startswith("SELECT id FROM labels WHERE project_id IS NULL"):
            tx.conn.rollback()
            raise sqlite3.OperationalError("label lookup rolled back")
        return query(tx, sql, params)

    monkeypatch.setattr(Tx, "query", rolled_back)
    with pytest.raises(sqlite3.OperationalError, match="label lookup rolled back"):
        tutorial.start(db, None, actor_id="nick", config_dir=Path("unused"))
    assert not db.query("SELECT id FROM tickets")
    assert not db.query("SELECT label_id FROM ticket_labels")


@pytest.mark.parametrize(
    ("status", "move"),
    [
        ("planned", "ticket.move_plan"),
        ("in_progress", "ticket.move_work"),
        ("review", "ticket.move_work"),
    ],
)
def test_initial_wait_needs_creation_move_and_wait_but_gives_no_withdrawal_claim(
    db: Database, creations: list[wj.Scope], status: str, move: str
) -> None:
    ticket = create_ticket(
        db,
        None,
        actor_id="a1",
        project="demo",
        title="Ask",
        assignee_id="a1",
        waiting_on_id="nick",
        status=status,
    )
    assert ticket["waiting_on_id"] == "nick" and ticket["waiting_asker_id"] is None
    (scope,) = creations
    assert scope.actions == ("ticket.create", move, "ticket.set_wait")
    (insert,) = scope.footprint
    _assert_insert_needs_every_action(scope)
    assert insert.required_actions == ("ticket.create", move, "ticket.set_wait")
    for action in scope.actions:
        assert not insert.permits(wj.Scope((action,), scope.footprint))
    assert not insert.permits(wj.Scope(("ticket.create", move), scope.footprint))
    assert not insert.permits(wj.Scope(scope.actions, scope.footprint, own_state=True))
    assert wj.counts() == {("tickets", "insert", "covered"): 1}


@pytest.mark.parametrize("role", ["assignee", "operator", "ordinary"])
def test_any_agent_creates_a_ticket_that_waits_on_a_person(
    db: Database, creations: list[wj.Scope], role: str
) -> None:
    with db.write() as conn:
        if role == "operator":
            conn.execute("UPDATE agents SET is_operator = 1 WHERE principal_id = 'a1'")
    assignee = "a1" if role == "assignee" else "a2"

    def ask(waiting_on: str) -> sqlite3.Row:
        return create_ticket(
            db,
            None,
            actor_id="a1",
            project="demo",
            title="Ask",
            assignee_id=assignee,
            waiting_on_id=waiting_on,
        )

    made = [ask("nick"), ask("a2")]
    with db.write() as conn:
        conn.execute("UPDATE users SET disabled = 1 WHERE principal_id = 'nick'")
    made.append(ask("nick"))  # a disabled person is accepted at creation too
    assert [t["waiting_on_id"] for t in made] == ["nick", "a2", "nick"]
    assert all(t["waiting_asker_id"] is None for t in made)
    assert [scope.actions for scope in creations] == [("ticket.create", "ticket.set_wait")] * 3
    assert wj.counts() == {("tickets", "insert", "covered"): 3}


def test_done_creation_ignores_initial_wait(db: Database, creations: list[wj.Scope]) -> None:
    ticket = create_ticket(
        db,
        None,
        actor_id="nick",
        project="demo",
        title="Finished",
        waiting_on_id="a1",
        status="done",
    )
    assert ticket["waiting_on_id"] is ticket["waiting_asker_id"] is None
    assert creations[0].actions == ("ticket.create_done",)
