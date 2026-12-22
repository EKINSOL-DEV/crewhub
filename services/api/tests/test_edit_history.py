"""An edit and its history must survive or roll back together."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from crewhub_loops.api.bodies import sanitize_body
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automations, project_type_store, reports, scheduled_tasks, tickets
from crewhub_loops.domain import ticket_template_store as templates
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.richtext.profiles import BODY_KINDS

ADMIN = Principal("ada", "user", "", "session", role="admin")


@contextmanager
def _fail_write(db: Database, operation: str) -> Iterator[None]:
    """Fail the second write in the transaction, then allow an ordinary retry."""
    with db.write() as conn:
        conn.execute(
            f"CREATE TEMP TRIGGER interrupt_edit AFTER {operation}"
            " BEGIN SELECT RAISE(ABORT, 'edit interrupted'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="edit interrupted"):
        yield
    with db.write() as conn:
        conn.execute("DROP TRIGGER interrupt_edit")


def _immutable(db: Database, table: str) -> None:
    for sql in (f"UPDATE {table} SET version = 0", f"DELETE FROM {table}"):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"), db.write() as conn:
            conn.execute(sql)


def test_a_failed_ticket_history_insert_rolls_back_the_text(project_db: Database) -> None:
    db = project_db
    original = sanitize_body(BODY_KINDS["ticket"], None, "Original")
    assert original is not None
    ticket = tickets.create_ticket(
        db,
        None,
        actor_id="ada",
        project="alpha",
        title="Plan",
        body=original.envelope,
        body_text=original.body_text,
    )
    changes = {"body": None, "body_text": ""}

    def change() -> sqlite3.Row:
        return tickets.update_ticket(
            db, None, ticket["id"], actor_id="ada", version=ticket["version"], changes=changes
        )

    with _fail_write(db, "INSERT ON ticket_body_revisions"):
        change()
    assert db.query_one("SELECT * FROM tickets") == ticket
    assert change()["body_text"] == ""
    (old,) = db.query("SELECT actor_id, version, body_text FROM ticket_body_revisions")
    assert tuple(old) == ("ada", ticket["version"], "Original")


def test_a_failed_report_edit_keeps_no_history_of_an_uncommitted_change(
    project_db: Database,
) -> None:
    db = project_db
    report = reports.create_report(
        db, None, "alpha", actor_id="ada", title="Original", summary="Summary", body=None
    )

    def change() -> sqlite3.Row:
        return reports.update_report(
            db,
            None,
            "alpha",
            report["number"],
            actor_id="ada",
            is_admin=True,
            title="Edited",
            summary=None,
            body=None,
        )

    with _fail_write(db, "UPDATE ON reports"):
        change()
    assert not db.query("SELECT id FROM report_revisions")
    assert change()["title"] == "Edited"
    (old,) = db.query("SELECT actor_id, version, title FROM report_revisions")
    assert tuple(old) == ("ada", report["version"], "Original")


def test_type_and_template_imports_keep_only_the_states_they_replace(project_db: Database) -> None:
    db = project_db
    body = sanitize_body(BODY_KINDS["ticket_template"], None, "## Plan")
    assert body is not None and body.envelope
    envelope = body.envelope
    with write_tx(db) as tx:
        project_type_store.insert_made_in_tx(
            tx, actor_id="ada", type_id="demo", label="First", explainer="Example", skills=[]
        )
        templates.insert_clean_in_tx(
            tx,
            actor_id="ada",
            name="demo",
            label="Draft",
            kinds=["task"],
            envelope=envelope,
            hints={},
        )

    def replace() -> None:
        with write_tx(db) as tx:
            project_type_store.replace_made_in_tx(
                tx, actor_id="ada", type_id="demo", label="Next", explainer="Example", skills=[]
            )
            templates.replace_clean_in_tx(
                tx,
                actor_id="ada",
                name="demo",
                label="Final",
                kinds=["task"],
                envelope=envelope,
                hints={},
            )

    with _fail_write(db, "UPDATE ON ticket_templates"):
        replace()
    assert not db.query("SELECT id FROM project_type_revisions")
    assert not db.query("SELECT id FROM ticket_template_revisions")
    replace()
    (old_type,) = db.query("SELECT actor_id, version, label FROM project_type_revisions")
    (old_template,) = db.query("SELECT actor_id, version, label FROM ticket_template_revisions")
    assert tuple(old_type) == ("ada", 1, "First")
    assert tuple(old_template) == ("ada", 1, "Draft")
    _immutable(db, "project_type_revisions")
    _immutable(db, "ticket_template_revisions")


@pytest.mark.parametrize("kind", ["task", "automation"])
def test_a_draft_deletion_records_both_versions_only_on_commit(
    project_db: Database, kind: str
) -> None:
    db = project_db
    if kind == "task":
        raw: dict[str, object] = {
            "name": "Review",
            "agent": "@lead",
            "instruction": "Review the board.",
            "schedule": {"kind": "every_hours", "n": 6},
        }
        created = scheduled_tasks.create_task(
            db, None, principal=ADMIN, slug="alpha", raw=raw, skills_dir=Path()
        )
        table = "scheduled_task_revisions"
    else:
        raw = {
            "name": "Review",
            "when": {"type": "created"},
            "actions": [{"type": "send_to", "agent": "@lead"}],
        }
        created = automations.create_automation(
            db, None, principal=ADMIN, slug="alpha", raw=raw, skills_dir=Path()
        )
        table = "automation_revisions"
    assert created["state"] == "draft"

    def delete() -> dict[str, object]:
        if kind == "task":
            return scheduled_tasks.delete_task(
                db, None, principal=ADMIN, slug="alpha", task_id=created["id"], version=1
            )
        return automations.delete_automation(
            db, None, principal=ADMIN, slug="alpha", automation_id=created["id"], version=1
        )

    with _fail_write(db, f"INSERT ON {table}"):
        delete()
    deleted = delete()
    assert deleted["deletedAt"] is not None
    first, last = db.query(f"SELECT * FROM {table} ORDER BY id")  # noqa: S608
    assert first["before_json"] is None and json.loads(first["after_json"]) == created
    assert (last["actor_id"], last["version"]) == ("ada", 2)
    assert json.loads(last["before_json"]) == created
    assert json.loads(last["after_json"]) == deleted
    _immutable(db, table)
