"""CL-232: the chat limit per author, thread and hour is the owner's setting (`dm_per_hour`). In memory, through the gate the send uses: below the limit a send fits; at it the 429 names the limit and says in
`Retry-After` and in its detail how long until the oldest message of the window leaves it, with no clock time; a setting without a number is refused."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain.dm import _hourly_limit
from crewhub_loops.domain.features import set_global_feature
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import iso_after, now_iso
from owner_id import OWNER_ID


@pytest.fixture(scope="module")
def db() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for who, kind in ((OWNER_ID, "user"), ("lead", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (who, kind, who, now),
            )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lead', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES ('th_1', 'lead', ?, ?)",
            (now, now),
        )
        for n in range(10):  # ten messages of the owner, the oldest 50 minutes ago
            at = iso_after(-3000 + n * 60)
            conn.execute(
                f"INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at) VALUES (?, 'th_1', '{OWNER_ID}', '{{}}', 'x', ?, ?)",
                (f"dm_{n}", f"c{n}", at),
            )
    return db


def test_the_hourly_limit_is_the_owners_setting_and_the_refusal_says_the_wait(db: Database) -> None:
    with db.write() as conn:
        tx = Tx(conn)
        _hourly_limit(tx, "th_1", OWNER_ID)  # the default is 120: ten fit
        _hourly_limit(tx, "th_1", "lead")  # the count is per author

    set_global_feature(
        db, None, "dm_per_hour", 10, revision=0, actor_id=OWNER_ID, owner_user_id=OWNER_ID
    )
    with db.write() as conn, pytest.raises(ApiError) as refused:
        _hourly_limit(Tx(conn), "th_1", OWNER_ID)
    error = refused.value
    assert (
        error.status == 429
        and error.message == "Chat limit reached: 10 messages an hour in this thread"
    )
    wait = error.detail["retryAfterSeconds"]
    assert (
        error.detail["limit"] == 10
        and 550 <= wait <= 650
        and error.headers == {"Retry-After": str(wait)}
    )  # the oldest left 50 minutes in: about 10 minutes

    with pytest.raises(ApiError) as bad:
        set_global_feature(
            db, None, "dm_per_hour", None, revision=1, actor_id=OWNER_ID, owner_user_id=OWNER_ID
        )
    assert bad.value.status == 422 or bad.value.code == "validation_error"
