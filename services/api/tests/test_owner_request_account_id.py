"""CL-308: `lead.new` and `lane.set` (owner requests, the Confirm card) can name the STANDARD claude account by number, and nothing ever shows or stores the string "None" for it."""

import json

import pytest

from conftest import TEST_HOME as HOME
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.owner_requests import LaneSetPayload, LeadNewPayload
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import owner_requests as requests
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from world_db import migrated

LANE = dict(session="s", kind="claude", model="opus", cwd=f"{HOME}/proj")


def test_an_owner_request_can_name_the_standard_account_and_never_shows_the_string_none() -> None:
    db = Database(":memory:")
    migrated(db)
    with db.write() as w:
        w.execute(  # migration 024 seeds account 2 under one machine's home; this test judges folders against its own
            "UPDATE claude_accounts SET config_dir = ? WHERE id = 2", (f"{HOME}/.claude-acme",)
        )
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'n', ?), ('boing', 'agent', 'b', ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('boing', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)", (now,)
        )
        tx = Tx(conn)
        lane = dict(name="boing", pane="p1", **LANE)

        # lane.set by number: the standard account has no folder, the card says so in words
        expect_card = requests._lane_set_prepare(tx, LaneSetPayload(account_id=1, **lane))
        target, expect, card = expect_card
        assert expect["account"] == {"id": 1, "configDir": None}
        assert card["after"]["account"] == requests.STANDARD_ACCOUNT
        names = [f["name"] for f in card["fields"]]
        assert len(names) == len(set(names))  # every field once (`account` was written twice)
        assert "None" not in json.dumps(card) and "None" not in json.dumps(expect)
        request = {
            "payload": LaneSetPayload(account_id=1, **lane).model_dump_json(),
            "expect": json.dumps({**expect}),
            "target": target,
        }
        assert (
            requests._account_changed(tx, expect) is False
        )  # the stale check does not compare "None" with a folder
        written = requests._lane_set_run(tx, request, OWNER_ID)
        stored = conn.execute(
            "SELECT desired_account FROM agent_lanes WHERE agent_id = 'boing'"
        ).fetchone()
        assert stored[0] == 1 and written["agent"] == "boing"
        # ... and the lane read back for the next card says it in words, not "None"
        again = requests._lane_set_prepare(tx, LaneSetPayload(account_id=2, **lane))
        assert again[2]["before"]["account"] == requests.STANDARD_ACCOUNT
        assert (
            again[2]["after"]["account"] == f"{HOME}/.claude-acme"
            and again[1]["account"]["id"] == 2
        )

        # lead.new by number
        new = dict(name="fresh", **LANE)
        digest = "a" * 64
        _name, new_expect, new_card = requests._lead_new_prepare(
            tx, LeadNewPayload(account_id=1, key_digest=digest, **new)
        )
        assert new_expect["account"] == {"id": 1, "configDir": None}
        assert new_card["after"]["account"] == requests.STANDARD_ACCOUNT
        assert "None" not in json.dumps(new_card)

        # the folder road is as before, and the rules are the PUT's
        by_dir = requests._resolve_account(tx, "claude", ".claude-acme")
        assert by_dir == {"id": 2, "configDir": f"{HOME}/.claude-acme"}
        assert (
            requests._resolve_account(tx, "codex", None) is None
        )  # another program has no account
        with (
            pytest.raises(ApiError) as bare
        ):  # CL-388: no account for a claude lane is refused when the card is made, not after the approval
            requests._resolve_account(tx, "claude", None)
        assert bare.value.status == 409 and "a claude lane needs an account" in bare.value.message
        for selector, number, kind, code in (
            (".claude-acme", 1, "claude", "validation_error"),  # not together
            (None, 99, "claude", "conflict"),  # no such number
            (None, 1, "codex", "conflict"),  # only a claude lane has an account
        ):
            with pytest.raises(ApiError) as refused:
                requests._resolve_account(tx, kind, selector, number)
            assert refused.value.code == code
        with pytest.raises(ApiError) as unknown:
            requests._resolve_account(tx, "claude", None, 99)
        assert "no claude account with that number" in unknown.value.message
