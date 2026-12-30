"""Host keys (CL-43 O3a, PLAN-crewhub-loops-onboarding §3.1): enrol, check, revoke (digests only).

A host is a machine that reports what is installed on it; it is not an agent. Its key is `chh_` + 43
urlsafe characters. The machine makes the key, keeps it (0400) and sends the server its sha256
DIGEST only (`crewhub-hosts enroll --digest-stdin`): the key itself never reaches the server, the
database, a log line or an error message. A host key opens exactly one route
(`PUT /api/hosts/{its own id}/report`,
see `api/security.py`); it can never authorize control, an action or a folder root.
"""

import hmac
import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from crewhub_loops.auth.agents import FINGERPRINT_LEN, MAX_BEARER_LEN, fingerprint_of, key_digest
from crewhub_loops.auth.token_shapes import TOKEN_BODY, TOKEN_PREFIXES
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import INSERT, UPDATE, Entry, authorize
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso

HOST_KEY_PREFIX = TOKEN_PREFIXES["host_key"]  # chh_
HOST_KEY_RE = re.compile(f"^{HOST_KEY_PREFIX}{TOKEN_BODY}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
FINGERPRINT_RE = re.compile(rf"^[0-9a-f]{{{FINGERPRINT_LEN}}}$")
# CL-768 line 5: the one sentence for a key of another computer (the 403 `host_not_local`) and,
# with the count, the API's start line. No label, no id (labels are host names).
NOT_LOCAL = (
    "crewhub runs on this computer only: other computers recorded in this install are no longer"
    " used, and their keys open nothing"
)
NOT_LOCAL_COUNT = (
    "crewhub runs on this computer only: {n} other computer(s) recorded in this install are no"
    " longer used, and their keys open nothing"
)
NOT_LOCAL_ENROLL = (
    "crewhub works with one computer: a new host is enrolled only as this install's own"
    " computer (--local)"
)


def _audit(tx: Tx, **fields: Any) -> None:
    """The audit row of an enrolment or a revocation (imported late: `auth.deps` imports us)."""
    from crewhub_loops.domain import audit

    audit.record(tx, **fields)


def _add_host(tx: Tx, host_id: str, label: str, is_local: bool, now: str) -> None:
    with authorize(tx, IDENTITY, (Entry("hosts", INSERT, host_id),)):
        tx.execute(
            "INSERT INTO hosts (id, label, is_local, created_at) VALUES (?, ?, ?, ?)",
            (host_id, label, int(is_local), now),
        )


def _add_key(tx: Tx, host_id: str, fingerprint: str, digest: str, now: str) -> None:
    with authorize(tx, IDENTITY, (Entry("host_keys", INSERT, host_id, fingerprint),)):
        tx.execute(
            "INSERT INTO host_keys (fingerprint, host_id, digest, created_at) VALUES (?, ?, ?, ?)",
            (fingerprint, host_id, digest, now),
        )


def _revoke_key(tx: Tx, host_id: str, fingerprint: str) -> None:
    revoked = Entry("host_keys", UPDATE, host_id, fingerprint, frozenset({"revoke"}))
    with authorize(tx, IDENTITY, (revoked,)):
        tx.execute(
            "UPDATE host_keys SET revoked_at = ? WHERE host_id = ? AND fingerprint = ?",
            (now_iso(), host_id, fingerprint),
        )


class HostKeyError(Exception):
    """Enrolment or revocation refused; the message is safe to print (never holds a key)."""


@dataclass(frozen=True)
class HostIdentity:
    id: str
    label: str
    disabled: bool
    fingerprint: str
    is_local: bool = False  # CL-768: only this computer passes `require_host` (fails closed)


def host_key_digest(key: str) -> str:
    return key_digest(key)


class HostKeys:
    def __init__(self, db: Database) -> None:
        self.db = db

    def lookup(self, key: str) -> HostIdentity | None:
        """The host owning a live (not revoked) key, or `None` for anything else. A disabled host IS
        returned (the caller answers 403)."""
        if len(key) > MAX_BEARER_LEN or not HOST_KEY_RE.match(key):
            return None
        digest = host_key_digest(key)
        row = self.db.query_one(
            "SELECT k.digest, k.fingerprint, h.id, h.label, h.disabled, h.is_local"
            " FROM host_keys k JOIN hosts h ON h.id = k.host_id"
            " WHERE k.digest = ? AND k.revoked_at IS NULL",
            (digest,),
        )
        if row is None or not hmac.compare_digest(row["digest"], digest):
            return None
        return HostIdentity(
            id=row["id"],
            label=row["label"],
            disabled=bool(row["disabled"]),
            fingerprint=row["fingerprint"],
            is_local=bool(row["is_local"]),
        )

    def enroll(self, label: str, digest: str, *, local: bool = False) -> tuple[str, str, bool]:
        """Store the digest of a host's key under `label`; returns (host id, fingerprint, created).

        Idempotent for the same digest and label. A revoked key is never revived (a new key means a
        new enrolment); a digest of another label, a taken label and a second local host are
        refused. CL-768 (one device): a NEW host is enrolled only as the local host; a recorded
        host keeps its recovery (a new key under its label once all its keys are revoked)."""
        digest = digest.strip().lower()
        if not DIGEST_RE.match(digest):
            raise HostKeyError("the digest must be 64 hexadecimal characters (sha256 of the key)")
        if not LABEL_RE.match(label):
            raise HostKeyError("the label is 1-64 characters: letters, digits, space, . _ -")
        fingerprint = fingerprint_of(digest)
        with write_tx(self.db) as tx:
            existing = tx.execute(
                "SELECT k.revoked_at, h.id, h.label FROM host_keys k"
                " JOIN hosts h ON h.id = k.host_id"
                " WHERE k.digest = ?",
                (digest,),
            ).fetchone()
            if existing is not None:
                if existing["revoked_at"] is not None:
                    raise HostKeyError(f"key {fingerprint} was revoked; make a new key")
                if existing["label"] != label:
                    raise HostKeyError("this key is already enrolled under another label")
                if (
                    local
                    and not tx.execute(
                        "SELECT is_local FROM hosts WHERE id = ?", (existing["id"],)
                    ).fetchone()["is_local"]
                ):
                    raise HostKeyError(f"host {label!r} is not the local host")
                return existing["id"], fingerprint, False
            host = tx.execute("SELECT id, is_local FROM hosts WHERE label = ?", (label,)).fetchone()
            if host is not None:
                # Recovery: a host whose keys are ALL revoked gets a new key under the same label
                # (and stays local if it was); a host with a live key keeps it until it is revoked.
                if tx.execute(
                    "SELECT 1 FROM host_keys WHERE host_id = ? AND revoked_at IS NULL",
                    (host["id"],),
                ).fetchone():
                    raise HostKeyError(
                        f"a host called {label!r} has a live key: revoke it first (Settings)"
                    )
                if local and not host["is_local"]:
                    raise HostKeyError(f"host {label!r} is not the local host")
                _add_key(tx, host["id"], fingerprint, digest, now_iso())
                _audit(
                    tx,
                    actor_id="system",
                    action="hosts.enroll",
                    target_id=host["id"],
                    evidence={"fingerprint": fingerprint, "local": bool(host["is_local"])},
                    outcome="enrolled",
                )
                return host["id"], fingerprint, True
            if not local:
                raise HostKeyError(NOT_LOCAL_ENROLL)
            if tx.execute("SELECT 1 FROM hosts WHERE is_local = 1").fetchone():
                raise HostKeyError("the local host is already enrolled")
            host_id = new_id(PREFIXES["host"])
            now = now_iso()
            try:
                _add_host(tx, host_id, label, local, now)
                _add_key(tx, host_id, fingerprint, digest, now)
            except sqlite3.IntegrityError:
                raise HostKeyError("this key or label is already enrolled") from None
            _audit(
                tx,
                actor_id="system",
                action="hosts.enroll",
                target_id=host_id,
                evidence={"fingerprint": fingerprint, "local": bool(local)},
                outcome="enrolled",
            )
        return host_id, fingerprint, True

    def revoke(self, host_id: str, fingerprint: str, *, actor_id: str) -> bool:
        """Revoke one key of a host; True when it was live (a repeat is a no-op, never an error).
        Unknown host or a fingerprint of another host raises `HostKeyError`."""
        with write_tx(self.db) as tx:
            row = tx.execute(
                "SELECT revoked_at FROM host_keys WHERE host_id = ? AND fingerprint = ?",
                (host_id, fingerprint),
            ).fetchone()
            if row is None:
                raise HostKeyError("unknown host key")
            if row["revoked_at"] is not None:
                return False
            _revoke_key(tx, host_id, fingerprint)
            _audit(
                tx,
                actor_id=actor_id,
                action="hosts.revoke",
                target_id=host_id,
                evidence={"fingerprint": fingerprint},
                outcome="revoked",
            )
        return True
