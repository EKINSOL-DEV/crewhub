"""CL-233 2c, the ONE test (the lead's word): an open lead-start request is returned, not doubled, and only the host that claimed it can answer, with a fixed word."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import lead_starts as ls
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID


def world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for pid, kind in ((OWNER_ID, "user"), ("boing", "agent"), ("worker", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, kind, pid, now),
            )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 's', 'lead'), ('worker', 's', 'router')"
        )
        # CL-768 (one device): A is THE local host (the install's computer, with a live key); B is another recorded host
        for host, local in (("hs_AAAAAAAAAAAA", 1), ("hs_BBBBBBBBBBBB", 0)):
            conn.execute(
                "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, ?, ?, ?)",
                (host, host, local, now),
            )
            conn.execute(
                "INSERT INTO host_keys (fingerprint, host_id, digest, created_at) VALUES (?, ?, ?, ?)",
                (f"fp{host[-4:]}", host, host[-4:].lower() * 16, now),
            )
    return db


def test_an_open_request_is_not_doubled_and_only_its_claiming_host_answers_with_a_fixed_word() -> (
    None
):
    db = world()
    first = ls.request_start(db, "boing", OWNER_ID)
    assert ls.request_start(db, "boing", OWNER_ID)["id"] == first["id"]  # returned, not doubled
    with pytest.raises(ApiError):  # only an enabled LEAD can be asked
        ls.request_start(db, "worker", OWNER_ID)
    a, b = "hs_AAAAAAAAAAAA", "hs_BBBBBBBBBBBB"
    assert [r["id"] for r in ls.open_for_host(db, a)] == [first["id"]]  # reading claims it
    assert ls.open_for_host(db, b) == []  # another host sees nothing of it
    with pytest.raises(ApiError):
        ls.answer(db, None, b, first["id"], "ok")  # not its claim
    with pytest.raises(ApiError):
        ls.answer(db, None, a, first["id"], "it went fine, here is the log: ...")  # never free text
    ls.answer(db, None, a, first["id"], "no_key")
    ls.answer(db, None, a, first["id"], "no_key")  # a retry of the same word is fine
    with pytest.raises(ApiError):
        ls.answer(db, None, a, first["id"], "ok")  # another word for an answered request is not
    assert ls.last_request(db, "boing")["answer"] == "no_key"
    assert (
        ls.request_start(db, "boing", OWNER_ID)["id"] != first["id"]
    )  # answered: a new one may be asked


def test_an_ok_answer_with_a_pane_updates_that_leads_lane_pane_and_nothing_else_and_no_lane_is_an_answer() -> (
    None
):
    db = world()
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)", (now,)
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd, desired_model, desired_effort, lifecycle, sort)"
            " VALUES ('la_boing', 'boing', 's', 'boing', 'codex', 'w1:p1', 'w1', '/home/x', 'gpt-5', 'medium', 'fixed', 1)"
        )
    before = dict(db.query_one("SELECT * FROM agent_lanes WHERE id = 'la_boing'"))
    host = "hs_AAAAAAAAAAAA"
    first = ls.request_start(db, "boing", OWNER_ID)
    ls.open_for_host(db, host)
    with pytest.raises(ApiError):
        ls.answer(db, None, host, first["id"], "no_key", "w9:p2")  # a pane comes with ok only
    with pytest.raises(ApiError):
        ls.answer(
            db, None, host, first["id"], "ok", "w9:p2; rm -rf /"
        )  # a pane id, nothing a shell could read
    ls.answer(db, None, host, first["id"], "ok", "w9:p2")
    after = dict(db.query_one("SELECT * FROM agent_lanes WHERE id = 'la_boing'"))
    assert (
        after["pane"] == "w9:p2"
        and after["workspace"] == "w9"
        and after["revision"] == before["revision"] + 1
    )
    assert {
        k: v for k, v in after.items() if k not in ("pane", "workspace", "revision", "host_id")
    } == {k: v for k, v in before.items() if k not in ("pane", "workspace", "revision", "host_id")}
    audit = db.query_one(
        "SELECT actor_id, action, evidence FROM audit_entries ORDER BY id DESC LIMIT 1"
    )
    assert (audit["actor_id"], audit["action"]) == (
        OWNER_ID,
        "lanes.upsert",
    ) and '"host_id"' in audit["evidence"]
    second = ls.request_start(
        db, "boing", OWNER_ID
    )  # no_lane is an answer; a lead without a lane row is left alone by a pane
    ls.open_for_host(db, host)
    ls.answer(db, None, host, second["id"], "no_lane")
    assert ls.last_request(db, "boing")["answer"] == "no_lane"


# -- CL-421: the host registers the FIRST key of a lead the owner's wizard click made ----------------------------------------------------------------------------------------------------------
A, B = "hs_AAAAAAAAAAAA", "hs_BBBBBBBBBBBB"
DIGEST = "a" * 64


def wizard_request(
    db: Database, claim: str | None = A, agent: str = "boing", door: bool = True
) -> str:
    """A request the wizard made (the door open when `door`), claimed by `claim`."""
    with db.write() as conn:
        made = ls.open_request(conn, agent, OWNER_ID, first_key=door)
    if claim is not None:
        ls.open_for_host(db, claim)
    return made["id"]


def refused(db: Database, request: str, host: str = A, digest: str = DIGEST) -> ApiError:
    with pytest.raises(ApiError) as caught:
        ls.register_first_key(db, None, host, request, digest)
    return caught.value


def keys(db: Database) -> int:
    return int(db.query_one("SELECT COUNT(*) AS n FROM agent_keys")["n"])


def test_the_host_that_claimed_a_wizard_request_registers_a_first_key_once_and_a_second_try_is_409() -> (
    None
):
    db = world()
    request = wizard_request(db)
    assert [r["first_key"] for r in ls.open_for_host(db, A)] == [
        True
    ]  # the host is told the door is open
    fingerprint = ls.register_first_key(db, None, A, request, DIGEST)
    assert keys(db) == 1 and fingerprint
    assert db.query_one("SELECT scope FROM agent_keys WHERE agent_id = 'boing'")["scope"] == "agent"
    again = refused(db, request)  # every second try
    assert again.status == 409 and keys(db) == 1
    assert [r["first_key"] for r in ls.open_for_host(db, A)] == [False]
    audit = db.query_one("SELECT * FROM audit_entries WHERE action = 'lead.first_key_by_host'")
    assert audit is not None and DIGEST not in audit["evidence"]  # ids and a fingerprint only
    # the actor must be a principal (a host is none): the owner whose click made the request;
    # the authenticated host is named in the transition and the evidence
    assert audit["actor_id"] == OWNER_ID and A in audit["transition"] and A in audit["evidence"]


def test_refusal_1_another_host_or_no_claim_cannot_register_the_first_key() -> None:
    db = world()
    unclaimed = wizard_request(db, claim=None)  # nobody has read it yet: no claim
    assert refused(db, unclaimed, host=A).status == 404
    ls.open_for_host(db, A)  # now A holds the claim
    assert refused(db, unclaimed, host=B).status == 404  # not its claim
    assert refused(db, "ls_nosuchrequest").status == 404 and keys(db) == 0


def test_refusal_2_an_answered_request_cannot_register_a_first_key() -> None:
    db = world()
    request = wizard_request(db)
    ls.answer(db, None, A, request, "no_key")
    assert refused(db, request).status == 409 and keys(db) == 0


def test_refusal_3_a_request_without_the_wizards_door_or_past_its_ten_minutes_cannot() -> None:
    db = world()
    plain = wizard_request(db, door=False)  # the owner's ordinary "Start again": no door at all
    assert refused(db, plain).status == 403
    ls.answer(db, None, A, plain, "no_key")
    request = wizard_request(db)
    with db.write() as conn:  # the ten minutes are over
        conn.execute(
            "UPDATE lead_start_requests SET first_key_until = '2000-01-01T00:00:00Z' WHERE id = ?",
            (request,),
        )
    assert refused(db, request).status == 403 and keys(db) == 0
    assert [r["first_key"] for r in ls.open_for_host(db, A)] == [False]


def test_refusal_4_a_door_that_was_used_cannot_be_used_again_even_with_another_digest() -> None:
    db = world()
    request = wizard_request(db)
    ls.register_first_key(db, None, A, request, DIGEST)
    assert refused(db, request, digest="b" * 64).status == 409 and keys(db) == 1
    with db.write() as conn:  # and also AFTER the ten minutes: still 409, not 403
        conn.execute(
            "UPDATE lead_start_requests SET first_key_until = '2000-01-01T00:00:00Z' WHERE id = ?",
            (request,),
        )
    assert refused(db, request).status == 409 and keys(db) == 1


def test_refusal_5_a_lead_that_has_or_had_a_key_gets_no_first_key_read_from_the_database() -> None:
    db = world()
    with (
        db.write() as conn
    ):  # a key that was REVOKED on purpose still counts: only the owner replaces it
        conn.execute(
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope, revoked_at)"
            " VALUES ('fp-old', 'boing', ?, '2026-01-01T00:00:00Z', 'agent', '2026-01-02T00:00:00Z')",
            ("c" * 64,),
        )
    request = wizard_request(db)
    assert refused(db, request).status == 409 and keys(db) == 1
    assert (
        db.query_one("SELECT first_key_used_at FROM lead_start_requests WHERE id = ?", (request,))[
            "first_key_used_at"
        ]
        is None
    )
