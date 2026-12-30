"""Only the six edit logs have the single-INSERT history classification."""

import inspect
import sys
from pathlib import Path

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    automations,
    body_revisions,
    project_type_store,
    reports,
    scheduled_tasks,
    ticket_template_store,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import check_write_inventory as inventory  # noqa: E402
import write_roads as roads  # noqa: E402


def test_history_rejects_replacement_and_indirect_writes(project_db: Database) -> None:
    writers = (
        body_revisions.keep,
        reports.keep,
        project_type_store._revision,
        ticket_template_store._revision,
        automations._revision,
        scheduled_tasks._revision,
    )
    modules = {f"domain/{fn.__module__.split('.')[-1]}": inspect.getsource(fn) for fn in writers}
    clean, _ = roads.fixture_scan(modules)
    with project_db.exclusive("check the in-memory history schema") as conn:
        assert inventory.check_edit_history(conn, clean, []) == []
        modules["domain/reports"] = modules["domain/reports"].replace(
            "INSERT INTO", "INSERT OR REPLACE INTO"
        )
        modules["domain/extra"] = (
            "def edit(tx): tx.execute('DELETE FROM main.ticket_body_revisions')"
        )
        changed, _ = roads.fixture_scan(modules)
        conn.execute(
            "CREATE TRIGGER copy AFTER INSERT ON reports BEGIN DELETE FROM automation_revisions; END"
        )
        conn.execute(
            "CREATE TRIGGER alter_live AFTER INSERT ON report_revisions"
            " BEGIN UPDATE reports SET title = 'Changed'; END"
        )
        sql = "UPDATE scheduled_task_revisions SET version = 1;"
        assert set(inventory.check_edit_history(conn, changed, [("extension.sql", sql)])) == {
            "ticket_body_revisions: unexpected history writer domain/extra.py::edit",
            "report_revisions: expected one append in domain/reports.py::keep",
            "automation_revisions: trigger write from reports",
            "automation_revisions: trigger write from report_revisions",
            "reports: trigger write from report_revisions",
            "scheduled_task_revisions: migration write in extension.sql",
        }
