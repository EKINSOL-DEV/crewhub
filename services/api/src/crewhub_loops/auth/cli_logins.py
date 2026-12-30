"""The owner's terminal login (CL-246 + CL-269; design: the CL-246 + CL-269 design note, v3).

The owner makes a CODE in Settings (a signed-in session, a password), types it in their own
terminal and the terminal gets a LOGIN: a token `chp_` of at most an hour that ends with the web
session that issued the code. A login is NOT a person and NOT an agent: it resolves to the
principal kind `pairing`, which no existing route accepts (`api/security.py` refuses it before any
route, `current_principal` again), and which can only submit requests the owner approves (a later
slice). Nothing here renews anything: the expiry is written once and a trigger keeps it, and the
issuing session is read WITHOUT touching it (`resolve_session` extends a browser session).

The code is `AAAA-BBBB-BBBB`: a 4-character public challenge id and an 8-character secret
(31 letters and digits without 0 O 1 I L, about 40 bits). A wrong secret counts against THAT code
(five burn it); an unknown or used code counts against a restart-safe global budget. Every
failure answers the same sentence.
"""

import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import ended_sessions
from crewhub_loops.auth.agents import fingerprint_of, key_digest
from crewhub_loops.auth.token_shapes import TOKEN_BODY, TOKEN_PREFIXES
from crewhub_loops.db.connection import Database
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso, utcnow

LOGIN_PREFIX = TOKEN_PREFIXES["terminal_login"]  # chp_
LOGIN_RE = re.compile(f"^{LOGIN_PREFIX}{TOKEN_BODY}$")
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0 O 1 I L
CHALLENGE_LEN = 4
SECRET_LEN = 8
CODE_RE = re.compile(rf"^[{ALPHABET}]{{{CHALLENGE_LEN + SECRET_LEN}}}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._@-]{0,63}$")
CODE_TTL = timedelta(minutes=5)
LOGIN_TTL = timedelta(minutes=60)
MAX_OPEN_CODES = 3
MAX_CODES_PER_MINUTE = 5
MAX_ATTEMPTS = 5
FAILURE_WINDOW_MIN = 10
FAILURE_BUDGET = 30
LAST_USED_TOUCH_S = 60.0
GENERIC = "That code is not valid. Make a new one in Settings."

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LoginIdentity:
    id: str
    user_id: str  # the owner this login speaks for: a binding, never the login's own id
    session_id: str
    label: str
    fingerprint: str
    expires_at: str
    last_used_at: str | None


def _audit(conn: sqlite3.Connection, **fields: Any) -> None:
    from crewhub_loops.domain import audit
    from crewhub_loops.domain.tx import Tx

    audit.record(Tx(conn), **fields)


_PAIRING_LOOKING = re.compile(r"^\s*bearer\s+chp_", re.IGNORECASE)


def looks_like_pairing_credential(authorization: str) -> bool:
    """ONE rule for the middleware and the resolver: any Authorization value that is a Bearer
    credential starting `chp_`, however it is spaced or cased, is a terminal login's (or a bad try
    at one) and is held to the pairing allowlist. A canonical token is `Bearer chp_<43>`."""
    return _PAIRING_LOOKING.match(authorization) is not None


def normalise_code(text: str) -> str | None:
    """Upper case, dashes and spaces dropped; `None` when it is not a code at all."""
    plain = re.sub(r"[\s-]", "", text).upper()
    return plain if CODE_RE.fullmatch(plain) else None


def session_alive(conn: sqlite3.Connection, session_id: str, user_id: str) -> sqlite3.Row | None:
    """The session row if it exists, is the user's and has not expired. READ-ONLY on purpose: the
    login must not renew the browser session it hangs on (`AuthService.resolve_session` does)."""
    if ended_sessions.is_ended(session_id):
        return None
    row = conn.execute(
        "SELECT token_hash, user_id, expires_at FROM sessions WHERE token_hash = ?", (session_id,)
    ).fetchone()
    if row is None or row["user_id"] != user_id:
        return None
    try:
        if parse_iso(row["expires_at"]) <= utcnow():
            return None
    except ValueError:
        return None
    return row  # type: ignore[no-any-return]


def _owner_ok(
    conn: sqlite3.Connection, user_id: str, owner_user_id: str, cred_version: int | None = None
) -> bool:
    """The owner is still the enabled admin and, when a version is given, the credential has not
    changed since: a password change or a disablement bumps `users.cred_version`. CL-752: and the
    one owner check (`owner_problem`) says the id is an owner at all (never an id in NOT_OWNERS)."""
    from crewhub_loops.domain.agent_validation import owner_problem
    from crewhub_loops.domain.tx import Tx

    row = conn.execute(
        "SELECT role, disabled, cred_version FROM users WHERE principal_id = ?", (user_id,)
    ).fetchone()
    return (
        row is not None
        and user_id == owner_user_id
        and row["role"] == "admin"
        and not row["disabled"]
        and (cred_version is None or row["cred_version"] == cred_version)
        and owner_problem(Tx(conn), user_id) != "reserved"  # CL-752: only the new reason
    )


def _end_requests(
    conn: sqlite3.Connection, *, login_id: str | None = None, user_id: str | None = None
) -> None:
    """A login that ends takes its open requests and any open pane continuation with it."""
    column, value = ("login_id", login_id) if login_id is not None else ("user_id", user_id)
    conn.execute(
        f"UPDATE owner_requests SET state = 'expired' WHERE {column} = ?"  # noqa: S608
        " AND state IN ('pending', 'approved')",
        (value,),
    )
    conn.execute(
        f"UPDATE owner_requests SET pane_state = 'void' WHERE {column} = ?"  # noqa: S608
        " AND pane_state = 'open'",
        (value,),
    )


def _secret_digest(challenge: str, secret: str) -> str:
    return hashlib.sha256(f"{challenge}:{secret}".encode()).hexdigest()


class CliLogins:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._touched: dict[str, float] = {}

    # -- the code (the owner's browser) ----------------------------------------------------------
    def create_code(
        self, user_id: str, session_id: str, owner_user_id: str, *, cred_version: int | None = None
    ) -> tuple[str, str, str]:
        """`(code id, the code to show once, expires_at)` for the owner's live session.
        `cred_version` is the credential version the password was just proved under: if the
        credential changed since (read in THIS transaction) no code is made. The code carries the
        version it was made under, whatever the caller passed."""
        now = utcnow()
        with self.db.write() as conn:
            if not _owner_ok(conn, user_id, owner_user_id) or (
                session_alive(conn, session_id, user_id) is None
            ):
                raise ApiError(
                    "owner_only", "Only the signed-in owner makes a login code", status=403
                )
            if not _owner_ok(conn, user_id, owner_user_id, cred_version):
                raise ApiError(
                    "credential_changed", "Your password changed meanwhile: try again", status=409
                )
            version = conn.execute(
                "SELECT cred_version FROM users WHERE principal_id = ?", (user_id,)
            ).fetchone()["cred_version"]
            stamp = to_iso(now)
            # a lapsed code is revoked first: its challenge is free and it no longer counts as open
            conn.execute(
                "UPDATE cli_login_codes SET revoked_at = ? WHERE redeemed_at IS NULL"
                " AND revoked_at IS NULL AND expires_at <= ?",
                (stamp, stamp),
            )
            open_codes = conn.execute(
                "SELECT count(*) AS n FROM cli_login_codes WHERE user_id = ?"
                " AND redeemed_at IS NULL AND revoked_at IS NULL",
                (user_id,),
            ).fetchone()["n"]
            recent = conn.execute(
                "SELECT count(*) AS n FROM cli_login_codes WHERE user_id = ? AND created_at > ?",
                (user_id, to_iso(now - timedelta(minutes=1))),
            ).fetchone()["n"]
            if open_codes >= MAX_OPEN_CODES or recent >= MAX_CODES_PER_MINUTE:
                raise ApiError("too_many_codes", "Wait a little, or use or revoke an open code")
            for _ in range(20):
                challenge = "".join(secrets.choice(ALPHABET) for _ in range(CHALLENGE_LEN))
                if not conn.execute(
                    "SELECT 1 FROM cli_login_codes WHERE challenge = ? AND redeemed_at IS NULL"
                    " AND revoked_at IS NULL",
                    (challenge,),
                ).fetchone():
                    break
            else:  # pragma: no cover - 31^4 challenges, at most three open
                raise ApiError("too_many_codes", "Try again")
            secret = "".join(secrets.choice(ALPHABET) for _ in range(SECRET_LEN))
            ident = new_id(PREFIXES["cli_login_code"])
            expires = to_iso(now + CODE_TTL)
            conn.execute(
                "INSERT INTO cli_login_codes (id, challenge, secret_digest, user_id, session_id,"
                " cred_version, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ident,
                    challenge,
                    _secret_digest(challenge, secret),
                    user_id,
                    session_id,
                    version,
                    stamp,
                    expires,
                ),
            )
            _audit(
                conn, actor_id=user_id, action="cli_login.code_created", target_id=ident,
                outcome="created", evidence={"codeId": ident},
            )  # fmt: skip
        return ident, f"{challenge}-{secret[:4]}-{secret[4:]}", expires

    # -- redeeming the code (the terminal; the only unauthenticated step) -----------------------
    def _budget_spent(self, conn: sqlite3.Connection) -> bool:
        floor = to_iso(utcnow() - timedelta(minutes=FAILURE_WINDOW_MIN))[:16]
        row = conn.execute(
            "SELECT COALESCE(SUM(n), 0) AS n FROM cli_login_failures WHERE bucket >= ?", (floor,)
        ).fetchone()
        return bool(row["n"] >= FAILURE_BUDGET)

    def redeem(self, code_text: str, label: str, owner_user_id: str) -> tuple[str, str, str]:
        """`(login id, the token, expires_at)`; the token is shown ONCE (only its digest is kept).

        ONE transaction does the budget admission, the code attempt and the failure accounting, so
        concurrent callers cannot all pass admission before a failure is counted. A CORRECT code is
        accepted even when the global budget is spent (a stranger cannot lock the owner out by
        sending wrong codes: guessing is bounded by the five tries of each code, and a correct
        secret cannot be forged); a WRONG one is then answered 429 instead of 401. Every other
        refusal is the same sentence."""
        if LABEL_RE.fullmatch(label) is None:
            raise ApiError("validation_error", "The terminal name is not plain", {"field": "label"})
        code = normalise_code(code_text)
        outcome = "bad"
        token = login_id = expires = ""
        with self.db.write() as conn:
            now = utcnow()
            stamp = to_iso(now)
            spent = self._budget_spent(conn)
            row = None
            challenge = secret = ""
            if code is not None:
                challenge, secret = code[:CHALLENGE_LEN], code[CHALLENGE_LEN:]
                row = conn.execute(
                    "SELECT * FROM cli_login_codes WHERE challenge = ? AND redeemed_at IS NULL"
                    " AND revoked_at IS NULL",
                    (challenge,),
                ).fetchone()
            if row is not None and row["expires_at"] <= stamp:
                conn.execute(
                    "UPDATE cli_login_codes SET revoked_at = ? WHERE id = ?", (stamp, row["id"])
                )
                row = None
            right = row is not None and hmac.compare_digest(
                row["secret_digest"], _secret_digest(challenge, secret)
            )
            if row is not None and right:
                session = session_alive(conn, row["session_id"], row["user_id"])
                if session is not None and _owner_ok(
                    conn, row["user_id"], owner_user_id, row["cred_version"]
                ):
                    expires = min(to_iso(now + LOGIN_TTL), session["expires_at"])
                    token = LOGIN_PREFIX + secrets.token_urlsafe(32)
                    digest = key_digest(token)
                    login_id = new_id(PREFIXES["cli_login"])
                    used = conn.execute(
                        "UPDATE cli_login_codes SET redeemed_at = ? WHERE id = ?"
                        " AND redeemed_at IS NULL AND revoked_at IS NULL",
                        (stamp, row["id"]),
                    )
                    if used.rowcount == 1:
                        conn.execute(
                            "INSERT INTO cli_logins (id, digest, fingerprint, user_id, session_id,"
                            " code_id, cred_version, label, created_at, expires_at)"
                            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                login_id, digest, fingerprint_of(digest), row["user_id"],
                                row["session_id"], row["id"], row["cred_version"], label, stamp,
                                expires,
                            ),
                        )  # fmt: skip
                        _audit(
                            conn, actor_id=row["user_id"], action="cli_login.redeemed",
                            target_id=login_id, outcome="created",
                            evidence={"loginId": login_id, "codeId": row["id"]},
                        )  # fmt: skip
                        outcome = "ok"
            if outcome != "ok":
                # the failure is counted in THIS transaction; a wrong secret burns its own code.
                # Once the budget is spent a wrong try writes NOTHING more to the failure table
                # (the cheapest bound on database work that does not lock the owner out): what
                # remains is the per-code attempt counter, which stops at five per live code.
                if not spent:
                    conn.execute(
                        "INSERT INTO cli_login_failures (bucket, n) VALUES (?, 1)"
                        " ON CONFLICT(bucket) DO UPDATE SET n = n + 1",
                        (stamp[:16],),
                    )
                    conn.execute(
                        "DELETE FROM cli_login_failures WHERE bucket < ?",
                        (to_iso(now - timedelta(hours=1))[:16],),
                    )
                if row is not None and not right:
                    attempts = row["attempts"] + 1
                    conn.execute(
                        "UPDATE cli_login_codes SET attempts = ?, revoked_at = ? WHERE id = ?",
                        (attempts, stamp if attempts >= MAX_ATTEMPTS else None, row["id"]),
                    )
                    if attempts >= MAX_ATTEMPTS:  # one audit row per BURNT code, never per try
                        _audit(
                            conn, actor_id=row["user_id"], action="cli_login.code_failed",
                            target_id=row["id"], outcome="burnt", evidence={"codeId": row["id"]},
                        )  # fmt: skip
                if not spent and self._budget_spent(conn):  # the moment the budget runs out
                    _audit(
                        conn, actor_id=owner_user_id, action="cli_login.code_failed",
                        target_id="budget", outcome="limited", evidence={"count": FAILURE_BUDGET},
                    )  # fmt: skip
                outcome = "limited" if spent else "bad"
        if outcome == "limited":
            raise ApiError(
                "too_many_attempts",
                "Too many wrong codes, try again later",
                headers={"Retry-After": str(FAILURE_WINDOW_MIN * 60)},
            )
        if outcome != "ok":
            raise ApiError("code_invalid", GENERIC)
        return login_id, token, expires

    # -- the login (the terminal) ----------------------------------------------------------------
    def lookup(self, token: str, owner_user_id: str) -> LoginIdentity | None:
        """The live login for `token`, or `None` for anything else. Live = not revoked, not expired,
        its issuing session still alive and the owner still an enabled admin; read from the
        database on EVERY call. A login whose session or owner is gone is revoked on the spot."""
        if not LOGIN_RE.fullmatch(token):
            return None
        digest = key_digest(token)
        with self.db.write() as conn:
            row = conn.execute("SELECT * FROM cli_logins WHERE digest = ?", (digest,)).fetchone()
            if row is None or not hmac.compare_digest(row["digest"], digest):
                return None
            if row["revoked_at"] is not None or row["expires_at"] <= now_iso():
                return None
            if session_alive(conn, row["session_id"], row["user_id"]) is None or not _owner_ok(
                conn, row["user_id"], owner_user_id, row["cred_version"]
            ):
                conn.execute(
                    "UPDATE cli_logins SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                    (now_iso(), row["id"]),
                )
                _end_requests(conn, login_id=row["id"])
                _audit(
                    conn, actor_id=row["user_id"], action="cli_login.ended", target_id=row["id"],
                    outcome="ended", evidence={"loginId": row["id"]},
                )  # fmt: skip
                return None
        return LoginIdentity(
            id=row["id"], user_id=row["user_id"], session_id=row["session_id"], label=row["label"],
            fingerprint=row["fingerprint"], expires_at=row["expires_at"],
            last_used_at=row["last_used_at"],
        )  # fmt: skip

    def touch(self, login: LoginIdentity) -> None:
        """`last_used_at`, at most once a minute. Bookkeeping only: it never moves the expiry, and a
        database that cannot write it never refuses the request."""
        import time

        now = time.monotonic()
        last = self._touched.get(login.id)
        if last is not None and now - last < LAST_USED_TOUCH_S:
            return
        self._touched[login.id] = now
        try:
            with self.db.write() as conn:
                conn.execute(
                    "UPDATE cli_logins SET last_used_at = ? WHERE id = ? AND revoked_at IS NULL",
                    (now_iso(), login.id),
                )
        except sqlite3.Error:
            log.exception("cli logins: the last use of a login could not be written")

    # -- Settings (the owner's browser) ----------------------------------------------------------
    def list_logins(self, user_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, label, fingerprint, created_at, expires_at, revoked_at, last_used_at"
            " FROM cli_logins WHERE user_id = ? ORDER BY created_at DESC LIMIT 50",
            (user_id,),
        )
        return [dict(r) for r in rows]

    def revoke(self, user_id: str, login_id: str) -> bool:
        with self.db.write() as conn:
            done = conn.execute(
                "UPDATE cli_logins SET revoked_at = ? WHERE id = ? AND user_id = ?"
                " AND revoked_at IS NULL",
                (now_iso(), login_id, user_id),
            ).rowcount
            if done:
                _end_requests(conn, login_id=login_id)
                _audit(
                    conn, actor_id=user_id, action="cli_login.revoked", target_id=login_id,
                    outcome="revoked", evidence={"loginId": login_id},
                )  # fmt: skip
        return bool(done)

    def revoke_all(self, user_id: str) -> int:
        with self.db.write() as conn:
            stamp = now_iso()
            n = conn.execute(
                "UPDATE cli_logins SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (stamp, user_id),
            ).rowcount
            conn.execute(
                "UPDATE cli_login_codes SET revoked_at = ? WHERE user_id = ?"
                " AND redeemed_at IS NULL AND revoked_at IS NULL",
                (stamp, user_id),
            )
            _end_requests(conn, user_id=user_id)
            if n:
                _audit(
                    conn, actor_id=user_id, action="cli_login.revoked", target_id=user_id,
                    outcome="revoked", evidence={"count": n},
                )  # fmt: skip
        return int(n)
