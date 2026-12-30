"""The first-start setup token and the setup state in `meta` (CL-43 O2a, PLAN-onboarding §2.1).

The token is 256 bits, valid 24 hours, single use. Only its sha256 digest and its expiry are stored
(`meta.setup_token_digest`, `meta.setup_token_expires_at`). The plain token exists in the output of
`crewhub-setup-token` once and in the form the admin pastes it into: never in a URL, a log, an error
or an audit row (this module logs that a token was issued and when it expires, nothing else).
"""

import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import sys

from crewhub_loops.auth.store import SetupClosedError
from crewhub_loops.auth.token_shapes import TOKEN_BODY, TOKEN_PREFIXES
from crewhub_loops.db.connection import Database
from crewhub_loops.timeutil import iso_after, now_iso

log = logging.getLogger(__name__)

STATE = "setup_state"
DIGEST = "setup_token_digest"
EXPIRES = "setup_token_expires_at"
COMPLETED_AT = "setup_completed_at"
COMPLETED_BY = "setup_completed_by"

TOKEN_PREFIX = TOKEN_PREFIXES["setup_code"]  # chs_: a format marker, not a secret
TOKEN_RE = re.compile(f"{TOKEN_PREFIX}{TOKEN_BODY}")
TOKEN_TTL_S = 24 * 3600
# the desktop app's `setup-code` helper: the code goes to the window at once, so it lives minutes
DESKTOP_TTL_S = 10 * 60
EXIT_CLOSED = 3


def digest_of(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def digests_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def get(reader: Database | sqlite3.Connection, key: str) -> str | None:
    sql, params = "SELECT value FROM meta WHERE key = ?", (key,)
    row = (
        reader.query_one(sql, params)
        if isinstance(reader, Database)
        else reader.execute(sql, params).fetchone()
    )
    return None if row is None else str(row[0])


def put(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, now_iso()),
    )


def delete(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM meta WHERE key = ?", (key,))


def has_user(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def is_open(reader: Database | sqlite3.Connection) -> bool:
    return get(reader, STATE) == "open"


def issue(db: Database, ttl_s: int = TOKEN_TTL_S) -> tuple[str, str]:
    """A new token while setup is open: replaces the digest and the expiry (a rotation), returns
    `(token, expires_at)`. Raises `SetupClosedError` otherwise. One `BEGIN IMMEDIATE`. `ttl_s` is
    how long it is valid (24 hours for the installers; the desktop app asks for ten minutes)."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    expires = iso_after(ttl_s)
    with db.write() as conn:
        if not is_open(conn) or has_user(conn):
            raise SetupClosedError
        rotated = get(conn, DIGEST) is not None
        put(conn, DIGEST, digest_of(token))
        put(conn, EXPIRES, expires)
    log.info("setup: token %s, expires %s", "rotated" if rotated else "issued", expires)
    return token, expires


def revoke(db: Database) -> bool:
    """Drop an outstanding token (its digest and its expiry), whatever its age. True when there was
    one. The desktop app's `serve` calls this at EVERY start before it listens, so a code that was
    ever shown (a URL fragment, a terminal) is worthless after the program that showed it is gone;
    the start then issues the one code that is valid for it. Nothing else of the setup state
    moves."""
    with db.write() as conn:
        had = get(conn, DIGEST) is not None or get(conn, EXPIRES) is not None
        if had:
            delete(conn, DIGEST)
            delete(conn, EXPIRES)
    if had:
        log.info("setup: an outstanding token was revoked")
    return had


def main(argv: list[str] | None = None) -> int:
    """`crewhub-setup-token`: issue or rotate the token and print it once on stdout (the host CLI
    reads it from there). Closed setup: exit 3, naming the recovery path."""
    from crewhub_loops.auth.cli_common import close_db, open_db

    db = open_db()
    try:
        token, expires = issue(db)
    except SetupClosedError:
        print(
            "setup is closed; to set or reset a password use: crewhub-users set-password <id>",
            file=sys.stderr,
        )
        return EXIT_CLOSED
    finally:
        close_db(db)
    print(token)
    print(f"expires {expires}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
