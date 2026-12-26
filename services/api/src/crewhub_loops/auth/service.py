"""Authentication service: passwords, login admission and pacing, sessions, users.

Building blocks: argon2-cffi (defaults) for passwords; a session token is
`secrets.token_urlsafe(32)` of which only the sha256 is stored. Login abuse control follows
PLAN §7: everything that may refuse a login acts BEFORE any Argon2
work, and nothing refuses a correct password that was admitted to verification.

- No per-source throttling: behind nginx/`tailscale serve` no client address can be trusted.
- The login id is trimmed and lower-cased first; whether it names an account changes nothing
  observable (same pacing, same pool, a dummy verify for unknown ids).
- Per-account PACING (untrusted): after `MAX_FAILURES` failures (a quiet `FAILURE_WINDOW_S`
  resets the count) an id may run one untrusted verification per `PACE_BASE_S`, doubling per
  further failure up to `PACE_MAX_S`; outside the pace is 429 without any Argon2 work.
- At most ONE in-flight verification per pacing key; `LOGIN_SLOTS` untrusted logins running
  or queued (bounded admission), the same 429 for every id.
- DEVICE COOKIES (`auth/device.py`): a valid cookie issued to this browser for THIS id makes
  the attempt "trusted": paced on its own per-device bucket, admitted outside the untrusted
  slots, one trusted attempt in flight per device and per user. Strangers can therefore
  neither use up the owner's attempts nor fill its slots. A device failing `MAX_FAILURES`
  times in a row is locked and counts as untrusted from then on.
- Self-service password change is authenticated already: paced per (user, session) on its own
  bucket, never by the unauthenticated pacing above.
"""

import hashlib
import logging
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from crewhub_loops import fault_record
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import ended_sessions, still
from crewhub_loops.auth.agents import AgentKeys, BearerLimiter
from crewhub_loops.auth.cli_logins import CliLogins
from crewhub_loops.auth.device import DeviceCookies
from crewhub_loops.auth.hosts import HostKeys
from crewhub_loops.auth.store import AuthStore, LastAdminError, UserExistsError, UserRow
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.tx import Tx
from crewhub_loops.domain.write_journal import SETUP, approval
from crewhub_loops.ids import PRINCIPAL_ID_RE
from crewhub_loops.timeutil import iso_after, parse_iso, utcnow

log = logging.getLogger(__name__)

SESSION_COOKIE = "chl_session"
SESSION_TTL_DAYS = 30
TOUCH_AFTER_S = 3600.0
NOTE_AGAIN_S = 60.0  # CL-963: how long after a failed note about a session the next is tried
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 256
MAX_LOGIN_ID_LEN = 64

MAX_FAILURES = 5
FAILURE_WINDOW_S = 600.0
PACE_BASE_S = 30.0
PACE_MAX_S = 300.0
LOGIN_SLOTS = 12
MAX_CONCURRENT_VERIFIES = 4
MAX_FAILURE_KEYS = 5000
MAX_PACED_KEYS = 50_000
# every oversized login id shares this one bucket; a NUL-bearing key no real id can collide with
_OVERSIZED_BUCKET = "\x00oversized\x00"
_TOO_MANY = "too many failed attempts, try again later"
_BAD_CREDENTIALS = "unknown user or wrong password"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_login_id(user_id: str) -> str:
    return user_id.strip().lower()


def too_many(message: str = _TOO_MANY) -> ApiError:
    return ApiError("too_many_attempts", message)


class _Pace:
    __slots__ = ("failures", "last_failure", "next_allowed")

    def __init__(self) -> None:
        self.failures = 0
        self.last_failure = 0.0
        self.next_allowed = 0.0


class AccountPacer:
    """Per-key failure pacing with strictly bounded memory.

    `try_begin(key)` admits at most one verification per key at a time and none before the
    key's pace allows it; `end(key, ok=...)` closes it: `True` resets the key, `False` records
    a failure, `None` aborts without changing the count.
    """

    def __init__(
        self,
        *,
        threshold: int = MAX_FAILURES,
        window_s: float = FAILURE_WINDOW_S,
        base_pace_s: float = PACE_BASE_S,
        max_pace_s: float = PACE_MAX_S,
        max_keys: int = MAX_FAILURE_KEYS,
        max_paced: int = MAX_PACED_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._threshold = threshold
        self._window_s = window_s
        self._base = base_pace_s
        self._max_pace = max_pace_s
        self._max_keys = max_keys
        self._max_paced = max_paced
        self._now = clock
        self._fresh: OrderedDict[str, _Pace] = OrderedDict()
        self._paced: OrderedDict[str, _Pace] = OrderedDict()
        self._inflight: set[str] = set()
        self._lock = threading.Lock()

    def pace_for(self, failures: int) -> float:
        if failures < self._threshold:
            return 0.0
        return float(min(self._base * 2.0 ** (failures - self._threshold), self._max_pace))

    def _get(self, key: str, now: float) -> _Pace | None:
        for store in (self._paced, self._fresh):
            entry = store.get(key)
            if entry is not None:
                if now - entry.last_failure >= self._window_s:
                    del store[key]  # a quiet window resets the key
                    return None
                return entry
        return None

    def try_begin(self, key: str) -> bool:
        with self._lock:
            if key in self._inflight:
                return False
            now = self._now()
            entry = self._get(key, now)
            if entry is not None and now < entry.next_allowed:
                return False
            self._inflight.add(key)
            return True

    def end(self, key: str, *, ok: bool | None) -> None:
        with self._lock:
            self._inflight.discard(key)
            if ok is True:
                self._fresh.pop(key, None)
                self._paced.pop(key, None)
            elif ok is False:
                self._fail(key, self._now())

    def _fail(self, key: str, now: float) -> None:
        entry = self._get(key, now)
        self._fresh.pop(key, None)
        self._paced.pop(key, None)
        if entry is None:
            entry = _Pace()
        entry.failures += 1
        entry.last_failure = now
        entry.next_allowed = now + self.pace_for(entry.failures)
        if entry.failures >= self._threshold:
            while self._paced and len(self._paced) >= self._max_paced:
                oldest = next(iter(self._paced.values()))
                if now - oldest.last_failure < self._window_s:
                    log.warning("auth: paced-account table full of active entries")
                self._paced.popitem(last=False)  # expired first: the table is in that order
            self._paced[key] = entry
        else:
            self._fresh[key] = entry
            while len(self._fresh) > self._max_keys:
                self._fresh.popitem(last=False)

    def paced(self, key: str) -> bool:
        with self._lock:
            now = self._now()
            entry = self._get(key, now)
            return entry is not None and now < entry.next_allowed

    def failures(self, key: str) -> int:
        with self._lock:
            entry = self._get(key, self._now())
            return entry.failures if entry else 0

    def reset(self, key: str) -> None:
        """Forget `key`'s failures and pace (an admin password reset)."""
        with self._lock:
            self._fresh.pop(key, None)
            self._paced.pop(key, None)

    def sizes(self) -> tuple[int, int, int]:
        """(not-yet-paced keys, paced keys, in-flight keys), for the bounded-memory tests."""
        with self._lock:
            return len(self._fresh), len(self._paced), len(self._inflight)


class Host:
    """The trusted host path (`crewhub-users`, setup): no caller to check, audited as `system`."""


HOST = Host()
# For the write journal: a change of an ordinary person, and one to or from admin.
USERS, ADMINS = approval("settings.users"), approval("settings.users_admin")


def _via(acting: "Acting | Host") -> str:
    return "api" if isinstance(acting, Acting) else "host"


def _log_refusal(exc: ApiError, acting: "Acting | Host", target: str, fields: list[str]) -> None:
    """A refused attempt writes no row (the transaction rolled back); it leaves this line: an admin
    reaching for the owner's account is a signal worth keeping (field names only, never a value)."""
    if isinstance(acting, Acting) and exc.code in ("owner_only", "owner_protected", "forbidden"):
        log.warning(
            "users: %s refused for %s on %s (%s)",
            exc.code,
            acting.actor_id,
            target,
            ",".join(fields),
        )


@dataclass(frozen=True)
class Acting:
    """Who asks, and who the owner is: what the users API passes to `create_user`/`update_user`
    (the host CLI passes nothing). The rules are `domain/user_access.py`; the domain layer imports
    this module, so the rules and the audit writer are imported where they run."""

    actor_id: str
    owner_user_id: str


@dataclass
class LoginTicket:
    """An admitted login. The worker looks up the account after reserving a slot."""

    key: str
    name: str
    oversized: bool
    device_nonce: str | None = None
    outcome: bool | None = None
    released: bool = False

    @property
    def trusted(self) -> bool:
        return self.device_nonce is not None


@dataclass(frozen=True)
class SessionUser:
    """A user resolved from a session cookie."""

    row: UserRow
    session_hash: str


def check_password_length(password: str) -> None:
    if len(password) < MIN_PASSWORD_LEN:
        raise ApiError(
            "validation_error", f"password must be at least {MIN_PASSWORD_LEN} characters"
        )
    if len(password) > MAX_PASSWORD_LEN:
        raise ApiError(
            "validation_error", f"password must be at most {MAX_PASSWORD_LEN} characters"
        )


class AuthService:
    def __init__(
        self,
        db: Database,
        *,
        device_key: bytes | None = None,
        hasher: PasswordHasher | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.db = db
        self.store = AuthStore(db)
        self.keys = AgentKeys(db, clock)
        self.hosts = HostKeys(db)
        self.cli_logins = CliLogins(db)
        self._note_again_at = 0.0
        self.bearer_limiter = BearerLimiter(clock)
        self.hasher = hasher or PasswordHasher()
        # A fixed, never-matching hash verified for an unknown or passwordless user, so a
        # login takes about as long whether or not the account exists (no timing oracle).
        self._dummy_hash = self.hasher.hash(secrets.token_urlsafe(32))
        self._pacer = AccountPacer(clock=clock)
        self._device_pacer = AccountPacer(clock=clock)
        self._change_pacer = AccountPacer(clock=clock)
        self.devices = DeviceCookies(device_key or secrets.token_bytes(32), wall_clock=wall_clock)
        self._login_slots = threading.BoundedSemaphore(LOGIN_SLOTS)
        self._trusted_users: set[str] = set()
        self._ticket_lock = threading.Lock()
        # Every Argon2 run (verify, hash, rehash, dummy) holds one of these, so at most
        # MAX_CONCURRENT_VERIFIES run at once, whoever asks.
        self._verify_slots = threading.BoundedSemaphore(MAX_CONCURRENT_VERIFIES)
        # Whole password operations (change, admin reset, create with password) are admitted
        # without waiting, so they can never pile up in the shared request threadpool.
        self._password_ops = threading.BoundedSemaphore(MAX_CONCURRENT_VERIFIES)

    # -- passwords -------------------------------------------------------------------
    def verify_password(self, row: UserRow, password: str) -> bool:
        """Only verifies, never writes (a rehash is written with its own version recheck)."""
        if not row.password_hash:
            return False
        try:
            with self._verify_slots:
                self.hasher.verify(row.password_hash, password)
        except (VerifyMismatchError, InvalidHashError):
            return False
        except Exception:
            log.warning("auth: a failed login")  # CL-439: not the account id either
            return False
        return True

    def check_password(self, row: UserRow | None, password: str) -> bool:
        """THE password check of a login (CL-491: also `crewhub service owner`): a known account
        with a password is verified; anything else runs the dummy verify, so an unknown id costs
        the same Argon2 time. Never logs or raises with what was typed."""
        if row is not None and row.password_hash:
            return self.verify_password(row, password)
        self._dummy_verify(password)
        return False

    def _dummy_verify(self, password: str) -> None:
        try:
            with self._verify_slots:
                self.hasher.verify(self._dummy_hash, password)
        except Exception:  # noqa: S110 - a dummy verify never raises past here, it never passes
            pass

    def _hash(self, password: str) -> str:
        with self._verify_slots:
            return self.hasher.hash(password)

    def hash_password(self, password: str) -> str:
        check_password_length(password)
        return self._hash(password)

    @contextmanager
    def password_operation(self) -> Iterator[None]:
        """Admission for a whole password operation: 429 at once when all slots are taken."""
        if not self._password_ops.acquire(blocking=False):
            raise too_many("too many password operations at once")
        try:
            yield
        finally:
            self._password_ops.release()

    def reset_login_pacing(self, user_id: str) -> None:
        self._pacer.reset(normalize_login_id(user_id))

    # -- login admission -------------------------------------------------------------
    def admit_login(self, user_id: str, *, device_token: str | None = None) -> LoginTicket:
        """Everything that may refuse a login before Argon2 work (see the module docstring).

        Cheap and non-blocking, so the route runs it on the event loop. Raises 429; else the
        caller must pass the ticket to `release_login` exactly once.
        """
        oversized = len(user_id) > MAX_LOGIN_ID_LEN
        name = "" if oversized else normalize_login_id(user_id)
        nonce = None if oversized else self.devices.nonce_for(device_token, name)
        if nonce is not None:
            return self._admit_trusted(name, nonce)
        key = _OVERSIZED_BUCKET if oversized else name
        if not self._pacer.try_begin(key):
            raise too_many()
        if not self._login_slots.acquire(blocking=False):
            self._pacer.end(key, ok=None)
            raise too_many("too many login attempts at once")
        return LoginTicket(key=key, name=name, oversized=oversized)

    def _admit_trusted(self, name: str, nonce: str) -> LoginTicket:
        if not self._device_pacer.try_begin(nonce):
            raise too_many()
        with self._ticket_lock:
            busy = name in self._trusted_users
            if not busy:
                self._trusted_users.add(name)
        if busy:
            self._device_pacer.end(nonce, ok=None)
            raise too_many("too many login attempts at once")
        return LoginTicket(key=nonce, name=name, oversized=False, device_nonce=nonce)

    def release_login(self, ticket: LoginTicket) -> None:
        """Free the ticket's slot and in-flight mark, recording the outcome. Idempotent."""
        with self._ticket_lock:
            if ticket.released:
                return
            ticket.released = True
        if ticket.device_nonce is not None:
            with self._ticket_lock:
                self._trusted_users.discard(ticket.name)
            self._device_pacer.end(ticket.key, ok=ticket.outcome)
            if ticket.outcome is False and self._device_pacer.failures(ticket.key) >= MAX_FAILURES:
                self.devices.lock(ticket.device_nonce)
                log.warning("auth: a device cookie was locked after %d failures", MAX_FAILURES)
        else:
            self._login_slots.release()
            self._pacer.end(ticket.key, ok=ticket.outcome)

    def issue_device_token(self, user_id: str, nonce: str | None = None) -> str:
        return self.devices.issue(user_id, nonce)[0]

    # -- login / logout --------------------------------------------------------------
    def login(
        self,
        user_id: str,
        password: str,
        *,
        user_agent: str | None,
        ticket: LoginTicket | None = None,
        device_token: str | None = None,
    ) -> tuple[UserRow, str]:
        """Verify and open a session: `(user, session token)`. Given a `ticket` from
        `admit_login` the caller releases it; without one, login admits and releases itself."""
        if ticket is None:
            ticket = self.admit_login(user_id, device_token=device_token)
            try:
                return self._login_admitted(ticket, password, user_agent)
            finally:
                self.release_login(ticket)
        return self._login_admitted(ticket, password, user_agent)

    def _login_admitted(
        self, ticket: LoginTicket, password: str, user_agent: str | None
    ) -> tuple[UserRow, str]:
        # A lookup can wait on the shared SQLite lock. Keep it with the verification,
        # after pacing and admission have selected the dedicated worker pool.
        row = None if ticket.oversized else self.store.get_user(ticket.name)
        rehash: str | None = None
        ok = self.check_password(row if row is not None and row.has_password else None, password)
        if ok and row is not None and self.hasher.check_needs_rehash(row.password_hash or ""):
            rehash = self._hash(password)
        if not ok or row is None:
            ticket.outcome = False
            # never the password, never whether the account exists
            # CL-439: NOTHING of what was typed, not even a hash: a password typed into
            # the id field must reach no log
            log.warning("auth: a failed login")
            raise ApiError("bad_credentials", _BAD_CREDENTIALS)
        if row.disabled:
            ticket.outcome = False
            raise ApiError("user_disabled", "This account is disabled")
        ticket.outcome = True
        self.store.purge_expired()
        token = secrets.token_urlsafe(32)
        # Recheck the credential version and `disabled` in the SAME transaction that opens the
        # session: a reset or disable that landed while Argon2 ran must not be followed by a
        # fresh session for the credential that just changed.
        opened = self.store.create_session_if_current(
            user_id=row.id,
            expected_cred_version=row.cred_version,
            rehash=rehash,
            token_hash=token_hash(token),
            expires_at=iso_after(SESSION_TTL_DAYS * 86400),
            user_agent=(user_agent or "")[:200] or None,
        )
        if not opened:
            ticket.outcome = None  # a concurrent reset/disable, not a guess
            raise ApiError("bad_credentials", _BAD_CREDENTIALS)
        return self.store.get_user(row.id) or row, token

    def logout(self, token: str | None) -> bool:
        """End this session. False: the database cannot write that now. The session is refused all
        the same (`ended_sessions`) and its row goes when there is room."""
        if not token:
            return True
        still.goes_on()  # signing out always succeeds
        ended_sessions.remember(token_hash(token))
        try:
            return self.store.remove_ended(token_hash(token))
        except sqlite3.Error:
            self._note_again_at = time.monotonic() + NOTE_AGAIN_S
            log.exception("The end of a session could not be written")
            return False

    def _audit_update(
        self, actor: str, changed: list[str], via: str
    ) -> Callable[[Tx, UserRow, UserRow], None]:
        """The audit row of a change, written inside the store's transaction (CL-91)."""

        def audit_row(tx: Tx, before: UserRow, after: UserRow) -> None:
            from crewhub_loops.domain.audit import record

            record(
                tx,
                actor_id=actor,
                action="users.update",
                target_id=after.id,
                outcome="changed",
                evidence={
                    "changed": changed,
                    "before": {"role": before.role, "disabled": before.disabled},
                    "after": {"role": after.role, "disabled": after.disabled},
                    "via": via,
                },
            )

        return audit_row

    def confirm_own_password(self, user_id: str, password: str, *, session_hash: str) -> int:
        """The owner proves the password once more (a login code is made): paced per (user,
        session) like a password change, one password-operation slot, nothing is written."""
        with self.password_operation():
            key = f"{user_id}\x00{session_hash}"
            if not self._change_pacer.try_begin(key):
                raise too_many()
            ok: bool | None = None
            try:
                row = self.store.get_user(user_id)
                ok = row is not None and self.verify_password(row, password)
            finally:
                self._change_pacer.end(key, ok=ok)
            if not ok or row is None:
                raise ApiError("bad_credentials", "The password is wrong")
            return row.cred_version  # what the password was proved under: the code is bound to it

    def update_own_profile(
        self, user_id: str, *, theme: str | None, display_name: str | None
    ) -> UserRow | None:
        """`PATCH /api/auth/me`: a display name is an account change and is audited (`via: self`);
        the theme is not."""
        return self.store.update_profile(
            user_id,
            theme=theme,
            display_name=display_name,
            audit=self._audit_update(user_id, ["displayName"], "self")
            if display_name is not None
            else None,
        )

    def change_own_password(
        self, user_id: str, current: str, new: str, *, session_hash: str, user_agent: str | None
    ) -> tuple[UserRow, str]:
        """`POST /api/auth/password`: verify `current`, then in ONE transaction set the new
        password, revoke EVERY session (a copied cookie dies with the old password) and open a
        fresh one for the changing browser: `(user, new session token)`.

        A wrong `current` is paced per (user, session) so a stolen cookie cannot brute-force it
        at full Argon2 speed. The whole operation holds one password-operation slot.
        """
        with self.password_operation():
            key = f"{user_id}\x00{session_hash}"
            if not self._change_pacer.try_begin(key):
                raise too_many()
            ok: bool | None = None
            try:
                row = self.store.get_user(user_id)
                ok = row is not None and self.verify_password(row, current)
            finally:
                self._change_pacer.end(key, ok=ok)
            if not ok or row is None:
                raise ApiError("bad_credentials", "The current password is wrong")
            new_hash = self.hash_password(new)
            token = secrets.token_urlsafe(32)
            updated = self.store.update_user(
                user_id,
                password_hash=new_hash,
                expected_cred_version=row.cred_version,
                require_session=session_hash,
                audit=self._audit_update(user_id, ["password"], "self"),
                new_session=(
                    token_hash(token),
                    iso_after(SESSION_TTL_DAYS * 86400),
                    (user_agent or "")[:200] or None,
                ),
            )
            if updated is None:
                raise ApiError(
                    "conflict",
                    "Your session or password changed during this request; log in again",
                )
            return updated, token

    # -- session and key resolution ---------------------------------------------------
    def _note(self, write: Callable[..., object], *args: str) -> None:
        """Bookkeeping of a session, never what decides about the request: when the database cannot
        write it, a good session goes on (it gets no longer) and an expired one stays refused."""
        if time.monotonic() < self._note_again_at:
            return
        try:
            write(*args)
        except sqlite3.Error:
            self._note_again_at = time.monotonic() + NOTE_AGAIN_S
            log.exception("The last use or the end of a session could not be written")

    def remove_ended_sessions(self) -> None:
        """At every request with a session and on the app's timer, so it needs nobody."""
        if ended_sessions.waiting():
            self._note(self.store.remove_ended)

    def resolve_session(self, token: str) -> SessionUser | None:
        """The cookie's user, or `None` for no usable session. A disabled user still resolves
        (the caller answers 403 `user_disabled`)."""
        self.remove_ended_sessions()
        th = token_hash(token)
        session = self.store.get_session(th)
        if session is None:
            return None
        try:
            expired = parse_iso(session.expires_at) <= utcnow()
        except ValueError:
            expired = True
        if expired:
            self._note(self.store.delete_session, th)
            return None
        user = self.store.get_user(session.user_id)
        if user is None:
            self._note(self.store.delete_session, th)
            return None
        try:
            age = (utcnow() - parse_iso(session.last_seen_at)).total_seconds()
        except ValueError:
            age = TOUCH_AFTER_S + 1
        if age >= TOUCH_AFTER_S:
            self._note(self.store.touch_session, th, iso_after(SESSION_TTL_DAYS * 86400))
        return SessionUser(user, th)

    # -- user management --------------------------------------------------------------
    def create_user(
        self,
        user_id: str,
        display_name: str,
        role: str,
        password: str | None = None,
        *,
        acting: "Acting | Host",
        restricted: bool = False,
    ) -> UserRow:
        """`acting` is required: the API's caller (`Acting`: the rules of `domain/user_access` run
        inside the write transaction) or `HOST`, the trusted host path (`crewhub-users`): no check,
        and the audit row names `system` with `via: host` (CL-91). Nobody can forget it.

        CL-853 S3: `restricted` creates the person restricted in the account's own transaction
        (the `set` event after the account's rows; the database refuses it for anyone but a
        member, migration 117)."""
        if not PRINCIPAL_ID_RE.match(user_id):
            raise ApiError("validation_error", "id must match ^[a-z0-9][a-z0-9-]{1,31}$")
        actor = acting.actor_id if isinstance(acting, Acting) else "system"
        users = ADMINS if role == "admin" else USERS
        action = users if isinstance(acting, Acting) else SETUP

        def guard(tx: Tx) -> None:
            from crewhub_loops.domain.user_access import authorize_create

            if isinstance(acting, Acting):
                authorize_create(tx, acting.actor_id, acting.owner_user_id, user_id, role)

        def audit_row(tx: Tx, created: UserRow) -> None:
            from crewhub_loops.domain.agent_validation import validate_new_name
            from crewhub_loops.domain.audit import record
            from crewhub_loops.domain.restriction import standing_given
            from crewhub_loops.ids import OWNER_UNSET

            validate_new_name(created.id, field="id")  # CL-681: where the audit refuses it today
            evidence: dict[str, object] = {"role": created.role, "via": _via(acting)}
            if restricted:
                from crewhub_loops.domain.restriction import write_event
                from crewhub_loops.ids import new_id

                write_event(tx, created.id, "set", new_id("op_"), actor)
                evidence["restricted"] = True
            standing_given(tx, created.id, actor_id=actor, action=action)
            record(
                tx,
                actor_id=actor,
                action="users.create",
                target_id=created.id,
                outcome="created",
                evidence=evidence,
            )
            if (
                created.id == OWNER_UNSET
            ):  # CL-752: LAST on this road, after the audit (rolled back)
                raise ApiError(
                    "validation_error",
                    "This id is reserved",
                    {"field": "id", "reason": "reserved"},
                )

        with self.password_operation():
            hashed = None if password is None else self.hash_password(password)
            try:
                return self.store.create_user(
                    user_id, display_name, role, hashed, guard=guard, audit=audit_row
                )
            except UserExistsError:
                raise ApiError("exists", f"{user_id} already exists") from None
            except ApiError as exc:
                _log_refusal(exc, acting, user_id, ["create", role])
                raise

    def update_user(
        self,
        user_id: str,
        *,
        display_name: str | None = None,
        role: str | None = None,
        disabled: bool | None = None,
        password: str | None = None,
        acting: "Acting | Host",
    ) -> UserRow:
        """See `create_user` for `acting` (required): the API's caller is checked inside the
        transaction, the host is trusted."""
        row = self.store.get_user(user_id)
        if row is None:
            raise ApiError("not_found", f"user {user_id} not found")
        actor = acting.actor_id if isinstance(acting, Acting) else "system"
        less = disabled is not False and role in (None, "member")
        takes_away = less and display_name is None and password is None
        if takes_away:
            still.only_takes_away()
            fault_record.ends_access()
        # a change of an account that is there, so not `setup`, also by the operator's command
        # The roles follow only a change to or from admin, so that is the action, whatever else the
        # same request changes.
        action = ADMINS if isinstance(acting, Acting) else IDENTITY

        def guard(tx: Tx, current: UserRow) -> None:
            from crewhub_loops.domain.user_access import authorize_update

            if isinstance(acting, Acting):
                authorize_update(
                    tx,
                    acting.actor_id,
                    acting.owner_user_id,
                    current,
                    role=role,
                    disabled=disabled,
                    password=password is not None,
                )
            elif role == "admin" and current.role != "admin":
                # CL-853 S3: the host's own road (crewhub-users) answers the API's refusal too,
                # not the database trigger's raw abort
                from crewhub_loops.domain.project_access import is_restricted

                if is_restricted(tx, current.id):
                    raise ApiError(
                        "convert_first",
                        "Convert this person first: a restricted person is no admin",
                        status=409,
                    )

        def audit_row(tx: Tx, before: UserRow, after: UserRow) -> None:
            from crewhub_loops.domain import intake_reopened, taking_away
            from crewhub_loops.domain.audit import record
            from crewhub_loops.domain.restriction import standing_given, standing_taken

            if before.role != after.role:
                follow = standing_given if after.role == "admin" else standing_taken
                follow(tx, after.id, actor_id=actor, action=action)
            changed = [
                name
                for name, given in (
                    ("displayName", display_name),
                    ("role", role),
                    ("disabled", disabled),
                    ("password", password),
                )
                if given is not None
            ]
            line = partial(
                record,
                tx,
                actor_id=actor,
                action="users.update",
                target_id=after.id,
                outcome="changed",
                evidence={
                    "changed": changed,
                    "before": {"role": before.role, "disabled": before.disabled},
                    "after": {"role": after.role, "disabled": after.disabled},
                    "via": _via(acting),
                },
            )
            # Of who approved Intake somewhere this line closes it there: then it is no history only
            needed = not takes_away or intake_reopened.approved(tx, after.id)
            what = f"users.update of {after.id}, {', '.join(changed)}"
            taking_away.aside(tx, line, who=actor, what=what, needed=needed)

        try:
            with self.password_operation():
                new_hash = None if password is None else self.hash_password(password)
                updated = self.store.update_user(
                    user_id,
                    display_name=display_name,
                    role=role,
                    disabled=disabled,
                    password_hash=new_hash,
                    expected_cred_version=row.cred_version,
                    guard=guard,
                    audit=audit_row,
                )
        except LastAdminError:
            raise ApiError(
                "last_admin", "The last enabled admin cannot be demoted or disabled"
            ) from None
        except ApiError as exc:
            _log_refusal(
                exc,
                acting,
                user_id,
                [
                    n
                    for n, g in (
                        ("role", role),
                        ("disabled", disabled),
                        ("password", password),
                        ("displayName", display_name),
                    )
                    if g is not None
                ],
            )
            raise
        if updated is None:
            if self.store.get_user(user_id) is None:
                raise ApiError("not_found", f"user {user_id} not found")
            raise ApiError("conflict", "The account changed concurrently; try again")
        if password is not None:
            self.reset_login_pacing(user_id)
        return updated

    def set_password(self, user_id: str, password: str) -> UserRow:
        """CLI: set a password and revoke every session of the user."""
        return self.update_user(user_id, password=password, acting=HOST)

    def apply_initial_admin_password(self, password: str) -> bool:
        """`CHL_INITIAL_ADMIN_PASSWORD_FILE`: applied to the first enabled admin, only while no
        user has a password (compare-and-set), so a restart never resets a password."""
        if self.store.any_password_set():
            return False
        admin = self.store.first_admin_id()
        if admin is None:
            return False
        applied = self.store.apply_initial_password(admin, self.hash_password(password))
        if applied:
            log.info("auth: initial admin password applied to %s", admin)
        return applied
