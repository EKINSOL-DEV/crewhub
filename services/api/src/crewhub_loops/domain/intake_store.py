"""Private, dormant Intake storage. There is deliberately no route or enable switch.

The host checks eligibility, identity and workflow decisions before calling these
functions in the same transaction. The journal stores project and row IDs and the
event kind. Request bodies, comments and assessment details stay in plugin storage, and what
somebody wrote stands in a table beside the history, where it can be erased (`intake_erase`).
"""

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Final, Literal, get_args

from crewhub_loops.domain import intake_mark
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.projects import require_active_project
from crewhub_loops.domain.tx import Tx
from crewhub_loops.domain.write_journal import Entry, authorize
from crewhub_loops.plugins import intake_guard
from crewhub_loops.timeutil import now_iso

_ACTIONS = {
    "submit": "intake.submit",
    "reply": "intake.reply",
    "assess": "intake.classify",
    "correct": "intake.reclassify",
    "confirm_correction": "intake.sensitive_review",
    "ask": "intake.ask",
    "escalate": "intake.escalate",
    "sensitive_review": "intake.sensitive_review",  # the second person says no, with a reason
    "accept": "intake.admit",
    "decline": "intake.decline",
    "withdraw": "intake.reply",
    "retract": "intake.reclassify",
    "publish_policy": "intake.policy_publish",
    "publish_prompt": "intake.policy_publish",
}
# The ways a request ends. The one list: a reader with a list of its own would show a request that
# ended in another way as open (`tests/test_intake_endings.py`).
type Ending = Literal["accept", "decline", "withdraw"]
ENDINGS: Final = get_args(Ending.__value__)
ENDINGS_SQL: Final = "(" + ",".join(f"'{kind}'" for kind in ENDINGS) + ")"
# What somebody wrote, per kind of event: it stands in `p_intake_texts`, never in the history, so it
# can be erased. `evidence` holds the literal quotes of a lead. Every other string is the server's.
TEXTS: Final[dict[str, dict[str, str]]] = {
    "submit": {"title": "title", "body": "body"},
    "reply": {"body": "body"},
    "ask": {"body": "body"},
    "assess": {"evidence": "quotes"},
    "correct": {"reason": "reason"},
    "sensitive_review": {"reason": "reason"},
    "decline": {"reason": "reason"},
}
_PUBLICATIONS = {"publish_policy": "@policy", "publish_prompt": "@prompt"}


class UnavailableError(RuntimeError):
    """Do not append while private storage or its journal protections are incomplete."""


class ConflictError(ValueError):
    """The stream changed or a reservation already exists."""


@dataclass(frozen=True)
class StoredEvent:
    revision: int
    kind: str
    actor_id: str
    payload: dict[str, object]
    created_at: str
    erased: bool = False  # its words are gone: they read as ""


def _check(tx: Tx, project_id: str) -> None:
    require_active_project(tx, project_id)
    if (
        intake_guard.ID not in tx.verified_plugin_storage
        or not tx.write_journal_on
        or intake_guard.removed(tx)
        or not intake_guard.intact(tx)
    ):
        raise UnavailableError("Intake storage is unavailable")
    covered = tx.query_one(
        "SELECT count(*) AS n FROM temp.sqlite_schema WHERE type = 'trigger'"
        " AND name IN ('wj_p_intake_history_i', 'wj_p_intake_requests_i', 'wj_p_intake_texts_i')"
    )
    if covered is None or covered["n"] != 3:
        raise UnavailableError("Intake journal is unavailable")


def reserved_number(reader: Reader, project_id: str, request_id: str) -> int | None:
    row = reader.query_one(
        "SELECT number FROM p_intake_requests WHERE project_id = ? AND request_id = ?",
        (project_id, request_id),
    )
    return None if row is None else int(row["number"])


def key_of(reader: Reader, project_id: str, request_id: str) -> str:
    row = reader.query_one("SELECT key FROM projects WHERE id = ?", (project_id,))
    number = reserved_number(reader, project_id, request_id)
    if row is None or number is None:
        raise UnavailableError("Missing Intake reservation")
    return f"{row['key']}-{number}"


def history(
    reader: Reader, project_id: str, stream_id: str, *, through: int | None = None
) -> tuple[StoredEvent, ...]:
    rows = reader.query(
        "SELECT revision, kind, actor_id, payload, created_at FROM p_intake_history"
        " WHERE project_id = ? AND stream_id = ? AND (? IS NULL OR revision <= ?)"
        " ORDER BY revision",
        (project_id, stream_id, through, through),
    )
    words: dict[int, dict[str, str]] = {}
    gone = erased_through(reader, project_id, stream_id)
    for t in reader.query(
        "SELECT revision, field, text FROM p_intake_texts WHERE project_id = ? AND request_id = ?",
        (project_id, stream_id),
    ):
        words.setdefault(t["revision"], {})[t["field"]] = t["text"]
    return tuple(_event(r, words.get(r["revision"], {}), r["revision"] <= gone) for r in rows)


def _event(row: sqlite3.Row, words: dict[str, str], erased: bool) -> StoredEvent:
    """Words that are not there and were not erased are left out: the reader finds the request
    damaged."""
    payload = json.loads(row["payload"])
    for name, field in TEXTS.get(row["kind"], {}).items():
        if erased:
            payload[name] = {} if field == "quotes" else ""
        elif field in words:
            payload[name] = json.loads(words[field]) if field == "quotes" else words[field]
    return StoredEvent(
        row["revision"], row["kind"], row["actor_id"], payload, row["created_at"], erased
    )


def last_revision(reader: Reader, project_id: str, request_id: str) -> int:
    """The number of the last message, 0 for no request. It reads no content, so also when the
    history itself cannot be read."""
    if request_id.startswith("@"):  # the settings of the project have a history too
        return 0
    row = reader.query_one(
        "SELECT max(revision) AS n FROM p_intake_history WHERE project_id = ? AND stream_id = ?"
        " AND typeof(revision) = 'integer'",  # a damaged number is none
        (project_id, request_id),
    )
    return int(row["n"] or 0) if row else 0


def erased_through(reader: Reader, project_id: str, request_id: str) -> int:
    """The last message whose words were erased, 0 for none."""
    row = reader.query_one(
        "SELECT max(through) AS n FROM p_intake_removals"
        " WHERE project_id = ? AND request_id = ? AND what = 'text'",
        (project_id, request_id),
    )
    return int(row["n"] or 0) if row else 0


def _record(
    tx: Tx,
    project_id: str,
    stream_id: str,
    revision: int,
    kind: str,
    actor_id: str,
    payload: dict[str, object],
) -> None:
    if not actor_id or not isinstance(payload, dict):
        raise ValueError("An Intake event requires an actor and an object")
    kept, words = dict(payload), []
    for name, field in TEXTS.get(kind, {}).items():
        if name in kept:
            said = kept.pop(name)
            if field == "quotes":
                said = json.dumps(said, allow_nan=False, separators=(",", ":"))
            if not isinstance(said, str):
                raise ValueError("Invalid Intake text")
            words.append((field, said))
    if words and tx.query_one("PRAGMA secure_delete")[0] != 1:  # type: ignore[index]
        raise UnavailableError("This connection would leave copies of a text behind")
    body = json.dumps(kept, allow_nan=False, separators=(",", ":"))
    event_id = uuid.uuid4().hex
    action = "intake.requester_view" if stream_id == "@visibility" else _ACTIONS[kind]
    entry = Entry("p_intake_history", "insert", project_id, event_id, value=kind, actions=(action,))
    with authorize(tx, (action,), (entry,)):
        tx.execute(
            "INSERT INTO p_intake_history"
            " (project_id, event_id, stream_id, revision, kind, actor_id, payload, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, event_id, stream_id, revision, kind, actor_id, body, now_iso()),
        )
    for field, said in words:
        entry = Entry("p_intake_texts", "insert", stream_id, actions=(action,))
        with authorize(tx, (action,), (entry,)):
            tx.execute(
                "INSERT INTO p_intake_texts (project_id, request_id, revision, field, text)"
                " VALUES (?, ?, ?, ?, ?)",
                (project_id, stream_id, revision, field, said),
            )
    if stream_id == "@visibility":  # a copy from before this choice is an older one too
        intake_mark.closing(tx)
    # A failed scope may turn off the diagnostic journal during a write. Intake
    # requires it, so let the caller's savepoint roll the whole event back.
    if not tx.write_journal_on:
        raise UnavailableError("Intake journal is unavailable")


def submit(
    tx: Tx, project_id: str, request_id: str, actor_id: str, payload: dict[str, object]
) -> int:
    """Reserve one real ticket number atomically with the first revision. No ticket is created."""
    _check(tx, project_id)
    if not request_id or request_id.startswith("@") or len(request_id) > 128:
        raise ValueError("Invalid Intake request ID")
    if reserved_number(tx, project_id, request_id) is not None:
        raise ConflictError("Request already submitted")
    entry = Entry("p_intake_requests", "insert", project_id, request_id, actions=("intake.submit",))
    with tx.savepoint():
        row = tx.query_one(
            "UPDATE projects SET next_number = next_number + 1 WHERE id = ?"
            " RETURNING next_number - 1 AS allocated",
            (project_id,),
        )
        if row is None:
            raise ConflictError("Project unavailable")
        number = int(row["allocated"])
        with authorize(tx, ("intake.submit",), (entry,)):
            tx.execute(
                "INSERT INTO p_intake_requests (project_id, request_id, number) VALUES (?, ?, ?)",
                (project_id, request_id, number),
            )
        _record(tx, project_id, request_id, 1, "submit", actor_id, payload)
    return number


def append(
    tx: Tx,
    project_id: str,
    stream_id: str,
    expected_revision: int,
    kind: str,
    actor_id: str,
    payload: dict[str, object],
) -> int:
    """Append only at the expected revision. Publications are separate streams."""
    _check(tx, project_id)
    if kind not in _ACTIONS or kind == "submit" or type(expected_revision) is not int:
        raise ValueError("Invalid Intake append")
    if stream_id == "@visibility":
        if (
            kind != "publish_policy"
            or set(payload) != {"visibility", "after"}
            or payload["visibility"] not in ("ticket", "outcome")
        ):
            raise ValueError("Invalid Intake visibility")
    elif kind in _PUBLICATIONS:
        if stream_id != _PUBLICATIONS[kind]:
            raise ValueError("Invalid Intake publication stream")
    elif reserved_number(tx, project_id, stream_id) is None:
        raise ConflictError("Request unavailable")
    head = tx.query_one(
        "SELECT coalesce(max(revision), 0) AS revision FROM p_intake_history"
        " WHERE project_id = ? AND stream_id = ?",
        (project_id, stream_id),
    )
    if head is None or expected_revision != head["revision"]:
        raise ConflictError("Stale Intake revision")
    revision = expected_revision + 1
    with tx.savepoint():
        _record(tx, project_id, stream_id, revision, kind, actor_id, payload)
    return revision
