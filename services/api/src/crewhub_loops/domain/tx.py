"""The write transaction (PLAN §1 "Transaction rule", frozen contract).

Every mutation runs in one `BEGIN IMMEDIATE` and writes: the row change, its `ticket_history`
rows (`add_history`), one domain `events` row (`emit`), the derived `deliveries` and one
`delivery.created` event per delivery (`add_delivery`). Any exception rolls the whole thing back.
After commit the bus is notified with the highest seq written.

    with write_tx(state.db, state.bus) as tx:
        tx.execute("UPDATE tickets SET ...")
        tx.add_history(ticket_id, actor_id, "status", "backlog", "planned")
        seq = tx.emit("ticket.moved", actor_id=actor_id, ticket_id=ticket_id, payload={...})
        tx.add_delivery(seq, recipient_id, ticket_id, "assigned")
"""

import contextlib
import json
import logging
import os
import sqlite3
import sys
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

import crewhub_loops
from crewhub_loops import fault_record
from crewhub_loops.api.bus import Bus
from crewhub_loops.auth import caller, role_counts
from crewhub_loops.contracts.common import HistoryField
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    beside,
    external_limits,
    intake_mark,
    plugin_checks,
    write_journal,
)
from crewhub_loops.domain.in_time import Waited
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:  # a runtime import of `domain.common` would be a cycle
    from crewhub_loops.domain.common import Reader

logger = logging.getLogger(__name__)

# the feature whose hard-wired path makes the automation candidates (a test holds this equal to
# `feature_inventory.AUTOMATIONS_ID`; this module cannot import that one)
AUTOMATIONS_FEATURE = "automations"
# The events of one saved change, by their first and last `seq`: one writer, so nothing is between
type Written = deque[tuple[int, int]]
# Set while a plugin handles `after_event`: where what it writes is kept, so no plugin is told of it
# and two plugins cannot keep each other going (`plugins/after_events.py`)
told_by_a_plugin: ContextVar[Written | None] = ContextVar("told_by_a_plugin", default=None)
_failure_logged: list[bool] = []  # a failed observation is logged once per process (tests clear it)


def dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


DISPATCH_KEY = "dispatch_enabled"
# The events automations react to (CL-312 S4); `release.published` on the carrier ticket is what
# publishing a release emits (`release.created` is the DRAFT, CL-498 S4): the SAME mapping as the
# preview. Publishing is idempotent, so the moment fires once per release.
AUTOMATION_EVENTS = frozenset(
    {"ticket.created", "ticket.moved", "ticket.archived", "release.published", "ticket.quiet"}
)


def dispatch_is_open(reader: "Reader") -> bool:
    """The one read of the dispatch gate: `Tx.dispatch_open` and the feature catalogue ask it."""
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (DISPATCH_KEY,))
    return row is None or str(row["value"]) != "0"


def not_frozen(reader: "Reader", actor_id: str) -> None:
    """409 `identity_frozen` when `actor_id` is one of the two principals of a running identity
    migration (AG8a)."""
    row = reader.query_one("SELECT value FROM meta WHERE key = 'identity_freeze'")
    if row is not None and actor_id in json.loads(row["value"]).get("ids", []):
        from crewhub_loops.api.errors import ApiError

        raise ApiError("identity_frozen", "This identity is being migrated", status=409)


class WriteIdentity:
    """Compare by identity only. Evidence cannot use it to inspect or write a transaction."""

    __slots__ = ()


# The plugin tables the start has verified, per open database. Kept data alone opens no writer.
_verified_storage: WeakKeyDictionary[Database, frozenset[str]] = WeakKeyDictionary()


def verified_storage(db: Database) -> frozenset[str]:
    return _verified_storage.get(db, frozenset())


def mark_storage(db: Database, plugin_id: str, *, verified: bool) -> None:
    """Only the start says this, after it checked the tables and their protections."""
    others = verified_storage(db) - {plugin_id}
    _verified_storage[db] = others | {plugin_id} if verified else others


class Tx:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.max_seq = 0
        self.first_seq = 0  # of the events that stay
        self.warnings: list[str] = []  # for the log, once this transaction has committed
        self.errors: list[str] = []  # the same, for what failed beside the change
        self.not_in_history = False  # done, but its history line failed (`taking_away.aside`)
        # CL-312 S4: the events of this transaction that automations may react to (the one hook:
        # `write_tx` runs them after the body, before COMMIT). Filled by `emit`.
        self.automation_candidates: list[dict[str, Any]] = []
        self.in_automation = (
            False  # True while automations run: what they emit is never a candidate
        )
        # CL-424: the quiet job's deadline (time.monotonic): the hook starts no event after it; an
        # event it did not reach is offered again by the job next tick
        self.automation_deadline: float | None = None
        self.automation_decider: Any = None  # who plans the rules, None: core
        self.plugins_waited = Waited()  # for the plugins that decide (`in_time.py`)
        # what the built-in plugins are asked when this write is over, while they only run along
        self.beside: beside.Notes = []
        # CL-853: what the roles answered (`role_asks`), and how many at each open savepoint
        self.role_answers: list[Any] = []
        self._answered: list[tuple[str, int]] = []
        self.writer: str | None = None  # whose write this is, under any name (`external_limits`)
        self.wrote = False  # CL-853: a row changed in it (set by `write_tx`, before COMMIT)
        self.asked = False  # CL-853: the roles were asked in it, or it says why not (`role_asks`)
        # CL-854: who asks the checks of plugins, what said yes in this write, and the time it took
        self.vetoes: plugin_checks.Asks | None = None
        self.checked: set[tuple[str, str, str, str | None]] = set()
        self.checks_waited = 0.0
        self.required_checks_waited = 0.0  # those have a time of their own
        self.checks_ran: dict[plugin_checks.Watch, float] = {}
        self._savepoints = 0
        # S5: the database's event observer (None: nothing subscribed), set by `write_tx`
        self.observer: Callable[..., None] | None = None
        # what the observer keeps for this transaction (its session: one enablement read per
        # write, not per event); dropped when a savepoint rolls back
        self.observer_state: Any = None
        self.observer_errors = 0  # observations that failed (and were swallowed)
        # CL-853 S4: the write journal (`write_journal.py`): on for this transaction, and the
        # footprint of
        # each scope its body opened, by scope id
        self.write_identity = WriteIdentity()
        self.verified_plugin_storage: frozenset[str] = frozenset()
        self.write_journal_on = False
        self.write_scopes: dict[int, Any] = {}
        # strict test mode only: (first seq, last seq, group key) per statement with journal rows
        self.strict_db: Database | None = None  # strict test mode only: whose writes these are
        self.opener = ""  # strict test mode only: the product frame that opened this transaction
        self.attrib: list[tuple[int, int, str]] = []
        self.plugin_window = (
            False  # a plugin's own statement runs now, under its rule (`OwnTables`)
        )
        self.database = ":memory:"  # the path of the file, set by `write_tx`
        self.renew_mark = False  # CL-856: Intake was closed here (`intake_mark.closing`)
        self.ended = False  # set when `write_tx` is over (commit or rollback): no more writes

    @contextmanager
    def savepoint(self) -> Iterator[None]:
        """A nested unit inside this transaction: a failure inside rolls back everything the unit
        wrote AND the bookkeeping a rollback does not cover (`max_seq`, the automation candidates),
        then re-raises THE SAME exception. Success keeps it all, for the outer transaction."""
        if self.ended:
            raise RuntimeError("this transaction has ended")
        self._savepoints += 1
        name = f"tx_sp_{self._savepoints}"
        max_seq = self.max_seq
        candidates = list(self.automation_candidates)
        attributed = len(self.attrib)
        self._sql(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            self._sql(f"ROLLBACK TO {name}")
            self._sql(f"RELEASE {name}")
            del self.attrib[attributed:]  # its journal rows are gone and their numbers are reused
            self.max_seq = max_seq
            self.automation_candidates[:] = candidates
            self.observer_state = None  # a switch it read may have been rolled back
            raise
        self._sql(f"RELEASE {name}")

    def _sql(
        self,
        sql: str,
        params: Any = (),
        fetch: Callable[[sqlite3.Cursor], Any] | None = None,
        *,
        many: bool = False,
    ) -> Any:
        """The ONE road every statement of this transaction takes. After it (a fetch of the rows
        included: a RETURNING runs there), if SQLite ended the transaction itself (`INSERT OR
        ROLLBACK`) the write journal stops at once, so the next write on this connection is not
        recorded as part of this one. A write that the journal itself broke runs once more without
        it: the journal observes, so it never stops a revoke."""
        strict = self.write_journal_on and write_journal.strict_on()
        before = write_journal.last_seq(self.conn) if strict else 0
        try:
            try:
                cursor = (self.conn.executemany if many else self.conn.execute)(sql, params)
            except sqlite3.Error as error:
                # `executemany` may have used up its rows: never a second time, but the next
                # write goes through
                if many and write_journal.is_full(self, error):
                    write_journal.make_room(self, error)
                if many or not write_journal.may_be_the_cause(self, sql, error):
                    raise
                with write_journal.set_aside(self, sql, error):
                    cursor = self.conn.execute(sql, params)
            if sql.startswith(("SAVEPOINT ", "ROLLBACK TO ", "RELEASE ")):
                self._follow(sql)
            return cursor if fetch is None else fetch(cursor)
        finally:
            if not self.conn.in_transaction:
                write_journal.end(self)
            elif strict:  # the rows this statement made (and its triggers) belong to its issuer
                after = write_journal.last_seq(self.conn)
                if after > before:
                    self.attrib.append((before, after, _group_site(self.opener)))

    def _follow(self, sql: str) -> None:
        """A savepoint that is taken back takes the answers of the roles with it: what they were
        asked about never happened. A refusal did happen, so that one stays."""
        name = sql.split()[-1].lower()
        if sql.startswith("SAVEPOINT "):
            self._answered.append((name, len(self.role_answers)))
            return
        at = max((i for i, (opened, _) in enumerate(self._answered) if opened == name), default=-1)
        if at < 0:  # opened outside this road: a write never fails on it
            return
        if sql.startswith("RELEASE "):
            del self._answered[at:]
            return
        before = self._answered[at][1]
        self.role_answers[before:] = [a for a in self.role_answers[before:] if a.refused]
        del self._answered[at + 1 :]  # the savepoint itself stays open until its RELEASE

    def execute(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Cursor:
        cursor: sqlite3.Cursor = self._sql(sql, params)
        return cursor

    def executemany(
        self, sql: str, rows: Iterable[tuple[object, ...] | dict[str, object]]
    ) -> sqlite3.Cursor:
        cursor: sqlite3.Cursor = self._sql(sql, rows, many=True)
        return cursor

    def query(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> list[sqlite3.Row]:
        rows: list[sqlite3.Row] = self._sql(sql, params, lambda c: c.fetchall())
        return rows

    def query_one(
        self, sql: str, params: tuple[object, ...] | dict[str, object] = ()
    ) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._sql(sql, params, lambda c: c.fetchone())
        return row

    def add_history(
        self, ticket_id: str, actor_id: str, field: HistoryField, old: Any = None, new: Any = None
    ) -> int:
        """Insert one `ticket_history` row; `old`/`new` are stored as JSON (None = SQL NULL).
        `field` is one of the closed list `HistoryField` (CL-649: checked when the code is
        type-checked; the database's CHECK refuses anything else at write time, as before)."""
        cur: sqlite3.Cursor = self._sql(
            "INSERT INTO ticket_history (ticket_id, actor_id, field, old, new, ts)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                ticket_id,
                actor_id,
                field,
                None if old is None else dumps(old),
                None if new is None else dumps(new),
                now_iso(),
            ),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def assert_not_frozen(self, actor_id: str) -> None:
        """`not_frozen`, with the freeze row read in the same transaction as the write."""
        not_frozen(self, actor_id)

    def emit(
        self,
        type_: str,
        *,
        actor_id: str,
        payload: dict[str, Any] | None = None,
        ticket_id: str | None = None,
        project_id: str | None = None,
    ) -> int:
        """Insert one `events` row and return its seq. `project_id` defaults to the ticket's.

        Every mutation emits, so this is where an identity migration's write freeze is enforced,
        inside the transaction of the write (a check before it would race the freeze)."""
        self.assert_not_frozen(actor_id)
        if type_ in external_limits.COUNTED:
            external_limits.require_room(self, actor_id)
        if project_id is None and ticket_id is not None:
            row = self.query_one("SELECT project_id FROM tickets WHERE id = ?", (ticket_id,))
            project_id = None if row is None else str(row["project_id"])
        cur: sqlite3.Cursor = self._sql(
            "INSERT INTO events (ts, type, project_id, ticket_id, actor_id, payload)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (now_iso(), type_, project_id, ticket_id, actor_id, dumps(payload or {})),
        )
        assert cur.lastrowid is not None
        if not self.max_seq:
            self.first_seq = cur.lastrowid
        self.max_seq = max(self.max_seq, cur.lastrowid)
        if type_ in intake_mark.EVENTS:
            intake_mark.closing(self)
        made = len(self.automation_candidates) if self.observer is not None else 0
        if type_ == "ticket.updated" and not self.in_automation:
            if _assigned_to(payload or {}) is not None:
                # CL-312 7c: an assignment (payload `assignee.new`): "a ticket is assigned"
                self.automation_candidates.append(
                    {
                        "seq": cur.lastrowid,
                        "type": "ticket.assigned",
                        "ticket_id": ticket_id,
                        "project_id": project_id,
                        "payload": payload or {},
                        "actor_id": actor_id,
                    }
                )
        if (
            type_ in AUTOMATION_EVENTS
            and not self.in_automation
            and "automation" not in (payload or {})
        ):
            # a reorder inside a column (from == to) is not a move
            if not (
                type_ == "ticket.moved" and (payload or {}).get("from") == (payload or {}).get("to")
            ):
                self.automation_candidates.append(
                    {
                        "seq": cur.lastrowid,
                        "type": type_,
                        "ticket_id": ticket_id,
                        "project_id": project_id,
                        "payload": payload or {},
                    }
                )
        if self.observer is not None:
            self._observe(type_, project_id, len(self.automation_candidates) > made)
        return cur.lastrowid

    def _observe(self, type_: str, project_id: str | None, candidate: bool) -> None:
        """S5: tell the observer of an event. Observation only: whatever it does, it never reaches
        the write (a failure is counted on the transaction and logged once per failure kind)."""
        observer = self.observer
        if observer is None:
            return
        try:
            # the old path looked at this event for the feature that makes candidates. One
            # direction only: where it did, the new path must agree the feature is on; the reverse
            # needs each hook mapped to its events (step 14).
            observer(self, type_, project_id, {AUTOMATIONS_FEATURE: True} if candidate else {})
        except Exception:  # noqa: BLE001 - observing never disturbs a write
            self.observer_errors += 1
            if not _failure_logged:  # ONE line per process, not per transaction or event
                _failure_logged.append(True)
                try:
                    logger.warning("event observation failed", exc_info=True)
                except BaseException:  # noqa: BLE001, S110 - not even the log call may leave emit
                    pass

    def dispatch_open(self) -> bool:
        """`meta.dispatch_enabled` is not `0` (O1a). A missing row is open: only the generic
        profile's fresh bootstrap writes `0`, and the owner opens it again (O6c)."""
        return dispatch_is_open(self)

    def add_delivery(
        self,
        event_seq: int,
        recipient_id: str,
        ticket_id: str,
        reason: str,
        comment_id: str | None = None,
        *,
        addressed: bool = True,
    ) -> str | None:
        """Insert a `pending` delivery for `event_seq` and emit its `delivery.created` event.

        The `delivery.created` event carries the actor of the parent event. While dispatch is
        gated (`dispatch_open`), or for a ticket of a tutorial project (the
        `trg_tutorial_no_delivery` trigger ignores the row), nothing is written and the result
        is None. The two other places that insert a delivery (a DM, a lane alert) check
        `dispatch_open` themselves.

        An external bot wakes only who is on its list (`external_limits.may_wake`): the write is
        refused, or with `addressed=False` (nobody was addressed) only this line is not made.
        """
        if not self.dispatch_open():
            return None
        from crewhub_loops.domain.identity_migration import resolve_alias

        recipient_id = (
            resolve_alias(self, recipient_id) or recipient_id
        )  # an alias is its successor
        parent = self.query_one(
            "SELECT actor_id, project_id, payload FROM events WHERE seq = ?", (event_seq,)
        )
        if parent is None:
            raise ValueError(f"unknown event seq {event_seq}")
        if not external_limits.may_wake(
            self, str(parent["actor_id"]), recipient_id, addressed=addressed
        ):
            return None
        delivery_id = new_id(PREFIXES["delivery"])
        now = now_iso()
        inserted = self._sql(
            "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, comment_id, reason,"
            " state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
            (delivery_id, event_seq, recipient_id, ticket_id, comment_id, reason, now, now),
        )
        if inserted.rowcount == 0:  # a ticket of a tutorial project: the trigger ignored the row
            return None
        self.emit(
            "delivery.created",
            actor_id=str(parent["actor_id"]),
            ticket_id=ticket_id,
            project_id=None if parent["project_id"] is None else str(parent["project_id"]),
            payload={
                "deliveryId": delivery_id,
                "recipientId": recipient_id,
                "reason": reason,
                **_attribution_of(parent["payload"]),
            },
        )
        return delivery_id

    def add_report_delivery(
        self, event_seq: int, recipient_id: str, report_id: str, report_comment_id: str
    ) -> str | None:
        """CL-498: a `pending` delivery of reason `report_comment` for the event `event_seq`, with
        the report and comment pointers (no ticket), and its `delivery.created` event. Gated
        dispatch writes nothing (None), and neither does a report of a tutorial project."""
        if not self.dispatch_open():
            return None
        from crewhub_loops.domain.identity_migration import resolve_alias

        recipient_id = resolve_alias(self, recipient_id) or recipient_id
        parent = self.query_one(
            "SELECT actor_id, project_id, payload FROM events WHERE seq = ?", (event_seq,)
        )
        if parent is None:
            raise ValueError(f"unknown event seq {event_seq}")
        project = self.query_one(
            "SELECT p.tutorial_run_id FROM reports r JOIN projects p ON p.id = r.project_id"
            " WHERE r.id = ?",
            (report_id,),
        )
        if project is None or project["tutorial_run_id"] is not None:
            return None
        external_limits.may_wake(self, str(parent["actor_id"]), recipient_id)
        delivery_id = new_id(PREFIXES["delivery"])
        now = now_iso()
        self._sql(
            "INSERT INTO deliveries (id, event_seq, recipient_id, report_id, report_comment_id,"
            " reason, state, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'report_comment', 'pending', ?, ?)",
            (delivery_id, event_seq, recipient_id, report_id, report_comment_id, now, now),
        )
        self.emit(
            "delivery.created",
            actor_id=str(parent["actor_id"]),
            project_id=None if parent["project_id"] is None else str(parent["project_id"]),
            payload={
                "deliveryId": delivery_id,
                "recipientId": recipient_id,
                "reason": "report_comment",
                "reportId": report_id,
                **_attribution_of(parent["payload"]),
            },
        )
        return delivery_id

    def add_scheduled_delivery(
        self, event_seq: int, recipient_id: str, run_id: str, project_id: str
    ) -> str | None:
        """CL-497 S4: a `pending` delivery of reason `scheduled` for the event `event_seq`, with the
        run pointer (no ticket), and its `delivery.created` event. Gated dispatch writes nothing
        (None), and neither does a project of a tutorial."""
        if not self.dispatch_open():
            return None
        from crewhub_loops.domain.identity_migration import resolve_alias

        recipient_id = resolve_alias(self, recipient_id) or recipient_id
        project = self.query_one("SELECT tutorial_run_id FROM projects WHERE id = ?", (project_id,))
        if project is None or project["tutorial_run_id"] is not None:
            return None
        delivery_id = new_id(PREFIXES["delivery"])
        now = now_iso()
        self._sql(
            "INSERT INTO deliveries (id, event_seq, recipient_id, scheduled_run_id, reason, state,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, 'scheduled', 'pending', ?, ?)",
            (delivery_id, event_seq, recipient_id, run_id, now, now),
        )
        self.emit(
            "delivery.created",
            actor_id="system",
            project_id=project_id,
            payload={
                "deliveryId": delivery_id,
                "recipientId": recipient_id,
                "reason": "scheduled",
                "scheduledRunId": run_id,
            },
        )
        return delivery_id


def _assigned_to(payload: dict[str, Any]) -> str | None:
    """Who a `ticket.updated` payload says the ticket was assigned TO, or None (not an assignment,
    or made by an automation). The same reading as `domain/automations.assigned_new`, kept here
    so this module imports nothing of it."""
    changed, found = payload.get("changed"), payload.get("assignee")
    if (
        not isinstance(changed, list)
        or "assignee" not in changed
        or not isinstance(found, dict)
        or payload.get("automation")
    ):
        return None
    new = found.get("new")
    return new if isinstance(new, str) and new else None


def _attribution_of(payload: str | None) -> dict[str, Any]:
    """The delegation a parent event was written under (`onBehalfOf`, `delegationId`), so the
    delivery it makes says the same: nothing an agent writes for a person goes without it."""
    try:
        parent = json.loads(payload or "{}")
    except ValueError:
        return {}
    return {
        k: parent[k]
        for k in ("onBehalfOf", "delegationId")
        if isinstance(parent, dict) and k in parent
    }


_PACKAGE = (
    os.path.realpath(os.path.dirname(crewhub_loops.__file__)) + os.sep
)  # the product's own directory
# The transaction plumbing: frames that are never the issuer or the opener. The journal and the
# database module are plumbing as a whole; of this file only the functions a statement or a
# transaction passes through, so a business method added to `Tx` names itself.
_PLUMBING_FILES = ("domain/write_journal.py", "db/connection.py")
_TX_FILE = "domain/tx.py"
_TX_PLUMBING = frozenset(
    {
        "Tx.execute",
        "Tx.executemany",
        "Tx.query",
        "Tx.query_one",
        "Tx._sql",
        "Tx.savepoint",
        "write_tx",
        "_product_frames",
        "_group_site",
        "_opener",
    }
)
_rel_cache: dict[str, str | None] = {}


def _package_relative(filename: str) -> str | None:
    """The package-relative path (with `/`) of a file inside the package directory, else None.
    Paths are resolved before they are compared, so a link or a checkout name never matters."""
    if filename not in _rel_cache:
        real = os.path.realpath(filename)
        _rel_cache[filename] = (
            real[len(_PACKAGE) :].replace(os.sep, "/") if real.startswith(_PACKAGE) else None
        )
    return _rel_cache[filename]


def _product_id(frame: Any) -> str | None:
    """`path::qualified function name` of a frame of the PRODUCT (a file inside the package
    directory, package-relative with `/`, never a line, never a home folder), else None. The
    transaction plumbing is not the product."""
    rel = _package_relative(frame.f_code.co_filename)
    if rel is None or rel in _PLUMBING_FILES:
        return None
    qualname = frame.f_code.co_qualname
    if rel == _TX_FILE and qualname in _TX_PLUMBING:
        return None
    return f"{rel}::{qualname}"


def _product_frames() -> list[str]:
    """Strict test mode only: the product frames on the stack, innermost first."""
    frames: list[str] = []
    frame: Any = sys._getframe(2)  # noqa: SLF001 - strict test mode only
    while frame is not None:
        found = _product_id(frame)
        if found is not None:
            frames.append(found)
        frame = frame.f_back
    return frames


def _opener() -> str:
    """Strict test mode only: who opened this write transaction when that is a product frame (the
    first frame that is not transaction plumbing or `contextlib`), else `""` (a test opened it)."""
    frame: Any = sys._getframe(2)  # noqa: SLF001 - strict test mode only
    while frame is not None:
        if frame.f_code.co_filename == contextlib.__file__:
            frame = frame.f_back
            continue
        rel = _package_relative(frame.f_code.co_filename)
        plumbing = rel in _PLUMBING_FILES or (
            rel == _TX_FILE and frame.f_code.co_qualname in _TX_PLUMBING
        )
        if not plumbing:
            return _product_id(frame) or ""
        frame = frame.f_back
    return ""


def _group_site(opener: str) -> str:
    """Strict test mode only: the group key of the statement being run: `opener > issuer`. The
    issuer is the innermost product frame (the function that ran the statement). The opener is the
    transaction's own opener when that is a product frame, else `test-entry:` and the OUTERMOST
    product frame (the entry a test called). `""` is a test's own raw SQL: the statement went
    through this class and no product frame is on its stack, in a transaction a test opened. A
    product opener with no product frame on the statement's stack (a thread, an executor) is
    `opener > (no product frame)`: judged, never raw."""
    frames = _product_frames()
    if not frames:
        return f"{opener} > (no product frame)" if opener else ""
    return f"{opener or 'test-entry:' + frames[-1]} > {frames[0]}"


@contextmanager
def write_tx(
    db: Database,
    bus: Bus | None = None,
    *,
    after_commit: Callable[[], None] | None = None,
    before_save: Callable[[Tx], None] | None = None,
) -> Iterator[Tx]:
    """One `BEGIN IMMEDIATE` transaction; commit, then `after_commit`, then notify the bus. Rolls
    back on any error.

    `after_commit` runs only once the transaction has committed and before any client hears about
    it, so it can bring an in-memory copy of the committed data up to date (the ticket-link
    prefixes follow the project keys this way). The change is committed by then: a failing hook is
    logged and swallowed, never turned into an error for a request that succeeded, and the streams
    are woken all the same.

    `before_save` is one last look, after the automations and after the journal was tallied, so at
    everything this write did. It raises: the whole write is taken back. It only LOOKS:
    nothing records a change made here any more, so a look that changed a row takes the whole write
    back too (one that makes a table, or saves by itself, is not seen). Only a write that may not be
    saved without the record of changes gives it (a fixed list: `tests/test_before_save.py`); every
    other write goes on when that record fails, taking access away above all."""
    if plugin_checks.checking.get():
        raise RuntimeError("A check of a plugin may not write")
    outcome: dict[str, bool] = {}
    with (
        role_counts.around(db, outcome) as counted,
        beside.handing_over() as notes,
        db.write(outcome) as conn,
    ):
        tx = Tx(conn)
        counted.append(tx)  # CL-853: what the roles answered, once this is saved or taken back
        tx.beside = notes
        tx.observer = db.event_observer
        tx.vetoes = plugin_checks.of(db)
        tx.database = db.path
        tx.verified_plugin_storage = verified_storage(db)
        if write_journal.strict_on():
            tx.strict_db = db
            tx.opener = _opener()
        write_journal.begin(tx)  # CL-853 S4: observe mode, off with CHL_WRITE_JOURNAL=off
        before = write_journal.net_changes(conn)
        try:
            yield tx
            if (
                tx.automation_candidates
            ):  # CL-312 S4: the ONE hook: after the body, before COMMIT, same transaction
                from crewhub_loops.domain import (  # noqa: PLC0415 - only when an event qualified
                    automation_decider,
                    automation_run,
                )

                tx.automation_decider = automation_decider.of(db)
                automation_run.run(tx)
            tx.wrote = write_journal.net_changes(conn) != before
            write_journal.observe(tx)  # CL-853 S4: only counts and logs, never refuses
            if before_save is not None:
                written = conn.total_changes
                before_save(tx)
                if conn.total_changes != written:
                    name = getattr(before_save, "__qualname__", type(before_save).__qualname__)
                    logger.error("the last look %s wrote; the whole change is taken back", name)
                    raise RuntimeError("A last look before a change is saved may not write")
        finally:
            write_journal.end(tx)  # the journal stops recording on every exit
            tx.ended = True  # whatever follows is the commit or the rollback of this block
    if outcome.get("dropped"):
        return  # rolled back by a commit guard: no after_commit, no bus notification
    # Committed (the block above raised nothing).
    if tx.wrote and (seen := caller.seen.get()) is not None:
        seen.wrote = True
        seen.forgot |= not tx.asked
    if tx.max_seq and (told := told_by_a_plugin.get()) is not None:
        told.append((tx.first_seq, tx.max_seq))
    for line in tx.warnings:
        logger.warning("%s", line)
    for line in tx.errors:
        logger.error("%s", line)
    if tx.not_in_history:
        fault_record.not_in_history()
    if tx.renew_mark:
        intake_mark.renew(db)
    if after_commit is not None:
        try:
            after_commit()
        except Exception:
            logger.exception("after_commit hook failed; the change is committed")
    # Wake the streams.
    if bus is not None and tx.max_seq:
        bus.notify(tx.max_seq)
