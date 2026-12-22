"""A release changes its own ticket and its members under distinct actions."""

from collections.abc import Iterator
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features, release_actions, releases
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.labels import AWAITING_DEPLOY_ID
from crewhub_loops.domain.tickets import get_ticket
from test_archive_journal import family
from test_park_kept_every_writer import draft_release, history, park, set_release_lead, world


@pytest.fixture
def db() -> Iterator[Database]:
    database, _ = world()
    yield database
    database.close()


@pytest.fixture
def changes(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[wj.Entry]]:
    seen: list[wj.Entry] = []
    missed: list[str] = []
    judge = wj._covered

    def capture(scope: wj.Scope | None, table: str, op: str, *args: Any) -> bool:
        result = judge(scope, table, op, *args)
        if op != "insert":
            if (
                not result
                or scope is None
                or len(scope.footprint) != 1
                or scope.footprint[0].actions != scope.actions
            ):
                missed.append(table)
            else:
                seen.append(scope.footprint[0])
        return result

    monkeypatch.setattr(wj, "_covered", capture)
    yield seen
    assert wj.enabled() and not missed


def updated(tid: str, action: str, *columns: str, value: str | None = None) -> wj.Entry:
    return wj.Entry(
        "tickets", "update", tid, columns=frozenset(columns), value=value, actions=(action,)
    )


def test_draft_delete_and_edit_archive_each_family_under_the_right_action(
    db: Database, changes: list[wj.Entry]
) -> None:
    features.set_feature(db, None, "demo", features.RELEASES, True, revision=0, actor_id="nick")
    original, child = family(db)
    other, sub = family(db)
    changes.clear()
    made = releases.create_release(
        db,
        None,
        "demo",
        actor_id="nick",
        snapshot=[(original, get_ticket(db, original)["version"])],
        public_url="https://example.invalid",
    )
    rid, carrier = made["id"], made["ticket_id"]
    archived = ("structure", "bookkeeping")
    restored = ("structure", "bookkeeping", "position")
    # Clearing a parent's wait also clears the asker by trigger. Its child has no wait.
    assert changes == [
        updated(original, "release.draft", *archived, "wait"),
        updated(original, "release.draft", *archived, "wait"),
        updated(child, "release.draft", *archived),
    ]
    before = get_ticket(db, carrier)
    changes.clear()
    edit = release_actions.patch_release(
        db,
        None,
        rid,
        actor_id="nick",
        is_admin=True,
        revision=made["revision"],
        ticket_ids=[other],
        title="New title",
    )
    assert changes == [
        updated(original, "release.edit", *restored),
        updated(child, "release.edit", *restored),
        updated(other, "release.edit", *archived, "wait"),
        updated(other, "release.edit", *archived, "wait"),
        updated(sub, "release.edit", *archived),
        updated(carrier, "release.edit", "text"),
        updated(carrier, "release.edit", "text"),
        updated(carrier, "release.edit", "bookkeeping"),
    ]
    after = get_ticket(db, carrier)
    assert after["version"] == before["version"] + 1 and "New title" in after["title"]
    assert (
        db.query_one("SELECT body_text FROM ticket_body_revisions WHERE ticket_id = ?", (carrier,))[
            0
        ]
        == before["body_text"]
    )
    changes.clear()
    releases.delete_release(
        db, None, rid, actor_id="nick", is_admin=True, revision=edit["revision"]
    )
    assert changes == [
        updated(other, "release.delete", *restored),
        updated(sub, "release.delete", *restored),
        updated(carrier, "release.delete", *archived),
    ]
    assert get_ticket(db, carrier)["archived_at"]
    assert all(get_ticket(db, tid)["archived_at"] is None for tid in (original, child, other, sub))


@pytest.mark.parametrize("parker", ["nick", "lead2"])
def test_edit_of_parked_carrier_and_refusal_of_stale_or_unauthorized_edits(
    db: Database, changes: list[wj.Entry], parker: str
) -> None:
    made, carrier = draft_release(db)
    park(db, carrier, by=parker, assignee="lead")
    changes.clear()
    for admin, rev in [(False, made["revision"]), (True, made["revision"] + 1)]:
        with pytest.raises(ApiError) as refused:
            release_actions.patch_release(
                db, None, made["id"], actor_id="nick", is_admin=admin, revision=rev, lead_id="lead2"
            )
        assert refused.value.code == ("version_conflict" if admin else "forbidden")
    assert get_ticket(db, carrier)["assignee_id"] == "lead" and not changes
    release_actions.patch_release(
        db,
        None,
        made["id"],
        actor_id="nick",
        is_admin=True,
        revision=made["revision"],
        lead_id="lead2",
    )
    assignment = updated(carrier, "release.edit", "assign", "bookkeeping", "park")
    after = get_ticket(db, carrier)
    if parker == "lead2":
        # Migration 050 clears the park when the ticket goes back to its parker.
        assert changes == [assignment, assignment]
        assert after["parked_until"] is None
    else:
        assert changes == [assignment]
        assert after["parked_kept_for"] == "lead2"


def test_requesting_the_current_assignee_only_bumps_the_carrier(
    db: Database, changes: list[wj.Entry]
) -> None:
    made, carrier = draft_release(db)
    park(db, carrier, by="nick", assignee="lead2")
    before = get_ticket(db, carrier)
    changes.clear()
    set_release_lead(db, made, "lead2")
    after = get_ticket(db, carrier)
    assert changes == [updated(carrier, "release.edit", "bookkeeping")]
    assert after["version"] == before["version"] + 1
    assert after["parked_until"] == before["parked_until"] is not None
    assert history(db, carrier, "assignee")[-1] == ("nick", "lead2", "lead2")
    assert not history(db, carrier, "park_kept")


def test_title_only_edit_leaves_the_description_intact_and_repeating_it_is_a_noop(
    db: Database, changes: list[wj.Entry]
) -> None:
    made, carrier = draft_release(db)
    before = get_ticket(db, carrier)
    changes.clear()
    revision = made["revision"]
    for _ in range(2):
        edited = release_actions.patch_release(
            db, None, made["id"], actor_id="nick", is_admin=True, revision=revision, title="Update"
        )
        revision = edited["revision"]
    after = get_ticket(db, carrier)
    assert changes == [
        updated(carrier, "release.edit", "text"),
        updated(carrier, "release.edit", "bookkeeping"),
    ]
    assert revision == made["revision"] + 1 and after["version"] == before["version"] + 1
    assert history(db, carrier, "title") == [("nick", before["title"], after["title"])]
    assert after["body_json"] == before["body_json"] and not history(db, carrier, "body")
    assert not db.query_one("SELECT 1 FROM ticket_body_revisions WHERE ticket_id = ?", (carrier,))


def test_publication_accounts_for_review_and_only_the_ready_label(
    db: Database, changes: list[wj.Entry]
) -> None:
    made, carrier = draft_release(db)
    with db.write() as conn:
        conn.execute("UPDATE releases SET notes_text = 'Changes' WHERE id = ?", (made["id"],))
        conn.execute(
            "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, ?)",
            (carrier, AWAITING_DEPLOY_ID),
        )
    changes.clear()
    release_actions.publish_release(
        db, None, made["id"], actor_id="nick", is_admin=True, revision=made["revision"], force=True
    )
    assert changes == [
        updated(
            carrier, "release.publish", "move", "wait", "position", "bookkeeping", value="review"
        ),
        wj.Entry(
            "ticket_labels", "delete", carrier, key=AWAITING_DEPLOY_ID, actions=("release.publish",)
        ),
    ]
    row = get_ticket(db, carrier)
    assert row["status"] == "review" and row["waiting_on_id"] == "nick"
    assert not db.query_one(
        "SELECT 1 FROM ticket_labels WHERE ticket_id = ? AND label_id = ?",
        (carrier, AWAITING_DEPLOY_ID),
    )


@pytest.mark.parametrize(("waiting_on", "asker"), [("pat", "a1"), (None, None)])
def test_publication_never_claims_an_unchanged_wait(
    db: Database, changes: list[wj.Entry], waiting_on: str | None, asker: str | None
) -> None:
    made, carrier = draft_release(db)
    requested = release_actions.request_publish(
        db, None, made["id"], actor_id="nick", revision=made["revision"]
    )
    with db.write() as conn:
        conn.execute("UPDATE releases SET notes_text = 'Changes' WHERE id = ?", (made["id"],))
        if waiting_on is None:
            # A requester disabled after asking for publication receives no new wait.
            conn.execute("UPDATE users SET disabled = 1 WHERE principal_id = 'nick'")
        else:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES ('pat', 'user', 'Pat', 't')"
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES ('pat', 'member', 't')"
            )
            conn.execute(
                "UPDATE tickets SET waiting_on_id = ?, waiting_asker_id = ? WHERE id = ?",
                (waiting_on, asker, carrier),
            )
    before = get_ticket(db, carrier)
    assert (before["waiting_on_id"], before["waiting_asker_id"]) == (waiting_on, asker)
    changes.clear()
    release_actions.publish_release(
        db, None, made["id"], actor_id="lead", is_admin=False, revision=requested["revision"]
    )
    after = get_ticket(db, carrier)
    assert after["status"] == "review" and after["version"] == before["version"] + 1
    assert (after["waiting_on_id"], after["waiting_asker_id"]) == (waiting_on, asker)
    assert not history(db, carrier, "waiting_on")
    assert changes == [
        updated(carrier, "release.publish", "move", "position", "bookkeeping", value="review")
    ]


def test_failed_member_edit_restores_ticket_history_and_revision(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    made, carrier = draft_release(db)
    member = releases.release_members(db, made["id"])[0]["ticket_id"]
    before = get_ticket(db, member)
    previous = get_ticket(db, carrier)

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("interrupted edit")

    monkeypatch.setattr(release_actions, "_emit_updated", fail)
    with pytest.raises(RuntimeError, match="interrupted edit"):
        release_actions.patch_release(
            db,
            None,
            made["id"],
            actor_id="nick",
            is_admin=True,
            revision=made["revision"],
            title="Changed",
            ticket_ids=[],
        )
    assert dict(before) == dict(get_ticket(db, member))
    assert dict(previous) == dict(get_ticket(db, carrier))
    assert not db.query_one("SELECT 1 FROM ticket_body_revisions WHERE ticket_id = ?", (carrier,))
    assert releases.get_release(db, made["id"])["revision"] == made["revision"]


def test_requested_lead_moves_a_parked_carrier_once_and_clears_the_previous_asker(
    db: Database, changes: list[wj.Entry]
) -> None:
    made, carrier = draft_release(db)
    rid = made["id"]
    park(db, carrier, by="nick", assignee="lead")
    edit = release_actions.patch_release(
        db, None, rid, actor_id="nick", is_admin=True, revision=made["revision"], lead_id="lead2"
    )
    requested = release_actions.request_publish(
        db, None, rid, actor_id="nick", revision=edit["revision"]
    )
    with db.write() as conn:
        conn.execute("UPDATE releases SET notes_text = 'Changes' WHERE id = ?", (rid,))
        conn.execute(
            "UPDATE tickets SET waiting_on_id = 'a1', waiting_asker_id = 'a2' WHERE id = ?",
            (carrier,),
        )
        conn.execute(
            "INSERT INTO ticket_labels (ticket_id, label_id) VALUES (?, ?)",
            (carrier, AWAITING_DEPLOY_ID),
        )
    changes.clear()
    with pytest.raises(ApiError) as refused:
        release_actions.publish_release(
            db, None, rid, actor_id="lead", is_admin=False, revision=requested["revision"]
        )
    assert refused.value.code == "forbidden" and not changes
    for _ in range(2):
        release_actions.publish_release(
            db, None, rid, actor_id="lead2", is_admin=False, revision=requested["revision"]
        )
    move = updated(
        carrier,
        "release.publish",
        "move",
        "wait",
        "position",
        "bookkeeping",
        "park",
        value="review",
    )
    assert changes == [
        move,
        move,
        move,
        wj.Entry(
            "ticket_labels", "delete", carrier, key=AWAITING_DEPLOY_ID, actions=("release.publish",)
        ),
    ]
    row = get_ticket(db, carrier)
    assert row["waiting_on_id"] == "nick" and row["waiting_asker_id"] is None
    assert row["parked_until"] is None


def test_replacing_a_description_is_covered_only_through_the_release_edit(
    db: Database,
    strict_on: None,
) -> None:
    """`replace_body` opens no scope of its own: its caller, the edit of a release, does. A direct
    call still writes and keeps the old text, but the journal sees it as uncovered."""
    from crewhub_loops.domain import body_revisions
    from crewhub_loops.domain.tickets import plain_doc
    from crewhub_loops.domain.tx import write_tx

    made, carrier = draft_release(db)
    original = get_ticket(db, carrier)["body_text"]
    wj.sandbox(db)
    release_actions.patch_release(
        db,
        None,
        made["id"],
        actor_id="nick",
        is_admin=True,
        revision=made["revision"],
        ticket_ids=[],
    )
    assert wj.enabled() and wj.sandbox_take() == ([], [])
    before = get_ticket(db, carrier)
    assert before["body_text"] != original
    envelope = plain_doc("New list")
    with write_tx(db) as tx:
        assert body_revisions.replace_body(tx, before, "lead", envelope, "New list")
        assert not body_revisions.replace_body(
            tx, get_ticket(tx, carrier), "lead", envelope, "Ignored"
        )
    rows, off = wj.sandbox_take()
    assert not off and len(rows) == 1
    assert rows[0][:3] == ("tickets", "update", carrier)
    assert rows[0][3].endswith("domain/body_revisions.py::replace_body")
    assert get_ticket(db, carrier)["body_text"] == "New list"
    revisions = body_revisions.list_revisions(db, carrier)
    assert [r["changedBy"]["id"] for r in revisions] == ["lead", "nick"]
    assert (
        body_revisions.get_revision(db, carrier, revisions[0]["id"])["bodyText"]
        == before["body_text"]
    )
