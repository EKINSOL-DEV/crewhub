"""CL-506: no "message delivery is not running" notice before setup is done. In memory, the real service."""

from pathlib import Path

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import postman_state
from crewhub_loops.seed.config_loader import seed_all
from world_db import migrated

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"


def test_fresh_install_claims_nothing_until_setup_is_done() -> None:
    db = Database(":memory:")
    migrated(db)
    seed_all(db, GENERIC, lead_name="atlas", lead_session="s1")
    # a fresh install: the postman agent exists, setup has not run
    assert postman_state.state(db)["state"] == "unknown"
    # setup done (the lead step is no longer pending): a postman without a lane IS the notice
    with db.write() as w:
        w.execute("UPDATE onboarding_steps SET state = 'done' WHERE step = 'lead'")
    assert postman_state.state(db)["state"] == "no_lane"
