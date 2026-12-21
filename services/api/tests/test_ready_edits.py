"""Explicit Ready changes have the same actor rule on every ticket form."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, ready_for_deploy
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID as READY
from crewhub_loops.domain.labels import ticket_label_rows
from crewhub_loops.domain.tickets import create_ticket, get_ticket, update_ticket
from crewhub_loops.seed import features as seed
from test_park_kept_every_writer import history, world


@pytest.fixture
def db() -> Iterator[Database]:
    database, _ = world()
    yield database
    database.close()


@pytest.mark.parametrize("adding", [True, False])
def test_operator_cannot_change_ready_in_a_mixed_edit(db: Database, adding: bool) -> None:
    features.set_feature(db, None, "demo", features.DEPLOY, True, revision=0, actor_id="nick")
    with db.write() as conn:
        conn.execute("UPDATE agents SET is_operator = 1 WHERE principal_id = 'a1'")
    before = [] if adding else [READY]
    ticket = create_ticket(
        db,
        None,
        actor_id="nick",
        project="demo",
        title="Original",
        assignee_id="a1",
        status="in_progress",
        label_ids=before,
    )
    tid, version = ticket["id"], ticket["version"]
    with pytest.raises(ApiError) as direct:
        ready_for_deploy.set_ready(db, None, tid, actor_id="a1", version=version, ready=adding)
    with pytest.raises(ApiError) as mixed:
        update_ticket(
            db,
            None,
            tid,
            actor_id="a1",
            version=version,
            changes={"title": "Changed", "labels": ["lb_smoke", READY] if adding else ["lb_smoke"]},
        )
    assert direct.value.code == mixed.value.code == "forbidden"
    assert get_ticket(db, tid) == ticket
    assert [row["id"] for row in ticket_label_rows(db, tid)] == before
    assert not history(db, tid, "title") and not history(db, tid, "labels")
    assert not db.query(
        "SELECT seq FROM events WHERE ticket_id = ? AND type = 'ticket.updated'", (tid,)
    )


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


def test_another_lead_cannot_create_a_ready_ticket_or_spend_its_number(db: Database) -> None:
    with pytest.raises(ApiError) as refused:
        create_ticket(db, None, actor_id="lead2", project="demo", title="Draft", label_ids=[READY])
    assert refused.value.code == "forbidden"
    ticket = create_ticket(
        db, None, actor_id="lead", project="demo", title="Draft", label_ids=[READY]
    )
    assert ticket["key"] == "DM-1"
    assert [row["id"] for row in ticket_label_rows(db, ticket["id"])] == [READY]


def test_system_import_preserves_ready(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    feature = seed.SeedFeature(title="Imported", seed_id="example", labels=["awaiting-deploy"])
    monkeypatch.setattr(seed, "load_features", lambda path: {"demo": [feature]})
    assert seed.seed_features(db, Path("unused")).created == ["demo/example"]
    ticket = get_ticket(db, "DM-1")
    assert [row["id"] for row in ticket_label_rows(db, ticket["id"])] == [READY]


def test_seed_id_alone_does_not_allow_a_system_caller_to_add_ready(db: Database) -> None:
    with pytest.raises(ApiError) as refused:
        create_ticket(
            db,
            None,
            actor_id="system",
            project="demo",
            title="Draft",
            seed_id="example",
            label_ids=[READY],
        )
    assert refused.value.code == "forbidden"
    assert not db.query("SELECT id FROM tickets")
