"""CL-498 S1: migration 087 REBUILDS `deliveries` (new pointers report_id, report_comment_id, scheduled_run_id; reasons report_comment and
scheduled). A database WITH a delivery of every existing kind keeps every row (same columns, same rowids), the indexes and the trigger
come back text for text, the six tables with a key to `deliveries` still name it, and the new CHECK takes the new kinds and refuses a
row with two pointers. In memory, the real runner."""

import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest

from crewhub_loops.db.migrate import MIGRATIONS_DIR, migrate
from owner_id import OWNER_ID

NOW = "2026-01-01T00:00:00.000Z"
TICKET_REASONS = (
    "new_ticket", "assigned", "comment", "mention", "quick_ask", "planned", "release", "stalled", "unblocked",
)  # fmt: skip
KEPT = "type IN ('index', 'trigger') AND tbl_name = 'deliveries' AND sql IS NOT NULL"


def _at_086() -> sqlite3.Connection:
    with tempfile.TemporaryDirectory() as tmp:
        old = Path(tmp)
        for path in MIGRATIONS_DIR.glob("*.sql"):
            if int(path.name.split("_")[0]) <= 86:
                shutil.copy(path, old / path.name)
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
        assert migrate(conn, old) == 86
        conn.row_factory = sqlite3.Row
        return conn


def _fill(conn: sqlite3.Connection) -> int:
    """One delivery of every kind that exists at 086 (nine ticket reasons, a chat message, a lane alert), each with its own event,
    and a comment, a notification and a ticket_watch row that point at deliveries."""
    ins = conn.execute
    ins(
        f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'N', ?)",
        (NOW,),
    )
    ins(
        "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('ag', 'agent', 'A', ?)",
        (NOW,),
    )
    ins("INSERT INTO agents (principal_id, herdr_session, role) VALUES ('ag', 's', 'lead')")
    ins(
        "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'p', 'P', 'P', 'ag', ?, ?)",
        (NOW, NOW),
    )
    ins(
        "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by, created_at, updated_at,"
        f" status_changed_at) VALUES ('tk_1', 'P-1', 'pr_1', 1, 'T', 'task', 'backlog', '{OWNER_ID}', ?, ?, ?)",
        (NOW, NOW, NOW),
    )
    ins(
        "INSERT INTO dm_threads (id, agent_id, created_at, last_message_at) VALUES ('th_1', 'ag', ?, ?)",
        (NOW, NOW),
    )
    ins(
        "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id, created_at)"
        f" VALUES ('dm_1', 'th_1', '{OWNER_ID}', '{{}}', 'hi', 'c1', ?)",
        (NOW,),
    )
    ins(
        "INSERT INTO lane_alerts (id, display_seq, host, session, name, pane, agent_session, episode_seq, kind, category, state,"
        " ticket_basis, evidence, opened_at) VALUES ('la_1', 1, 'h', 's', 'n', 'p', 'a', 1, 'blocked', 'c', 'open', 'none', '{}', ?)",
        (NOW,),
    )
    ins(
        f"INSERT INTO comments (id, ticket_id, author_id, body_json, created_at) VALUES ('cm_1', 'tk_1', '{OWNER_ID}', '{{}}', ?)",
        (NOW,),
    )
    kinds = [(r, "tk_1", None, None) for r in TICKET_REASONS] + [
        ("dm", None, "dm_1", None),
        ("lane", None, None, "la_1"),
    ]
    for n, (reason, ticket, dm, lane) in enumerate(kinds, start=1):
        ins(
            f"INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 't', '{OWNER_ID}', '{{}}')",
            (NOW,),
        )
        seq = ins("SELECT max(seq) FROM events").fetchone()[0]
        state = ("pending", "claimed", "forwarded", "uncertain", "unroutable", "obsolete")[n % 6]
        ins(
            "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, comment_id, reason, state, attempts, created_at,"
            " updated_at, dm_message_id, lane_alert_id) VALUES (?, ?, 'ag', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"dl_{n}",
                seq,
                ticket,
                "cm_1" if reason == "comment" else None,
                reason,
                state,
                n,
                NOW,
                NOW,
                dm,
                lane,
            ),
        )
    ins(
        "INSERT INTO notifications (id, delivery_id, recipient_id, code, created_at, dedupe_key) VALUES ('nt_1', 'dl_3', 'ag', 'c', ?, 'k')",
        (NOW,),
    )
    ins(
        "INSERT INTO ticket_watch (ticket_id, delivery_id, updated_at) VALUES ('tk_1', 'dl_8', ?)",
        (NOW,),
    )
    return len(kinds)


def test_the_rebuild_keeps_every_delivery_and_the_new_check_takes_the_new_kinds() -> None:
    conn = _at_086()
    count = _fill(conn)
    old_columns = [r[1] for r in conn.execute("PRAGMA table_info(deliveries)")]
    before = [tuple(r) for r in conn.execute("SELECT rowid, * FROM deliveries ORDER BY rowid")]
    kept_before = [
        tuple(r)
        for r in conn.execute(f"SELECT name, sql FROM sqlite_master WHERE {KEPT} ORDER BY name")
    ]
    assert count == 11 and len(before) == 11 and len(kept_before) >= 5

    assert migrate(conn) >= 87
    after = [
        tuple(r)
        for r in conn.execute(
            f"SELECT rowid, {', '.join(old_columns)} FROM deliveries ORDER BY rowid"
        )
    ]
    assert after == before  # every column, every rowid
    assert [
        tuple(r)
        for r in conn.execute(f"SELECT name, sql FROM sqlite_master WHERE {KEPT} ORDER BY name")
    ] == kept_before
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    for child in (
        "comments",
        "dm_messages",
        "lane_alerts",
        "milestone_handoff_tickets",
        "notifications",
        "ticket_watch",
    ):
        assert "deliveries" in {
            r["table"] for r in conn.execute(f"PRAGMA foreign_key_list({child})")
        }
    assert (
        conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE name LIKE 'deliveries_%'"
        ).fetchone()[0]
        == 0
    )

    # the new kinds
    conn.execute(
        "INSERT INTO reports (id, project_id, number, title, summary, author_id, created_at) VALUES ('rp_1', 'pr_1', 1, 'T', 'S', 'ag', ?)",
        (NOW,),
    )
    conn.execute(
        f"INSERT INTO report_comments (id, report_id, author_id, body_json, created_at) VALUES ('rc_1', 'rp_1', '{OWNER_ID}', '{{}}', ?)",
        (NOW,),
    )

    def delivery(n: int, reason: str, **pointers: str) -> None:
        conn.execute(
            f"INSERT INTO events (ts, type, actor_id, payload) VALUES (?, 't', '{OWNER_ID}', '{{}}')",
            (NOW,),
        )
        seq = conn.execute("SELECT max(seq) FROM events").fetchone()[0]
        columns = ", ".join(pointers)
        conn.execute(
            f"INSERT INTO deliveries (id, event_seq, recipient_id, reason, created_at, updated_at, {columns})"
            f" VALUES ('dn_{n}', ?, 'ag', ?, ?, ?, {', '.join('?' for _ in pointers)})",
            (seq, reason, NOW, NOW, *pointers.values()),
        )

    delivery(1, "report_comment", report_id="rp_1", report_comment_id="rc_1")
    delivery(2, "scheduled", scheduled_run_id="sr_none_yet")
    for n, (reason, pointers) in enumerate(
        (
            ("report_comment", {"report_id": "rp_1", "scheduled_run_id": "x"}),  # two pointers
            ("report_comment", {"scheduled_run_id": "x"}),  # reason without its pointer
            ("scheduled", {"report_id": "rp_1"}),
            ("comment", {"report_id": "rp_1"}),
            ("report_comment", {"report_comment_id": "rc_1"}),  # a sub-pointer alone
        ),
        start=3,
    ):
        with pytest.raises(sqlite3.IntegrityError):
            delivery(n, reason, **pointers)
    assert conn.execute("SELECT count(*) FROM deliveries").fetchone()[0] == count + 2


def test_a_revision_of_a_report_is_append_only() -> None:
    conn = _at_086()
    _fill(conn)
    migrate(conn)
    conn.execute(
        "INSERT INTO reports (id, project_id, number, title, summary, author_id, created_at) VALUES ('rp_1', 'pr_1', 1, 'T', 'S', 'ag', ?)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO report_revisions (report_id, version, actor_id, ts, title, summary) VALUES ('rp_1', 1, 'ag', ?, 'T', 'S')",
        (NOW,),
    )
    for sql in ("UPDATE report_revisions SET title = 'x'", "DELETE FROM report_revisions"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
