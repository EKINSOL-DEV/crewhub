"""CL-692: the chat line after a confirmed delegated write ("did <action> on <target>, acting for <person>") prints the target cleaned
and goes through the chat's sanitizer; an ordinary target gives exactly the line of before. And no action that is person-only
(`NEVER_ACTIONS`) can get a delegated road: the decorator refuses it as the decorated function is defined. In memory."""

import importlib
import json
import pkgutil

import pytest

import crewhub_loops.domain
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import delegations
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso


@pytest.fixture
def db() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        for who, kind in (("ada", "user"), ("lead-a", "agent")):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
                (who, kind, who, now),
            )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('ada', 'admin', ?)", (now,)
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('lead-a', 's', 'lead')"
        )
        conn.execute(
            "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES ('th1', 'lead-a', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at)"
            " VALUES ('dm_1', 'th1', 'ada', '{}', 'please', 'c1', ?)",
            (now,),
        )
    return db


def line_for(db: Database, target: str) -> tuple[str, str]:
    grant = delegations.VerifiedDelegation("dg_1", "lead-a", "ada", "dm_1", "0" * 64, None)
    with db.write() as conn:
        delegations.system_line(Tx(conn), grant, "projects.archive", target)
    row = db.conn.execute(
        "SELECT body, body_text FROM dm_messages WHERE author_id = 'system' ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    return row["body"], row["body_text"]


def test_the_line_prints_the_target_cleaned_and_an_ordinary_one_as_before(db: Database) -> None:
    body, text = line_for(db, "alpha-web")
    assert text == "did projects.archive on alpha-web, acting for ada"
    assert body == json.dumps(
        {
            "v": 1,
            "profile": "ticket",
            "doc": {
                "type": "doc",
                "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
            },
        }
    ), "byte for byte the row of before"

    bad = "web\x9b31m\u202eevil\nline" + "x" * 500
    body, text = line_for(db, bad)
    stored = json.loads(body)["doc"]["content"][0]["content"][0]["text"]
    assert stored == text, "the document and body_text agree"
    assert all(c.isprintable() for c in text), ascii(text)
    assert text.startswith("did projects.archive on web?31m?evil?line") and text.endswith(
        "..., acting for ada"
    )
    assert len(text) == len("did projects.archive on , acting for ada") + 120 + 3


def test_a_person_only_action_cannot_be_delegated(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in pkgutil.iter_modules(
        crewhub_loops.domain.__path__
    ):  # every decorated function registers
        importlib.import_module(f"crewhub_loops.domain.{module.name}")
    registered = {w.action for w in delegations.DELEGATED_WRITES}
    assert len(registered) == 24 and not registered & delegations.NEVER_ACTIONS  # today's lists
    monkeypatch.setattr(
        delegations, "NEVER_ACTIONS", delegations.NEVER_ACTIONS | {"invented.action"}
    )
    with pytest.raises(RuntimeError) as refused:
        delegations.delegated_write("invented.action", "target")
    assert str(refused.value) == (
        "invented.action is a person-only action (NEVER_ACTIONS): it cannot be delegated"
    )
