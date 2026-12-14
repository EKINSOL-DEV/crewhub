"""CL-733: a lead-start request is never handed to a computer more than OPEN_TTL plus CLAIM_TTL after it was made, except a new
lead's first start (a request whose first-key door was never used); a host's read closes an older one as `expired`, and no request
claimed in time changes. In memory (`project_db`: the admin `ada`, the lead `leader`, the project `alpha` bound to the computer `hs_mac`)."""

import hashlib
import os
from datetime import timedelta
from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import lead_starts
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

HOST = "hs_mac"


@pytest.fixture
def db(project_db: Database) -> Database:
    now = now_iso()
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, 'mac', 1, ?)",  # CL-768: THE local host
            (HOST, now),
        )
        conn.execute(
            "INSERT INTO host_keys (fingerprint, host_id, digest, created_at)"
            " VALUES ('fp-mac', ?, 'digest-mac', ?)",
            (HOST, now),
        )
        conn.execute("UPDATE projects SET folders_host_id = ? WHERE id = 'pr_1'", (HOST,))
    return project_db


def _ago(minutes: float) -> str:
    return to_iso(utcnow() - timedelta(minutes=minutes))


def _request(
    db: Database,
    minutes: float,
    *,
    claimed: float | None = None,
    claimant: str = HOST,
    first_key: bool = False,
) -> str:
    """A request made `minutes` ago (claimed by `claimant` `claimed` minutes ago, when given)."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO lead_start_requests (id, agent_id, requested_by, requested_at, claimed_by,"
            " claimed_at, first_key_until) VALUES ('lsr_1', 'leader', 'ada', ?, ?, ?, ?)",
            (
                _ago(minutes),
                None if claimed is None else claimant,
                None if claimed is None else _ago(claimed),
                _ago(minutes - 10) if first_key else None,  # the wizard's door, long closed
            ),
        )
    return "lsr_1"


def _row(db: Database) -> Any:
    return db.conn.execute("SELECT * FROM lead_start_requests WHERE id = 'lsr_1'").fetchone()


def _handed(db: Database) -> list[str]:
    return [r["id"] for r in lead_starts.open_for_host(db, HOST)]


def test_a_request_older_than_open_ttl_is_expired_and_a_younger_one_is_claimed(
    db: Database,
) -> None:
    _request(db, 16)
    assert _handed(db) == []
    assert (_row(db)["answer"], _row(db)["claimed_by"]) == ("expired", None)
    with db.write() as conn:
        conn.execute("DELETE FROM lead_start_requests")
    _request(db, 14)
    assert _handed(db) == ["lsr_1"]
    assert (_row(db)["answer"], _row(db)["claimed_by"]) == (None, HOST)


def test_a_held_request_never_expires_while_held_and_an_old_one_expires_once_released(
    db: Database,
) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_starts (project_id, owner, repo, created_by, created_at)"
            " VALUES ('pr_1', 'o', 'r', 'ada', ?)",
            (now_iso(),),
        )
    _request(db, 30)
    assert _handed(db) == []
    assert _row(db)["answered_at"] is None, "held: waits on purpose, neither claimed nor expired"
    with db.write() as conn:
        conn.execute(
            "UPDATE project_starts SET state = 'cloned', word = 'cloned', branch_done = 'main',"
            " head = 'abcdef012345' WHERE project_id = 'pr_1'"
        )
    assert _handed(db) == []
    assert _row(db)["answer"] == "expired", (
        "released 30 minutes after the click: the owner clicks again"
    )


def test_a_dead_claim_on_an_old_request_expires_and_a_live_claim_is_kept(db: Database) -> None:
    _request(db, 20, claimed=12)  # claimed 12 minutes ago, never answered: the claim is dead
    assert _handed(db) == []
    assert _row(db)["answer"] == "expired"
    with db.write() as conn:
        conn.execute("DELETE FROM lead_start_requests")
    _request(db, 20, claimed=5)  # a start in progress is never cut
    assert _handed(db) == ["lsr_1"]
    assert _row(db)["answered_at"] is None


def test_a_new_leads_first_start_is_still_claimed_late_and_its_first_key_registers(
    db: Database,
) -> None:
    _request(db, 30, first_key=True)
    handed = lead_starts.open_for_host(db, HOST)
    assert [(r["id"], r["first_key"]) for r in handed] == [("lsr_1", True)], (
        "the door opens again from the claim"
    )
    digest = hashlib.sha256(os.urandom(32)).hexdigest()  # a made-up key's digest, never a real key
    fingerprint = lead_starts.register_first_key(db, None, HOST, "lsr_1", digest)
    assert fingerprint
    assert _row(db)["first_key_used_at"] is not None


def test_a_claim_left_by_another_recorded_host_is_never_handed_out_and_expires_once_stale(
    db: Database,
) -> None:
    """CL-768 (one device; it replaces the CL-733 rebinding case): a request claimed by ANOTHER recorded host before the
    deploy (no claim of a "folders computer" is released any more) is never handed to this install's computer while that
    claim is fresh, and an old request whose claim is stale expires at this computer's read."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO hosts (id, label, is_local, created_at) VALUES ('hs_a', 'a', 0, ?)",
            (now_iso(),),
        )
    _request(db, 20, claimed=6, claimant="hs_a")  # a fresh claim of the other host
    assert _handed(db) == []
    assert (_row(db)["answer"], _row(db)["claimed_by"]) == (None, "hs_a")
    with db.write() as conn:  # the other host's claim goes stale (older than CLAIM_TTL)
        conn.execute(
            "UPDATE lead_start_requests SET claimed_at = ? WHERE id = 'lsr_1'", (_ago(11),)
        )
    assert _handed(db) == []
    assert _row(db)["answer"] == "expired"


def test_a_wizard_request_whose_door_was_used_expires_like_any_other(db: Database) -> None:
    _request(db, 30, first_key=True)
    with db.write() as conn:
        conn.execute("UPDATE lead_start_requests SET first_key_used_at = ?", (_ago(25),))
    assert _handed(db) == []
    assert _row(db)["answer"] == "expired"
