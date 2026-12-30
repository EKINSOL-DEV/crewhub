"""Agent keys (PLAN §7a): register, check, revoke, list. Only sha256 digests are stored.

A key is `chl_` + 43 urlsafe characters (256 bit). The database holds `sha256(key)` and its
first 12 hex characters as the `fingerprint` shown in listings; the key itself never reaches
the database, a log line or an error message.
"""

import hashlib
import hmac
import json
import logging
import re
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from crewhub_loops import fault_record
from crewhub_loops.auth.gate_sync import GATE_SYNC_AGENT
from crewhub_loops.auth.token_shapes import TOKEN_BODY, TOKEN_PREFIXES
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import INSERT, UPDATE, Entry, authorize, one_row
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)

FREEZE_KEY = "identity_freeze"  # `meta` row of an identity migration: {"action", "ids"}
KEY_RE = re.compile(f"^{TOKEN_PREFIXES['agent_key']}{TOKEN_BODY}$")  # chl_ + 43 urlsafe characters
MAX_BEARER_LEN = 64
FINGERPRINT_LEN = 12
LAST_USED_TOUCH_S = 60.0
BEARER_FAILURES_PER_MIN = 20
BEARER_LOCK_S = 60.0
READER_WINDOW_S = 60.0  # CL-313: the window of a reader key's per-minute limit


DIGEST_RE = re.compile(r"[0-9a-f]{64}")


def key_digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def fingerprint_of(digest: str) -> str:
    return digest[:FINGERPRINT_LEN]


def frozen_actor(
    query_one: Callable[[str, tuple[object, ...]], sqlite3.Row | None],
    principal_id: str,
    request_message: str | None = None,
) -> bool:
    """`principal_id` is one of the two principals of a running identity migration, or the request
    cites a chat message of the frozen agent's thread (acting for it). Reads never ask."""
    row = query_one("SELECT value FROM meta WHERE key = ?", (FREEZE_KEY,))
    if row is None:
        return False
    ids = json.loads(row["value"]).get("ids", [])
    if principal_id in ids:
        return True
    if request_message is None:
        return False
    thread = query_one(
        "SELECT t.agent_id FROM dm_messages m JOIN dm_threads t ON t.id = m.thread_id"
        " WHERE m.id = ?",
        (request_message,),
    )
    return thread is not None and thread["agent_id"] in ids


def frozen_guard(
    principal_id: str, request_message: str | None, *, read: bool = False
) -> Callable[[sqlite3.Connection], None]:
    """The commit guard of one request (`db.connection.commit_guard`): inside the write transaction,
    right before COMMIT, a frozen actor's write is refused and the whole transaction rolls back."""

    def check(conn: sqlite3.Connection) -> None:
        if frozen_actor(
            lambda sql, params: conn.execute(sql, params).fetchone(), principal_id, request_message
        ):
            if read:  # a GET and its background tasks: the read succeeds, the write is dropped
                from crewhub_loops.db.connection import WriteDropped

                raise WriteDropped
            from crewhub_loops.api.errors import ApiError

            raise ApiError("identity_frozen", "This identity is being migrated", status=409)

    return check


class AgentKeyError(Exception):
    """Registration/revocation refused; the message is safe to print (never holds a key)."""


@dataclass(frozen=True)
class AgentIdentity:
    id: str
    display_name: str
    role: str
    disabled: bool
    fingerprint: str
    scope: str = "agent"
    operator: bool = False  # the agent row's `is_operator`, enabled agents only
    launcher: bool = False  # `is_launcher`: an enabled ROUTER (never a probe or a lead), CL-109
    builder_reader: bool = (
        False  # `is_builder_reader`: the shared read-only builder key (CL-120), a probe only
    )
    reader: bool = False  # `reader`: an enabled EXTERNAL agent that only reads (CL-313)
    # `viewer`: an enabled EXTERNAL agent that only looks (L1): the whole installation's reads,
    # never a write; paced and logged like the reader
    viewer: bool = False
    # the human admin who made THIS key (`agent_keys.made_by`): whose chat a viewer key reads
    maker: str | None = None


@dataclass(frozen=True)
class AgentKeyRow:
    fingerprint: str
    created_at: str
    revoked_at: str | None
    last_used_at: str | None
    scope: str  # `agent` | `admin`: which key is the agent's own and which is an admin key (CL-244)


@dataclass(frozen=True)
class AgentRow:
    id: str
    display_name: str
    role: str
    herdr_session: str
    disabled: bool
    last_seen_at: str | None
    keys: list[AgentKeyRow]
    # CL-532 F, CL-768: its lane is vouched by THIS install's working host (a boolean only)
    terminal: bool = False


class BearerLimiter:
    """Global pace for FAILED Bearer attempts: 20 in a minute, then 429 for 60 s.

    Only failures are refused during the lock (a valid key still works), so a stranger
    cannot lock every agent out by spamming bad keys; refused failures are not counted again.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._now = clock
        self._failures: deque[float] = deque()
        self._locked_until = 0.0
        self._lock = threading.Lock()

    def blocked(self) -> bool:
        with self._lock:
            return self._now() < self._locked_until

    def record_failure(self) -> None:
        with self._lock:
            now = self._now()
            self._failures.append(now)
            while self._failures and now - self._failures[0] > 60.0:
                self._failures.popleft()
            if len(self._failures) >= BEARER_FAILURES_PER_MIN:
                self._locked_until = now + BEARER_LOCK_S
                self._failures.clear()

    def retry_after(self) -> int:
        with self._lock:
            return max(1, int(self._locked_until - self._now()) + 1)


class ReaderPacer:
    """CL-313: a VALID reader key is paced: at most `limit` requests in any 60 seconds per key
    (fingerprint), in this process (a restart forgets; no persisted counter in v1). Every request
    counts, a refused one too, so probing the route table is paced as well. Unlike the failed-key
    `BearerLimiter` this one refuses the valid key itself."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._now = clock
        self._seen: dict[str, deque[float]] = {}
        self._refused: dict[str, tuple[int, float]] = {}  # fingerprint -> (refusals, since)
        self._swept = 0.0
        self._lock = threading.Lock()

    def _sweep(self, now: float) -> None:
        """A key with no request in the last window is forgotten (a rotated key leaves
        nothing). At most once a window."""
        if now - self._swept < READER_WINDOW_S:
            return
        self._swept = now
        for fingerprint in [
            f for f, w in self._seen.items() if not w or now - w[-1] >= READER_WINDOW_S
        ]:
            del self._seen[fingerprint]
        for fingerprint in [
            f for f, (_, since) in self._refused.items() if now - since >= READER_WINDOW_S
        ]:
            del self._refused[fingerprint]

    def take(self, fingerprint: str, limit: int) -> int | None:
        """None: allowed (and counted). Else the seconds until a request fits again."""
        with self._lock:
            now = self._now()
            self._sweep(now)
            window = self._seen.setdefault(fingerprint, deque())
            while window and now - window[0] >= READER_WINDOW_S:
                window.popleft()
            if len(window) >= limit:
                return max(1, int(window[0] + READER_WINDOW_S - now) + 1)
            window.append(now)
            return None

    def refused(self, fingerprint: str) -> int | None:
        """A request past the pace was refused: counted in memory, never in the database.
        Returns None, except for the FIRST refusal of a window (the caller then
        writes ONE log line): the number refused in the previous window (0 when
        there was none). At most one line a minute per key, however fast it is
        hammered."""
        with self._lock:
            now = self._now()
            count, since = self._refused.get(fingerprint, (0, now))
            if count == 0 or now - since >= READER_WINDOW_S:
                self._refused[fingerprint] = (1, now)
                return count
            self._refused[fingerprint] = (count + 1, since)
            return None


def _add_key(
    tx: Tx, agent: str, fingerprint: str, digest: str, scope: str, made_by: str | None
) -> None:
    with authorize(tx, IDENTITY, (Entry("agent_keys", INSERT, agent, fingerprint),)):
        tx.execute(
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope, made_by)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (fingerprint, agent, digest, now_iso(), scope, made_by),
        )


def _touch_key(tx: Tx, agent: str, fingerprint: str, stamp: str) -> None:
    used = Entry("agent_keys", UPDATE, agent, fingerprint, frozenset({"use"}))
    with authorize(tx, (), (used,), own_state=True):
        tx.execute(
            "UPDATE agent_keys SET last_used_at = ? WHERE fingerprint = ?", (stamp, fingerprint)
        )


def _touch_agent(tx: Tx, agent: str, stamp: str) -> None:
    with authorize(tx, (), one_row("agents", UPDATE, agent, "last_seen_at"), own_state=True):
        tx.execute("UPDATE agents SET last_seen_at = ? WHERE principal_id = ?", (stamp, agent))


def set_session_in_tx(tx: Tx, agent: str, session: str) -> None:
    with authorize(tx, IDENTITY, one_row("agents", UPDATE, agent, "herdr_session")):
        tx.execute("UPDATE agents SET herdr_session = ? WHERE principal_id = ?", (session, agent))


def set_disabled_in_tx(tx: Tx, agent: str, disabled: bool) -> None:
    """Switch an agent off or on. A trigger revokes the admin keys of one that is switched off."""
    revoked = Entry("agent_keys", UPDATE, agent, columns=frozenset({"revoke"}))
    with authorize(tx, IDENTITY, (*one_row("agents", UPDATE, agent, "disabled"), revoked)):
        tx.execute("UPDATE agents SET disabled = ? WHERE principal_id = ?", (int(disabled), agent))


def revoke_keys_in_tx(
    tx: Tx,
    agent: str,
    fingerprint: str | None = None,
    *,
    actor_id: str,
    history_needed: bool = True,
) -> list[str]:
    """`AgentKeys.revoke` in the CALLER's transaction (CL-539: the owner's confirmed remove of an
    agent revokes its live keys and removes it in ONE transaction). The same rules: an unknown
    agent or fingerprint raises `AgentKeyError`, an already revoked key keeps its first
    `revoked_at`, every key revoked NOW leaves one audit row `keys.revoke`, and a revoke during an
    identity migration leaves the set the migration may restore. The audit rows go
    through the caller's `tx`, so they carry the approval context of an owner's request being
    executed (CL-246). `history_needed=False`: only for a revoke that is all there is, it is done
    also when that row cannot be written."""
    if tx.execute("SELECT 1 FROM agents WHERE principal_id = ?", (agent,)).fetchone() is None:
        raise AgentKeyError(f"unknown agent {agent!r}")
    rows = tx.execute(
        "SELECT fingerprint, revoked_at, scope FROM agent_keys WHERE agent_id = ?"
        " AND (? IS NULL OR fingerprint = ?)",
        (agent, fingerprint, fingerprint),
    ).fetchall()
    if fingerprint and not rows:
        raise AgentKeyError(f"agent {agent!r} has no key {fingerprint!r}")
    live = [r["fingerprint"] for r in rows if r["revoked_at"] is None]
    stamp = now_iso()
    from crewhub_loops.domain import audit, taking_away

    scopes = {r["fingerprint"]: r["scope"] for r in rows}
    for fp in live:
        with authorize(
            tx, IDENTITY, (Entry("agent_keys", UPDATE, agent, fp, frozenset({"revoke"})),)
        ):
            tx.execute("UPDATE agent_keys SET revoked_at = ? WHERE fingerprint = ?", (stamp, fp))
        line = partial(
            audit.record,
            tx,
            actor_id=actor_id,
            action="keys.revoke",
            target_id=agent,
            evidence={"fingerprint": fp, "scope": scopes[fp]},
            outcome="revoked",
        )
        what = f"keys.revoke of {agent}"
        taking_away.aside(tx, line, who=actor_id, what=what, needed=history_needed)
    frozen = tx.execute("SELECT value FROM meta WHERE key = ?", (FREEZE_KEY,)).fetchone()
    if frozen is not None:
        # An explicit revoke during an identity migration is an intent, recorded by a
        # marker, never by a timestamp: the key leaves the set the migration may restore on
        # rollback.
        held = json.loads(frozen["value"])
        gone = {r["fingerprint"] for r in rows}
        held["restore"] = [f for f in held.get("restore", []) if f not in gone]
        tx.execute(
            "UPDATE meta SET value = ? WHERE key = ?",
            (json.dumps(held, separators=(",", ":")), FREEZE_KEY),
        )
    return live


class AgentKeys:
    def __init__(self, db: Database, clock: Callable[[], float] = time.monotonic) -> None:
        self.db = db
        self._now = clock
        self.reader_pacer = ReaderPacer(clock)
        self._touched: dict[str, float] = {}
        self._touch_lock = threading.Lock()

    # -- request path ----------------------------------------------------------------
    def lookup(self, key: str) -> AgentIdentity | None:
        """The agent owning a live (not revoked) key, or `None` for anything else.

        Format and length are checked first, then the sha256 digest is looked up and compared
        in constant time. A disabled agent IS returned (the caller answers 403).
        """
        if len(key) > MAX_BEARER_LEN or not KEY_RE.match(key):
            return None
        digest = key_digest(key)
        row = self.db.query_one(
            "SELECT k.digest, k.fingerprint, a.principal_id, p.display_name, a.role,"
            " a.disabled, a.is_crewhub_lead, a.successor_id, k.scope, a.is_operator, a.is_launcher,"
            " a.is_builder_reader, a.reader, a.viewer, a.external, k.made_by FROM agent_keys k"
            " JOIN agents a ON a.principal_id = k.agent_id"
            " JOIN principals p ON p.id = a.principal_id"
            " WHERE k.digest = ? AND k.revoked_at IS NULL",
            (digest,),
        )
        if row is None or not hmac.compare_digest(row["digest"], digest):
            return None
        if row["scope"] == "admin" and (row["disabled"] or not row["is_crewhub_lead"]):
            return None
        if row["successor_id"] is not None:
            return None  # the old name of a renamed agent is an alias: it authenticates nothing
        return AgentIdentity(
            id=row["principal_id"],
            display_name=row["display_name"],
            role=row["role"],
            disabled=bool(row["disabled"]),
            fingerprint=row["fingerprint"],
            scope=row["scope"],
            operator=bool(row["is_operator"]) and not row["disabled"],
            launcher=bool(row["is_launcher"])
            and not row["disabled"]
            and not row["is_crewhub_lead"]
            and row["role"] == "router",
            builder_reader=bool(row["is_builder_reader"])
            and not row["disabled"]
            and row["role"] == "probe"
            and not row["is_crewhub_lead"]
            and not row["is_operator"]
            and not row["is_launcher"],
            reader=bool(row["reader"])
            and bool(row["external"])
            and not row["disabled"]
            and not row["is_crewhub_lead"]
            and not row["is_operator"]
            and not row["is_launcher"],
            viewer=bool(row["viewer"])
            and bool(row["external"])
            and not row["reader"]
            and not row["disabled"]
            and not row["is_crewhub_lead"]
            and not row["is_operator"]
            and not row["is_launcher"],
            maker=row["made_by"],
        )

    def touch(self, identity: AgentIdentity) -> None:
        """`last_used_at` / `last_seen_at`, written at most once a minute per key. Bookkeeping: a
        database that cannot write it never refuses the agent's request."""
        now = self._now()
        with self._touch_lock:
            last = self._touched.get(identity.fingerprint)
            if last is not None and now - last < LAST_USED_TOUCH_S:
                return
            self._touched[identity.fingerprint] = now
        stamp = now_iso()
        try:
            with write_tx(self.db) as tx:
                if frozen_actor(lambda sql, p: tx.execute(sql, p).fetchone(), identity.id):
                    return  # a frozen identity is not even bookkept: no write of any kind
                _touch_key(tx, identity.id, identity.fingerprint, stamp)
                if (
                    not identity.builder_reader
                    and not identity.reader
                    and not identity.viewer
                    and identity.id != GATE_SYNC_AGENT
                ):  # builder, reader, viewer and gate-sync keys write only their own `last_used_at`
                    _touch_agent(tx, identity.id, stamp)
        except sqlite3.Error:
            log.exception("The last use of a key could not be written")

    def identity_frozen(self, principal_id: str, request_message: str | None = None) -> bool:
        """An identity migration is running and `principal_id` is one of its two principals (AG8a).

        The early fast-fail of a request; the gate is `frozen_guard`, in the write transaction."""
        return frozen_actor(self.db.query_one, principal_id, request_message)

    # -- registry --------------------------------------------------------------------
    def register(self, agent: str, key: str, *, scope: str = "agent") -> str:
        """Store the digest of `key` for `agent`; returns the fingerprint. Idempotent for the
        same agent. A revoked key is never revived; a key of another agent is refused."""
        if scope not in {"agent", "admin"}:
            raise AgentKeyError("unknown key scope")
        key = key.strip()
        if not KEY_RE.match(key):
            raise AgentKeyError("the key file does not hold a key of the form chl_ + 43 characters")
        return self.register_digest(agent, key_digest(key), scope=scope)

    def register_digest(
        self,
        agent: str,
        digest: str,
        *,
        scope: str = "agent",
        human_session: bool = False,
        expect_viewer: bool | None = None,
        made_by: str | None = None,
    ) -> str:
        """`register` for a key that was made on another machine or in another process and is
        never shown here (CL-43 O6c): only the sha256 digest arrives. Same rules, same answer.

        `human_session` (CL-314): True only from the route that registered it after `require_admin`
        proved a human admin session. An EXTERNAL bot's key is made by the owner in the web, in the
        browser: without it (the host tool `crewhub-agents register`, `register()` with a key file,
        any other caller) an external agent is refused here, at the lowest shared function.

        `expect_viewer` (CL-494 F3): what the caller believes the agent is (a viewer, or not).
        Checked HERE, in the write transaction, against the stored flag by the agent's id: an
        agent that is not what the dialog showed (changed, removed and made again since) gets no
        key, and a viewer must be enabled."""
        if scope not in {"agent", "admin"}:
            raise AgentKeyError("unknown key scope")
        if not DIGEST_RE.fullmatch(digest):
            raise AgentKeyError("the digest is not a sha256 hex digest")
        fingerprint = fingerprint_of(digest)
        with write_tx(self.db) as tx:
            if (
                tx.execute("SELECT 1 FROM agents WHERE principal_id = ?", (agent,)).fetchone()
                is None
            ):
                raise AgentKeyError(
                    f"unknown agent {agent!r} (add it to the seed folder's agents.yaml)"
                )
            if (
                tx.execute(
                    "SELECT 1 FROM agents WHERE principal_id = ? AND successor_id IS NOT NULL",
                    (agent,),
                ).fetchone()
                is not None
            ):
                raise AgentKeyError(f"agent {agent!r} was renamed: register keys for its successor")
            if (
                expect_viewer is not None
                and tx.execute(
                    "SELECT 1 FROM agents WHERE principal_id = ? AND viewer = ?"
                    " AND (viewer = 0 OR (external = 1 AND disabled = 0))",
                    (agent, int(expect_viewer)),
                ).fetchone()
                is None
            ):
                raise AgentKeyError(
                    f"{agent} is not what this screen showed (a viewer, or not; it was changed"
                    " or made again): reload and look at it before a key is made"
                )
            if (
                not human_session
                and tx.execute(
                    "SELECT 1 FROM agents WHERE principal_id = ? AND external = 1", (agent,)
                ).fetchone()
            ):
                raise AgentKeyError("an external bot's key is made by the owner in the web")
            if scope == "admin":
                from crewhub_loops.domain.agent_validation import owner_problem
                from crewhub_loops.settings import Settings

                if owner_problem(tx, Settings().owner_user_id) is not None:
                    raise AgentKeyError("admin keys require an enabled human admin owner")
                eligible = tx.execute(
                    "SELECT 1 FROM agents WHERE principal_id = ?"
                    " AND disabled = 0 AND is_crewhub_lead = 1",
                    (agent,),
                ).fetchone()
                if eligible is None:
                    raise AgentKeyError("admin keys require the enabled crewhub lead")
            existing = tx.execute(
                "SELECT agent_id, revoked_at, scope FROM agent_keys WHERE digest = ?", (digest,)
            ).fetchone()
            if existing is not None:
                if existing["scope"] != scope:
                    raise AgentKeyError("a key scope cannot change")
                if existing["agent_id"] != agent:
                    raise AgentKeyError("this key is already registered for another agent")
                if existing["revoked_at"] is not None:
                    raise AgentKeyError(f"key {fingerprint} was revoked; generate a new key")
                return fingerprint
            _add_key(tx, agent, fingerprint, digest, scope, made_by)
            if scope == "admin":
                from crewhub_loops.domain import audit

                audit.record(
                    tx,
                    actor_id="system",
                    action="keys.register",
                    target_id=agent,
                    evidence={"fingerprint": fingerprint, "scope": scope},
                    outcome="registered",
                )
        return fingerprint

    def revoke(
        self, agent: str, fingerprint: str | None = None, *, actor_id: str = "system"
    ) -> list[str]:
        """Revoke one key (or every live key) of `agent`; returns the fingerprints revoked now.

        Already revoked keys keep their first `revoked_at`. Unknown agent or fingerprint raises.
        Every key revoked NOW leaves an audit row `keys.revoke` (fingerprint, scope) in the same
        transaction, as a registration does (CL-243); without it the key still ends
        (`taking_away.aside`). `actor_id` is the caller (`system`: the operator tool on the host).
        """
        fault_record.ends_access()
        with write_tx(self.db) as tx:
            return revoke_keys_in_tx(
                tx, agent, fingerprint, actor_id=actor_id, history_needed=False
            )

    def list_agents(self, *, with_keys: bool) -> list[AgentRow]:
        from crewhub_loops.domain.hosts import (
            FOLDERS_ONLY_LABEL,
        )  # late: the domain imports this module

        keys: dict[str, list[AgentKeyRow]] = {}
        if with_keys:
            for r in self.db.query(
                "SELECT agent_id, fingerprint, created_at, revoked_at, last_used_at, scope"
                " FROM agent_keys ORDER BY created_at, fingerprint"
            ):
                keys.setdefault(r["agent_id"], []).append(
                    AgentKeyRow(
                        r["fingerprint"],
                        r["created_at"],
                        r["revoked_at"],
                        r["last_used_at"],
                        r["scope"],
                    )
                )
        return [
            AgentRow(
                id=r["id"],
                display_name=r["display_name"],
                role=r["role"],
                herdr_session=r["herdr_session"],
                disabled=bool(r["disabled"]),
                last_seen_at=r["last_seen_at"],
                keys=keys.get(r["id"], []),
                terminal=bool(r["terminal"]),
            )
            for r in self.db.query(
                "SELECT p.id, p.display_name, a.role, a.herdr_session, a.disabled, a.last_seen_at,"
                " EXISTS (SELECT 1 FROM agent_lanes l JOIN hosts h ON h.id = l.host_id"
                "  WHERE l.agent_id = p.id AND l.lifecycle = 'fixed' AND l.pane IS NOT NULL"
                "  AND h.is_local = 1 AND h.disabled = 0 AND h.label <> ?"
                "  AND EXISTS (SELECT 1 FROM host_keys k"
                "   WHERE k.host_id = h.id AND k.revoked_at IS NULL)"
                " ) AS terminal"
                " FROM agents a JOIN principals p ON p.id = a.principal_id"
                " ORDER BY p.created_at, p.id",
                (FOLDERS_ONLY_LABEL,),
            )
        ]

    def get_agent(self, agent: str, *, with_keys: bool) -> AgentRow | None:
        return next((a for a in self.list_agents(with_keys=with_keys) if a.id == agent), None)

    def update_agent(self, agent: str, *, disabled: bool | None, herdr_session: str | None) -> bool:
        with write_tx(self.db) as tx:
            row = tx.execute(
                "SELECT disabled FROM agents WHERE principal_id = ?", (agent,)
            ).fetchone()
            if row is None:
                return False
            if (
                disabled is False
                and tx.execute(
                    "SELECT 1 FROM agents WHERE principal_id = ? AND successor_id IS NOT NULL",
                    (agent,),
                ).fetchone()
            ):
                from crewhub_loops.api.errors import ApiError

                raise ApiError(
                    "agent_renamed",
                    f"{agent} was renamed and cannot be switched on again",
                    status=409,
                )
            if disabled is not None:
                if disabled:
                    from crewhub_loops.domain.deliveries import settle_pending_of_external

                    settle_pending_of_external(tx, agent)  # CL-314
                set_disabled_in_tx(tx, agent, disabled)
                from crewhub_loops.domain.request_ends import agent_switched

                if bool(row["disabled"]) != disabled:
                    agent_switched(tx, agent, on=not disabled)
                from crewhub_loops.domain.lead_triage import follow_agent

                follow_agent(tx, agent, actor_id="system", action=IDENTITY)
            if herdr_session is not None:
                set_session_in_tx(tx, agent, herdr_session)
        return True
