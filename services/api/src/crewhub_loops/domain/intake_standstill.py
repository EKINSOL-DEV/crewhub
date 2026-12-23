"""CL-856: the admins hear ONCE that Intake stands still, because this server keeps no record of
changes any more. Once for each stop, however many people try something; the record only comes back
with a start, so this memory lasts as long as the process."""

from crewhub_loops.api.state import AppState
from crewhub_loops.domain import intake_notices, write_journal
from crewhub_loops.domain.tx import verified_storage, write_tx
from crewhub_loops.plugins import intake_guard


class Standstill:
    def __init__(self, app: AppState) -> None:
        self._app, self._told = app, False

    def sweep(self) -> None:
        """Every few seconds. Nothing is read while the record is kept, or once they know."""
        state = write_journal.status()["state"]
        if self._told or state == "on" or intake_guard.ID not in verified_storage(self._app.db):
            return
        project = self._app.db.query_one(
            "SELECT p.id FROM projects p JOIN project_plugins s ON s.project_id = p.id"
            " WHERE s.plugin_id = ? AND s.enabled = 1 AND p.archived_at IS NULL"
            " ORDER BY p.name, p.id LIMIT 1",
            (intake_guard.ID,),
        )
        if project is None:  # Intake is on nowhere: nobody misses it, until it is
            return
        with write_tx(self._app.db, self._app.bus) as tx:
            intake_notices.stands_still(tx, str(project["id"]), failed=state == "failed")
        self._told = True
