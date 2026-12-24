"""CL-853: the recorder sees an agent's write, and the running package does not know it."""

from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import agent_table_recorder as recorder
import crewhub_loops
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.settings import Settings
from repo_files import files_in

AGENT = Principal("leader", "agent", "", "key", agent_role="lead")
PERSON = Principal("ada", "user", "", "session", role="admin")
LOGIN = Principal("terminal", "pairing", "", "key", bound_user="ada")


@pytest.mark.parametrize(
    ("caller", "table", "seen"),
    [
        (AGENT, "dm_reads", 1),
        (LOGIN, "dm_reads", 1),
        (PERSON, "dm_reads", 0),
        (AGENT, "dm_threads", 0),
    ],
)
def test_only_an_agents_write_of_a_named_table_is_seen(
    project_db: Database, caller: Principal, table: str, seen: int
) -> None:
    app = FastAPI()
    app.state.chl = AppState(Settings.model_construct(), project_db, Bus())
    app.dependency_overrides[current_principal] = lambda: caller

    @app.post("/x", dependencies=[Depends(current_principal)])
    def write() -> None:
        with project_db.write() as conn:
            conn.execute(f"DELETE FROM {table}")  # noqa: S608
            conn.execute("SELECT 'DELETE FROM dm_reads'")

    assert TestClient(app).post("/x").status_code == 200
    found = recorder.take()
    assert len(found) == seen and all("POST /x: an agent wrote dm_reads" in f for f in found)


def test_every_way_to_begin_a_write_is_read() -> None:
    for write in (
        "INSERT INTO dm_reads VALUES ('a')",
        "INSERT OR IGNORE INTO dm_reads VALUES ('a')",
        "REPLACE INTO dm_reads VALUES ('a')",
        "UPDATE dm_reads SET a = 'b'",
        "UPDATE OR IGNORE main.dm_reads SET a = 'b'",
        'DELETE FROM "dm_reads"',
        "delete from DM_READS",
        " DELETE FROM dm_reads",
        "/* why */ DELETE FROM dm_reads",
        "-- DELETE FROM dm_reads",  # how SQLite reports the work of a trigger
        "WITH old AS (SELECT 1) DELETE FROM dm_reads",
    ):
        assert recorder._written(write) == "dm_reads", write
    for other in (
        "SELECT 'DELETE FROM dm_reads'",
        "INSERT INTO comments VALUES ('DELETE FROM dm_reads')",
        "UPDATE dm_reads_old SET a = 'b'",
        "INSERT INTO dm_threads SELECT * FROM dm_reads",
        " INSERT INTO comments VALUES ('it''s DELETE FROM dm_reads')",
    ):
        assert recorder._written(other) is None, other


def test_the_package_that_runs_has_no_recorder_and_no_switch_for_one() -> None:
    package = Path(crewhub_loops.__file__).parent
    source = "".join(p.read_text(encoding="utf-8") for p in files_in(package))
    assert "agent_table" not in source and "set_trace_callback" not in source
    assert len(recorder.TABLES) == 24
