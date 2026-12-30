"""A change looks again, at saving, whether the right it came with still holds.

`Database.write` asks it inside the transaction, before anything changes. ONE rule, counted per
REQUEST and never kept for a connection or a person (`AuthGuard` makes a new `Still` for each):

* as long as the request saved nothing, every write asks again;
* once it saved something, the rest of that request finishes, so nothing stays half done and
  "Nothing was saved" is always true. What a request takes away from itself is such a save.

A first write must change something real.

A right that is read and has ended is refused, whatever the change does. Only what is your own still
succeeds then: signing out, and closing your own terminal (`OWN`).

A right that cannot be READ is refused too, except for what ONLY takes access away (`TAKES_AWAY`,
`only_takes_away`): that succeeds, the rules inside its own write still count, and the log says that
nobody looked at the right.

The server's own work has nobody to ask: a timer, work after the answer, and the tidying that a
request sets off on its way (`tidying`), which is not that request's save either."""

import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import ended_sessions
from crewhub_loops.db.connection import Database, still_holds
from crewhub_loops.fault_record import NOTHING_SAVED
from crewhub_loops.timeutil import now_iso

if TYPE_CHECKING:
    from crewhub_loops.auth.deps import Principal

log = logging.getLogger(__name__)

ENDED = "Nothing was saved: your access ended in the meantime"
CHANGED = "Nothing was saved: what you may do here changed in the meantime. You can send it again."

# Routes that only take access away, whatever is sent: they succeed when the right cannot be read.
TAKES_AWAY = frozenset(
    {
        ("POST", "/api/auth/password"),
        ("POST", "/api/agents/{name}/keys/{fingerprint}/revoke"),
        ("DELETE", "/api/agents/{name}/projects/{slug}"),
        ("POST", "/api/agent-rights/{right_id}/revoke"),
        ("POST", "/api/hosts/{host_id}/keys/{fingerprint}/revoke"),
        ("POST", "/api/cli-logins/me/revoke"),
        ("POST", "/api/cli-logins/revoke-all"),
        ("POST", "/api/cli-logins/{login_id}/revoke"),
        ("POST", "/api/users/{user_id}/restriction"),
        ("DELETE", "/api/plugins/{plugin_id}/secrets/{name}"),
        ("POST", "/api/delegations/{ident}/decline"),
        ("POST", "/api/delegations/{ident}/withdraw"),
        ("POST", "/api/owner-requests/{request_id}/decline"),
    }
)

# What is your own is ended also when its right has ended. Signing out never asks (`goes_on`).
OWN = frozenset({("POST", "/api/cli-logins/me/revoke")})

_AGENT = (
    "SELECT 1 FROM agent_keys k JOIN agents a ON a.principal_id = k.agent_id"
    " WHERE k.fingerprint = ? AND k.revoked_at IS NULL AND a.disabled = 0"
    " AND a.successor_id IS NULL"
    " AND (k.scope <> 'admin' OR a.is_crewhub_lead = 1)"
)
_PERSON = (
    "SELECT 1 FROM sessions s JOIN users u ON u.principal_id = s.user_id"
    " WHERE s.token_hash = ? AND s.expires_at > ? AND u.disabled = 0"
)
_LOGIN = (
    "SELECT 1 FROM cli_logins c JOIN sessions s ON s.token_hash = c.session_id"
    " JOIN users u ON u.principal_id = c.user_id WHERE c.id = ? AND c.revoked_at IS NULL"
    " AND c.expires_at > ? AND s.expires_at > ? AND u.disabled = 0 AND u.role = 'admin'"
    " AND u.cred_version = c.cred_version"
)
_HOST = (
    "SELECT 1 FROM host_keys k JOIN hosts h ON h.id = k.host_id"
    " WHERE k.fingerprint = ? AND k.revoked_at IS NULL AND h.disabled = 0"
)


class Still:
    """One request. `session`: the digest of its cookie. `route`: its method and route template,
    looked up only when the right no longer holds."""

    def __init__(
        self,
        who: "Principal",
        session: str | None,
        db: Database,
        route: Callable[[], tuple[str, str] | None],
    ) -> None:
        self.who, self.session, self.db, self.route = who, session, db, route
        self.goes_on = False  # it saved something, or it was answered: nothing is asked any more
        self.tidies = False
        self.takes_away = False
        self._unread = False
        self._before = 0

    def begin(self, conn: sqlite3.Connection) -> None:
        """In the transaction, before it changes anything. Raises: nothing of it is saved."""
        from crewhub_loops.domain.write_journal import net_changes  # the domain imports us

        if self.goes_on or self.tidies:
            return
        self._unread = False
        try:
            lost = self._lost(conn)
        except sqlite3.Error as exc:
            log.warning("The access of a request could not be read (%s)", type(exc).__name__)
            if not self.takes_away and self.route() not in TAKES_AWAY:
                raise ApiError(*NOTHING_SAVED) from None
            lost, self._unread = None, True
        if lost is not None and self.route() not in OWN:
            raise lost
        self._before = net_changes(conn)

    def saved(self, conn: sqlite3.Connection) -> None:
        """After COMMIT."""
        from crewhub_loops.domain.write_journal import net_changes

        if not self.goes_on and not self.tidies and net_changes(conn) != self._before:
            self.goes_on = True
            if self._unread:
                log.warning(
                    "Access was taken away without a look at the right: %s %s",
                    *(self.route() or ("", "")),
                )

    def _lost(self, conn: sqlite3.Connection) -> ApiError | None:
        """None: it still holds all it came in with. Else the answer. Whoever is still signed in and
        may only do other things now is not told that they are signed out."""
        who, now = self.who, now_iso()
        same = True
        if who.kind == "agent":
            signed_in = _one(conn, _AGENT, who.key_fingerprint)
            same = not who.operator or _one(
                conn, "SELECT 1 FROM agents WHERE principal_id = ? AND is_operator = 1", who.id
            )
        elif who.kind == "host":
            signed_in = _one(conn, _HOST, who.key_fingerprint)
        elif who.kind == "pairing":
            ended = ended_sessions.is_ended(who.session_id or "")
            signed_in = not ended and _one(conn, _LOGIN, who.id, now, now)
        else:
            from crewhub_loops.domain.project_access import is_restricted
            from crewhub_loops.domain.tx import Tx

            ended = ended_sessions.is_ended(self.session or "")
            signed_in = not ended and _one(conn, _PERSON, self.session, now)
            same = _one(
                conn, "SELECT 1 FROM users WHERE principal_id = ? AND role = ?", who.id, who.role
            ) and (who.restricted or not is_restricted(Tx(conn), who.id))
        if not signed_in:
            return ApiError("unauthenticated", ENDED)
        return None if same else ApiError("access_changed", CHANGED)


def _one(conn: sqlite3.Connection, sql: str, *values: object) -> bool:
    return conn.execute(sql, values).fetchone() is not None


def goes_on() -> None:
    """The rest of this request is not asked any more: it signs out."""
    if (asker := still_holds.get()) is not None:
        asker.goes_on = True


def only_takes_away() -> None:
    """The same as a route in `TAKES_AWAY`, for a route where that depends on what was sent."""
    if (asker := still_holds.get()) is not None:
        asker.takes_away = True


def last_look(db: Database) -> None:
    """For what changes something OUTSIDE the database before its first write: asked now, and from
    here on it finishes."""
    with db.write():
        pass
    goes_on()


@contextmanager
def tidying() -> Iterator[None]:
    """The server tidies up on the way of a request: not asked, and not the request's own save."""
    asker = still_holds.get()
    if asker is None:
        yield
        return
    before, asker.tidies = asker.tidies, True
    try:
        yield
    finally:
        asker.tidies = before
