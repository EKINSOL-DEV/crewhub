"""The Ready label is an ordinary field of the create and edit forms. Only the explicit action asks
for a person or the project's lead."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, ready_for_deploy
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID as READY
from crewhub_loops.domain.labels import ticket_label_rows
from crewhub_loops.domain.tickets import create_ticket, get_ticket, update_ticket
from crewhub_loops.seed import features as seed
from test_park_kept_every_writer import history, world


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Database]:
    monkeypatch.delenv(wj.ENV, raising=False)
    database, _ = world()
    wj.reset_process_state()
    yield database
    database.close()


@pytest.mark.parametrize("role", ["assignee", "operator", "ordinary"])
def test_any_agent_sets_ready_on_the_forms_but_not_through_the_action(
    db: Database, role: str
) -> None:
    features.set_feature(db, None, "demo", features.DEPLOY, True, revision=0, actor_id="nick")
    if role == "operator":
        with db.write() as conn:
            conn.execute("UPDATE agents SET is_operator = 1 WHERE principal_id = 'a1'")
    ticket = create_ticket(
        db,
        None,
        actor_id="nick",
        project="demo",
        title="Original",
        assignee_id="a1" if role == "assignee" else "a2",
        status="in_progress",
    )
    tid = ticket["id"]
    wj.reset_process_state()
    for wanted in (["lb_smoke", READY], ["lb_smoke"]):
        with pytest.raises(ApiError) as direct:
            ready_for_deploy.set_ready(
                db, None, tid, actor_id="a1", version=ticket["version"], ready=READY in wanted
            )
        assert direct.value.code == "forbidden"
        ticket = update_ticket(
            db, None, tid, actor_id="a1", version=ticket["version"], changes={"labels": wanted}
        )
        assert {row["id"] for row in ticket_label_rows(db, tid)} == set(wanted)
    assert [(who, new) for who, _, new in history(db, tid, "labels")] == [
        ("a1", ["awaiting-deploy", "smoke"]),
        ("a1", ["smoke"]),
    ]
    made = create_ticket(db, None, actor_id="a1", project="demo", title="Merged", label_ids=[READY])
    assert [row["id"] for row in ticket_label_rows(db, made["id"])] == [READY]
    counts = wj.counts()
    assert counts["ticket_labels", "insert", "covered"] == 3
    assert counts["ticket_labels", "delete", "covered"] == 1
    assert not [key for key in counts if key[2] == "uncovered"]


def test_editing_other_labels_keeps_ready_until_the_designated_lead_removes_it(
    db: Database,
) -> None:
    ticket = create_ticket(
        db, None, actor_id="nick", project="demo", title="Draft", label_ids=[READY]
    )
    tid = ticket["id"]
    changed = update_ticket(
        db,
        None,
        tid,
        actor_id="a1",
        version=ticket["version"],
        changes={"labels": ["lb_smoke", READY]},
    )
    assert {row["id"] for row in ticket_label_rows(db, tid)} == {"lb_smoke", READY}
    update_ticket(
        db, None, tid, actor_id="lead", version=changed["version"], changes={"labels": ["lb_smoke"]}
    )
    assert [row["id"] for row in ticket_label_rows(db, tid)] == ["lb_smoke"]


def test_system_import_preserves_ready(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    feature = seed.SeedFeature(title="Imported", seed_id="example", labels=["awaiting-deploy"])
    monkeypatch.setattr(seed, "load_features", lambda path: {"demo": [feature]})
    assert seed.seed_features(db, Path("unused")).created == ["demo/example"]
    ticket = get_ticket(db, "DM-1")
    assert [row["id"] for row in ticket_label_rows(db, ticket["id"])] == [READY]


def test_a_seed_id_alone_keeps_ready_but_claims_no_action(db: Database, strict_on: None) -> None:
    wj.sandbox(db)
    ticket = create_ticket(
        db,
        None,
        actor_id="system",
        project="demo",
        title="Draft",
        seed_id="example",
        label_ids=[READY],
    )
    assert [row["id"] for row in ticket_label_rows(db, ticket["id"])] == [READY]
    assert wj.counts() == {
        ("tickets", "insert", "uncovered"): 1,
        ("ticket_labels", "insert", "uncovered"): 1,
    }
