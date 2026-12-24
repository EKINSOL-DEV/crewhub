"""SQL for users, sessions and agent keys. Every method that writes is one `BEGIN IMMEDIATE`."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from crewhub_loops.db.connection import Database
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
        guard: Callable[[sqlite3.Connection], None] | None = None,
        audit: Callable[[sqlite3.Connection, UserRow], None] | None = None,
    ) -> UserRow:
        """`guard` runs first and `audit` last, inside the same write transaction (CL-91): a
        refusal writes nothing, and a change is never without its audit row."""
        now = now_iso()
        with self.db.write() as conn:
            if guard is not None:
                guard(conn)
            if conn.execute("SELECT 1 FROM principals WHERE id = ?", (user_id,)).fetchone():
                raise UserExistsError(user_id)
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES (?, 'user', ?, ?)",
                (user_id, display_name, now),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, password_hash, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (user_id, role, password_hash, now),
            )
            created = _get_user(conn, user_id)
            assert created is not None
            if audit is not None:
                audit(conn, created)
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

        with self.db.write() as conn:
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
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES (?, 'user', ?, ?)",
                (user_id, display_name, now),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, password_hash, updated_at)"
                " VALUES (?, 'admin', ?, ?)",
                (user_id, password_hash, now),
            )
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
            from crewhub_loops.domain.tx import Tx

            if judge_id:  # CL-681: where the audit below refuses it today
                validate_new_name(user_id, field="id")
            record(
                Tx(conn),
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
        audit: Callable[[sqlite3.Connection, UserRow, UserRow], None] | None = None,
    ) -> UserRow | None:
        with self.db.write() as conn:
            before = _get_user(conn, user_id)
            if theme is not None:
                conn.execute(
                    "UPDATE users SET theme = ?, updated_at = ? WHERE principal_id = ?",
                    (theme, now_iso(), user_id),
                )
            if display_name is not None:
                conn.execute(
                    "UPDATE principals SET display_name = ? WHERE id = ?", (display_name, user_id)
                )
            after = _get_user(conn, user_id)
            if audit is not None and before is not None and after is not None:
                audit(conn, before, after)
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
        guard: Callable[[sqlite3.Connection, UserRow], None] | None = None,
        audit: Callable[[sqlite3.Connection, UserRow, UserRow], None] | None = None,
    ) -> UserRow | None:
        """Change an account and, for a new password or a disable, purge its sessions (all but
        `keep_session`) in the same transaction, optionally opening `new_session` there too.

        Returns `None` when the user is gone, `expected_cred_version` no longer matches or
        `require_session` (the caller's own session) no longer exists. Raises `LastAdminError`
        when it would leave no enabled admin.
        """
        with self.db.write() as conn:
            row = _get_user(conn, user_id)
            if row is None:
                return None
            if expected_cred_version is not None and row.cred_version != expected_cred_version:
                return None
            if (
                require_session is not None
                and conn.execute(
                    "SELECT 1 FROM sessions WHERE token_hash = ? AND user_id = ?",
                    (require_session, user_id),
                ).fetchone()
                is None
            ):
                return None
            if guard is not None:
                guard(conn, row)  # the row just read under the write lock (CL-91)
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
                conn.execute(
                    "UPDATE principals SET display_name = ? WHERE id = ?", (display_name, user_id)
                )
            sets = ["updated_at = ?"]
            params: list[object] = [now_iso()]
            if role is not None:
                sets.append("role = ?")
                params.append(role)
            if disabled is not None:
                sets.append("disabled = ?")
                params.append(int(disabled))
            if password_hash is not None:
                sets.append("password_hash = ?")
                params.append(password_hash)
            if password_hash is not None or disabled is not None:
                sets.append("cred_version = cred_version + 1")
            conn.execute(
                f"UPDATE users SET {', '.join(sets)} WHERE principal_id = ?",  # noqa: S608
                (*params, user_id),
            )
            changed = _get_user(conn, user_id)
            was, may = (
                account is not None and account.role == "admin" and not account.disabled
                for account in (row, changed)
            )
            if was != may:  # only an admin's own requests count, so both ways end them
                from crewhub_loops.domain.request_ends import account_switched
                from crewhub_loops.domain.tx import Tx

                account_switched(Tx(conn), user_id, on=may)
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
                audit(conn, row, changed)
            return changed

    def apply_initial_password(self, user_id: str, password_hash: str) -> bool:
        """Compare-and-set: only while NO user has a password yet."""
        with self.db.write() as conn:
            cur = conn.execute(
                "UPDATE users SET password_hash = ?, cred_version = cred_version + 1,"
                " updated_at = ? WHERE principal_id = ? AND password_hash IS NULL"
                " AND NOT EXISTS (SELECT 1 FROM users WHERE password_hash IS NOT NULL)",
                (password_hash, now_iso(), user_id),
            )
            return cur.rowcount == 1

    # -- sessions --------------------------------------------------------------------
    def get_session(self, token_hash: str) -> SessionRow | None:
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
        with self.db.write() as conn:
            row = _get_user(conn, user_id)
            if row is None or row.disabled or row.cred_version != expected_cred_version:
                return False
            if rehash is not None:
                conn.execute(
                    "UPDATE users SET password_hash = ? WHERE principal_id = ?", (rehash, user_id)
                )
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

    def purge_expired(self) -> None:
        with self.db.write() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now_iso(),))
