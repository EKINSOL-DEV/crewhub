"""SQL for users, sessions and agent keys. Every method that writes is one `BEGIN IMMEDIATE`."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from crewhub_loops.auth import ended_sessions
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import INSERT, UPDATE, authorize, one_row
from crewhub_loops.ids import OWNER_UNSET
from crewhub_loops.timeutil import now_iso


class UserExistsError(Exception):
    pass


class LastAdminError(Exception):
    pass


class ReservedIdError(Exception):
    """CL-752: the first account's id is the built-in owner id, which names no one."""


class SetupClosedError(Exception):
    """First-start setup is not open (any more)."""


class SetupTokenError(Exception):
    """The setup token does not (or no longer) match; `expired` tells which."""

    def __init__(self, *, expired: bool) -> None:
        super().__init__("expired" if expired else "invalid")
        self.expired = expired


@dataclass(frozen=True)
class UserRow:
    id: str
    display_name: str
    role: str
    password_hash: str | None
    lang: str
    theme: str
    disabled: bool
    cred_version: int

    @property
    def has_password(self) -> bool:
        return bool(self.password_hash)


@dataclass(frozen=True)
class SessionRow:
    token_hash: str
    user_id: str
    last_seen_at: str
    expires_at: str


_USER_SQL = (
    "SELECT p.id, p.display_name, u.role, u.password_hash, u.lang, u.theme, u.disabled,"
    " u.cred_version FROM users u JOIN principals p ON p.id = u.principal_id"
)


def _user(row: sqlite3.Row) -> UserRow:
    return UserRow(
        id=row["id"],
        display_name=row["display_name"],
        role=row["role"],
        password_hash=row["password_hash"],
        lang=row["lang"],
        theme=row["theme"],
        disabled=bool(row["disabled"]),
        cred_version=row["cred_version"],
    )


def _get_user(conn: sqlite3.Connection, user_id: str) -> UserRow | None:
    row = conn.execute(f"{_USER_SQL} WHERE p.id = ?", (user_id,)).fetchone()
    return None if row is None else _user(row)


def _purge_sessions(conn: sqlite3.Connection, user_id: str, keep: str | None) -> None:
    if keep is None:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    else:
        conn.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user_id, keep))


def add_principal(tx: Tx, name: str, kind: str, display_name: str, now: str) -> None:
    with authorize(tx, IDENTITY, one_row("principals", INSERT, name)):
        tx.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, ?, ?, ?)",
            (name, kind, display_name, now),
        )


def rename_principal(tx: Tx, name: str, display_name: str) -> None:
    with authorize(tx, IDENTITY, one_row("principals", UPDATE, name, "display_name")):
        tx.execute("UPDATE principals SET display_name = ? WHERE id = ?", (display_name, name))


def add_account(tx: Tx, user_id: str, role: str, password_hash: str | None, now: str) -> None:
    with authorize(tx, IDENTITY, one_row("users", INSERT, user_id)):
        tx.execute(
            "INSERT INTO users (principal_id, role, password_hash, updated_at) VALUES (?, ?, ?, ?)",
            (user_id, role, password_hash, now),
        )


def _change_account(
    tx: Tx, user_id: str, *, role: str | None, disabled: bool | None, password_hash: str | None
) -> None:
    """Only what is given changes. A new password or a switch on or off ends the old credentials."""
    if role is not None:
        with authorize(tx, IDENTITY, one_row("users", UPDATE, user_id, "role")):
            tx.execute("UPDATE users SET role = ? WHERE principal_id = ?", (role, user_id))
    if disabled is not None:
        with authorize(tx, IDENTITY, one_row("users", UPDATE, user_id, "disabled")):
            tx.execute(
                "UPDATE users SET disabled = ? WHERE principal_id = ?", (int(disabled), user_id)
            )
    if password_hash is not None:
        _store_rehash(tx, user_id, password_hash)
    ended = password_hash is not None or disabled is not None
    columns = ("updated_at", "cred_version") if ended else ("updated_at",)
    with authorize(tx, IDENTITY, one_row("users", UPDATE, user_id, *columns)):
        tx.execute(
            "UPDATE users SET updated_at = ?, cred_version = cred_version + ?"
            " WHERE principal_id = ?",
            (now_iso(), int(ended), user_id),
        )


def _store_theme(tx: Tx, user_id: str, theme: str) -> None:
    with authorize(
        tx, (), one_row("users", UPDATE, user_id, "theme", "updated_at"), own_state=True
    ):
        tx.execute(
            "UPDATE users SET theme = ?, updated_at = ? WHERE principal_id = ?",
            (theme, now_iso(), user_id),
        )


def _store_rehash(tx: Tx, user_id: str, password_hash: str) -> None:
    with authorize(tx, IDENTITY, one_row("users", UPDATE, user_id, "password_hash")):
        tx.execute(
            "UPDATE users SET password_hash = ? WHERE principal_id = ?", (password_hash, user_id)
        )


def _set_first_password(tx: Tx, user_id: str, password_hash: str) -> bool:
    columns = ("password_hash", "cred_version", "updated_at")
    with authorize(tx, IDENTITY, one_row("users", UPDATE, user_id, *columns)):
        done = tx.execute(
            "UPDATE users SET password_hash = ?, cred_version = cred_version + 1,"
            " updated_at = ? WHERE principal_id = ? AND password_hash IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM users WHERE password_hash IS NOT NULL)",
            (password_hash, now_iso(), user_id),
        )
    return done.rowcount == 1


class AuthStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # -- users -----------------------------------------------------------------------
    def get_user(self, user_id: str) -> UserRow | None:
        row = self.db.query_one(f"{_USER_SQL} WHERE p.id = ?", (user_id,))
        return None if row is None else _user(row)

    def list_users(self) -> list[UserRow]:
        return [_user(r) for r in self.db.query(f"{_USER_SQL} ORDER BY p.created_at, p.id")]

    def any_password_set(self) -> bool:
        return self.db.query_one("SELECT 1 FROM users WHERE password_hash IS NOT NULL") is not None

    def first_admin_id(self) -> str | None:
        row = self.db.query_one(
            f"{_USER_SQL} WHERE u.role = 'admin' AND u.disabled = 0 ORDER BY p.created_at, p.id"
        )
        return None if row is None else str(row["id"])

    def create_user(
        self,
        user_id: str,
        display_name: str,
        role: str,
        password_hash: str | None = None,
        *,
        guard: Callable[[Tx], None] | None = None,
        audit: Callable[[Tx, UserRow], None] | None = None,
    ) -> UserRow:
        """`guard` runs first and `audit` last, inside the same write transaction (CL-91): a
        refusal writes nothing, and a change is never without its audit row."""
        now = now_iso()
        with write_tx(self.db) as tx:
            conn = tx.conn
            if guard is not None:
                guard(tx)
            if conn.execute("SELECT 1 FROM principals WHERE id = ?", (user_id,)).fetchone():
                raise UserExistsError(user_id)
            add_principal(tx, user_id, "user", display_name, now)
            add_account(tx, user_id, role, password_hash, now)
            created = _get_user(conn, user_id)
            assert created is not None
            if audit is not None:
                audit(tx, created)
        return created

    def complete_setup(
        self,
        *,
        token_digest: str,
        user_id: str,
        display_name: str,
        password_hash: str,
        session_hash: str,
        session_expires_at: str,
        user_agent: str | None,
        judge_id: bool = False,
    ) -> UserRow:
        """The first admin, in ONE `BEGIN IMMEDIATE` (O2a): recheck that setup is open, that the
        digest is still the one verified (a rotation may have happened while the password was
        hashed) and that it has not expired; then insert principal and user, clear the token, write
        the completion and open the session. Any refusal writes nothing."""
        from crewhub_loops.auth import setup_token as st

        with write_tx(self.db) as tx:
            conn = tx.conn
            now = now_iso()  # inside the lock: a token that expired while we waited is expired
            if not st.is_open(conn) or st.has_user(conn):
                raise SetupClosedError
            stored = st.get(conn, st.DIGEST)
            if stored is None or not st.digests_equal(stored, token_digest):
                raise SetupTokenError(expired=False)
            expires = st.get(conn, st.EXPIRES)
            if expires is None or expires <= now:
                raise SetupTokenError(expired=True)
            if conn.execute("SELECT 1 FROM principals WHERE id = ?", (user_id,)).fetchone():
                raise UserExistsError
            add_principal(tx, user_id, "user", display_name, now)
            add_account(tx, user_id, "admin", password_hash, now)
            st.delete(conn, st.DIGEST)
            st.delete(conn, st.EXPIRES)
            st.put(conn, st.STATE, "closed")
            st.put(conn, st.COMPLETED_AT, now)
            st.put(conn, st.COMPLETED_BY, user_id)
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at,"
                " user_agent) VALUES (?, ?, ?, ?, ?, ?)",
                (session_hash, user_id, now, now, session_expires_at, user_agent),
            )
            from crewhub_loops.domain.agent_validation import validate_new_name
            from crewhub_loops.domain.audit import record

            if judge_id:  # CL-681: where the audit below refuses it today
                validate_new_name(user_id, field="id")
            record(
                tx,
                actor_id="system",
                action="users.create",
                target_id=user_id,
                outcome="created",
                evidence={"role": "admin", "via": "setup"},
            )
            if (
                user_id == OWNER_UNSET
            ):  # CL-752: LAST, after every refusal of this road (rolled back)
                raise ReservedIdError
            created = _get_user(conn, user_id)
            assert created is not None
        return created

    def update_profile(
        self,
        user_id: str,
        *,
        theme: str | None,
        display_name: str | None,
        audit: Callable[[Tx, UserRow, UserRow], None] | None = None,
    ) -> UserRow | None:
        with write_tx(self.db) as tx:
            conn = tx.conn
            before = _get_user(conn, user_id)
            if before is None:
                return None
            if theme is not None:
                _store_theme(tx, user_id, theme)
            if display_name is not None:
                rename_principal(tx, user_id, display_name)
            after = _get_user(conn, user_id)
            if audit is not None and after is not None:
                audit(tx, before, after)
            return after

    def update_user(
        self,
        user_id: str,
        *,
        display_name: str | None = None,
        role: str | None = None,
        disabled: bool | None = None,
        password_hash: str | None = None,
        keep_session: str | None = None,
        new_session: tuple[str, str, str | None] | None = None,
        expected_cred_version: int | None = None,
        require_session: str | None = None,
        guard: Callable[[Tx, UserRow], None] | None = None,
        audit: Callable[[Tx, UserRow, UserRow], None] | None = None,
    ) -> UserRow | None:
        """Change an account and, for a new password or a disable, purge its sessions (all but
        `keep_session`) in the same transaction, optionally opening `new_session` there too.

        Returns `None` when the user is gone, `expected_cred_version` no longer matches or
        `require_session` (the caller's own session) no longer exists. Raises `LastAdminError`
        when it would leave no enabled admin.
        """
        with write_tx(self.db) as tx:
            conn = tx.conn
            row = _get_user(conn, user_id)
            if row is None:
                return None
            if expected_cred_version is not None and row.cred_version != expected_cred_version:
                return None
            if require_session is not None and (
                ended_sessions.is_ended(require_session)
                or conn.execute(
                    "SELECT 1 FROM sessions WHERE token_hash = ? AND user_id = ?",
                    (require_session, user_id),
                ).fetchone()
                is None
            ):
                return None
            if guard is not None:
                guard(tx, row)  # the row just read under the write lock (CL-91)
            loses_admin = (role is not None and role != "admin") or bool(disabled)
            if loses_admin and row.role == "admin" and not row.disabled:
                others = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0"
                    " AND principal_id != ?",
                    (user_id,),
                ).fetchone()[0]
                if others == 0:
                    raise LastAdminError(user_id)
            if display_name is not None:
                rename_principal(tx, user_id, display_name)
            _change_account(tx, user_id, role=role, disabled=disabled, password_hash=password_hash)
            changed = _get_user(conn, user_id)
            was, may = (
                account is not None and account.role == "admin" and not account.disabled
                for account in (row, changed)
            )
            if was != may:  # only an admin's own requests count, so both ways end them
                from crewhub_loops.domain.request_ends import account_switched

                account_switched(tx, user_id, on=may)
            if password_hash is not None or disabled:
                _purge_sessions(conn, user_id, keep_session)
            if new_session is not None:  # (token_hash, expires_at, user_agent)
                now = now_iso()
                conn.execute(
                    "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at,"
                    " expires_at, user_agent) VALUES (?, ?, ?, ?, ?, ?)",
                    (new_session[0], user_id, now, now, new_session[1], new_session[2]),
                )
            changed = _get_user(conn, user_id)
            if audit is not None and changed is not None:
                audit(tx, row, changed)
            return changed

    def apply_initial_password(self, user_id: str, password_hash: str) -> bool:
        """Compare-and-set: only while NO user has a password yet."""
        with write_tx(self.db) as tx:
            if _get_user(tx.conn, user_id) is None:
                return False
            return _set_first_password(tx, user_id, password_hash)

    # -- sessions --------------------------------------------------------------------
    def get_session(self, token_hash: str) -> SessionRow | None:
        if ended_sessions.is_ended(token_hash):
            return None
        row = self.db.query_one(
            "SELECT token_hash, user_id, last_seen_at, expires_at FROM sessions"
            " WHERE token_hash = ?",
            (token_hash,),
        )
        if row is None:
            return None
        return SessionRow(row[0], row[1], row[2], row[3])

    def create_session_if_current(
        self,
        *,
        user_id: str,
        expected_cred_version: int,
        rehash: str | None,
        token_hash: str,
        expires_at: str,
        user_agent: str | None,
    ) -> bool:
        """Open a session only if the account is still enabled at the credential version that
        was verified: a reset or disable that landed during the slow Argon2 check wins."""
        now = now_iso()
        with write_tx(self.db) as tx:
            conn = tx.conn
            row = _get_user(conn, user_id)
            if row is None or row.disabled or row.cred_version != expected_cred_version:
                return False
            if rehash is not None:
                _store_rehash(tx, user_id, rehash)
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at,"
                " user_agent) VALUES (?, ?, ?, ?, ?, ?)",
                (token_hash, user_id, now, now, expires_at, user_agent),
            )
        return True

    def touch_session(self, token_hash: str, expires_at: str) -> None:
        with self.db.write() as conn:
            conn.execute(
                "UPDATE sessions SET last_seen_at = ?, expires_at = ? WHERE token_hash = ?",
                (now_iso(), expires_at, token_hash),
            )

    def delete_session(self, token_hash: str) -> None:
        with self.db.write() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def remove_ended(self, *now: str) -> bool:
        """The sessions that were ended while this could not be written, and the ones ended `now`.
        False: the write was dropped, so they still wait."""
        ended = [*ended_sessions.waiting(), *now]
        outcome: dict[str, bool] = {}
        with self.db.write(outcome) as conn:
            conn.executemany(
                "DELETE FROM sessions WHERE token_hash = ?", [(token_hash,) for token_hash in ended]
            )
        if outcome.get("dropped"):
            return False
        ended_sessions.removed(ended)
        return True

    def purge_expired(self) -> None:
        with self.db.write() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now_iso(),))
