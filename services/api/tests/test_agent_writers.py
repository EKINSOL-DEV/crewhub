"""The writers of agents: each write names its own row and columns. In memory."""

import asyncio
import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import pytest

from crewhub_loops.auth.agents import AgentIdentity, AgentKeys
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.contracts.lanes import LaneObservations
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import write_journal
from crewhub_loops.domain.agent_admin import patch_agent, set_agent_flag, set_lead
from crewhub_loops.domain.agents import write_lane_in_tx
from crewhub_loops.domain.lanes import ingest
from crewhub_loops.domain.setup_lead import choose_lead
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.seed import config_loader as seed
from crewhub_loops.uploads.entity_images import remove_image, set_image
from crewhub_loops.uploads.intake import Received
from crewhub_loops.uploads.service import UploadService
from owner_id import OWNER_ID
from test_account_writers import OWNER, new_agent, removed_agent
from test_entity_images import FakeWorker
from test_park_kept_every_writer import world
from test_setup_lead import GENERIC
from test_setup_lead import owner as add_owner
from world_db import migrated


def waiting_for_a_lead() -> Database:
    db = Database(":memory:")
    migrated(db)
    seed.seed_all(db, GENERIC)
    add_owner(db)
    return db


def revision(db: Database, name: str) -> int:
    row = db.query_one("SELECT revision FROM agents WHERE principal_id = ?", (name,))
    assert row is not None
    return int(row["revision"])


def patched(db: Database, **changes: object) -> None:
    patch_agent(
        db, None, actor_id="nick", owner_user_id="nick", name="lead",
        revision=revision(db, "lead"), changes=changes, authorization=OWNER,
    )  # fmt: skip


def lead_moves_on(db: Database) -> None:
    for name in ("lead", "lead2"):
        set_lead(db, None, OWNER, "nick", name=name, revision=revision(db, name))


def coordinator_moves_on(db: Database) -> None:
    for name in ("lead", "lead2"):
        flagged(db, name, "is_coordinator")


def flagged(
    db: Database, name: str, flag: Literal["is_coordinator", "is_operator", "protected"]
) -> None:
    set_agent_flag(
        db, None, OWNER, "nick", name=name, revision=revision(db, name), flag=flag, value=True
    )


def pictured(db: Database, folder: Path) -> None:
    data = b"\x89PNG\r\n\x1a\n" + b"x" * 100
    file = folder / "in"
    file.write_bytes(data)
    service = UploadService(db, folder, worker=FakeWorker(), janitor=False)  # type: ignore[arg-type]
    received = Received(file, len(data), hashlib.sha256(data).hexdigest(), "a.png")
    asyncio.run(set_image(service, OWNER, "nick", "agent", "lead", received))
    assert remove_image(service, OWNER, "nick", "agent", "lead")


def seeded(db: Database) -> None:
    with write_tx(db) as tx:
        seed.insert_agent(
            tx, seed.AgentSeed(name="filed", session="s", role="lead"), "t", action=IDENTITY
        )


def with_a_lane(db: Database, session: str) -> None:
    """The callers let only the agent's own session through; here the proof is tried on another one,
    so that the trigger of the lane writes the agent."""
    with write_tx(db) as tx:
        tx.execute(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', 't')"
        )
        write_lane_in_tx(
            tx, actor_id="nick", name="lead", agent={"herdr_session": session}, session=session,
            pane=None, kind="codex", model="m", effort=None, cwd="/w", account_dir=None, where=None,
        )  # fmt: skip


def new_lane(db: Database) -> None:
    with_a_lane(db, "other")
    assert session_of(db) == "other"


def changed_lane(db: Database) -> None:
    with_a_lane(db, "s")
    write_journal.reset_process_state()
    with_a_lane(db, "other")
    assert session_of(db) == "other"


def session_with_a_lane(db: Database) -> None:
    with_a_lane(db, "s")
    write_journal.reset_process_state()
    patched(db, herdr_session="other")
    assert session_of(db) == "other"


def session_of(db: Database) -> str:
    row = db.query_one("SELECT herdr_session FROM agents WHERE principal_id = 'lead'")
    assert row is not None
    return str(row["herdr_session"])


BATCH = {
    "host": "h",
    "sweepAt": "2026-01-01T00:00:00.000Z",
    "sweepMs": 1,
    "sessions": [],
    "lanes": [],
}
# the road, and how many rows of `agents` it writes: every one named by its scope
ROADS: dict[str, tuple[Callable[[Database, Path], object], dict[str, int]]] = {
    "a new agent": (lambda db, _: new_agent(db), {"insert": 1}),
    "the seed": (lambda db, _: seeded(db), {"insert": 1}),
    "a removed agent": (lambda db, _: removed_agent(db), {"delete": 1}),
    "a new name": (lambda db, _: patched(db, display_name="New"), {"update": 1}),
    "another session": (lambda db, _: patched(db, herdr_session="other"), {"update": 2}),
    "another session, with a lane": (lambda db, _: session_with_a_lane(db), {"update": 3}),
    "a new lane": (lambda db, _: new_lane(db), {"update": 1}),
    "a changed lane": (lambda db, _: changed_lane(db), {"update": 1}),
    "switched off": (lambda db, _: patched(db, disabled=True), {"update": 2}),
    "switched off on the host": (
        lambda db, _: AgentKeys(db).update_agent("lead", disabled=True, herdr_session="x"),
        {"update": 2},
    ),
    "the last use of a key": (
        lambda db, _: AgentKeys(db).touch(AgentIdentity("lead", "L", "lead", False, "fp")),
        {"update": 1},
    ),
    "the installation lead": (lambda db, _: lead_moves_on(db), {"update": 3}),
    "the coordinator": (lambda db, _: coordinator_moves_on(db), {"update": 3}),
    "an operator": (lambda db, _: flagged(db, "lead", "is_operator"), {"update": 1}),
    "a protected agent": (lambda db, _: flagged(db, "lead", "protected"), {"update": 1}),
    "the host of an agent": (
        lambda db, _: ingest(
            db, None, "lead", LaneObservations.model_validate(BATCH), owner_user_id="nick"
        ),
        {"update": 1},
    ),
    "a picture": (pictured, {"update": 2}),
}


def agent_rows() -> dict[tuple[str, str, str], int]:
    return {k: n for k, n in write_journal.counts().items() if k[0] == "agents"}


@pytest.mark.parametrize("road", ROADS)
def test_each_write_of_an_agent_names_its_row_and_columns(road: str, tmp_path: Path) -> None:
    db, _ = world()
    write, expected = ROADS[road]
    write_journal.reset_process_state()
    write(db, tmp_path)
    assert agent_rows() == {("agents", op, "covered"): n for op, n in expected.items()}


def test_the_agents_that_wait_for_the_named_assistant_follow_it() -> None:
    db = waiting_for_a_lead()
    before = {r[0]: r[1] for r in db.query("SELECT principal_id, herdr_session FROM agents")}
    write_journal.reset_process_state()
    done = choose_lead(
        db, None, actor_id=OWNER_ID, owner_user_id=OWNER_ID, name="web-lead", session="work",
        config_dir=GENERIC,
    )  # fmt: skip
    after = {r[0]: r[1] for r in db.query("SELECT principal_id, herdr_session FROM agents")}
    moved = [name for name in before if before[name] != after[name]]
    assert moved and done["agentsMoved"] == len(moved) and {after[n] for n in moved} == {"work"}
    counts = agent_rows()
    assert counts == {
        ("agents", "insert", "covered"): 1,
        ("agents", "update", "covered"): len(moved),
    }
