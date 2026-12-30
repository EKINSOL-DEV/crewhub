"""Start-up hook for auth (`setup(state)`) and the first-start setup service (CL-43 O2a, §2.1).

`setup(state)` settles the setup decision, seeds, builds the `AuthService` and registers it. The
setup decision is made BEFORE the seed runs and is written once (migration 035 decides what it can:
users -> closed, wholly empty -> open); this hook settles the one case it cannot, a database with
agents, projects or tickets but no user and no decision (an environment variable decides:
`CHL_SETUP_ALLOW_LEGACY=1` opens it, otherwise it is closed by `system`).

`SetupService.create_admin` is the setup transaction: closed -> 409; one global pacing bucket; a
constant-time digest compare; Argon2 only for a right token and inside the password-operation slots;
then ONE store transaction that rechecks everything (`AuthStore.complete_setup`).
"""

import logging
import secrets
import time
from collections.abc import Callable

from crewhub_loops import has_run
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import hosts_state, owner
from crewhub_loops.auth import setup_token as st
from crewhub_loops.auth.device import load_or_create_key
from crewhub_loops.auth.service import (
    SESSION_TTL_DAYS,
    AccountPacer,
    AuthService,
    check_password_length,
    token_hash,
    too_many,
)
from crewhub_loops.auth.store import (
    ReservedIdError,
    SetupClosedError,
    SetupTokenError,
    UserExistsError,
    UserRow,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.onboarding import settle_after_seed as settle_onboarding
from crewhub_loops.ids import OWNER_UNSET, PRINCIPAL_ID_RE
from crewhub_loops.seed.config_loader import seed_all
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import iso_after, now_iso

log = logging.getLogger(__name__)

RESERVED_IDS = frozenset({"system", "legacy-import"})
_PACE_KEY = "setup"


def decide_setup(db: Database, *, allow_legacy: bool) -> None:
    """Settle an undecided database (module docstring). A decision already written is final."""
    with db.write() as conn:
        if st.get(conn, st.STATE) is not None:
            return
        if allow_legacy and not st.has_user(conn):
            st.put(conn, st.STATE, "open")
            log.warning(
                "setup: CHL_SETUP_ALLOW_LEGACY is set, setup is open on a database with data"
            )
            return
        st.put(conn, st.STATE, "closed")
        st.put(conn, st.COMPLETED_AT, now_iso())
        st.put(conn, st.COMPLETED_BY, "system")


def close_if_users(db: Database) -> None:
    """A person exists (the seed or a CLI made one): closed by `system`, whatever was decided."""
    with db.write() as conn:
        if st.get(conn, st.STATE) == "open" and st.has_user(conn):
            st.put(conn, st.STATE, "closed")
            st.put(conn, st.COMPLETED_AT, now_iso())
            st.put(conn, st.COMPLETED_BY, "system")


def setup(state: AppState) -> AuthService:
    """Decide setup, seed users/agents/projects, build the `AuthService`
    (`state.services["auth"]`) and apply `CHL_INITIAL_ADMIN_PASSWORD_FILE` while no user has a
    password."""
    settings = state.settings
    decide_setup(state.db, allow_legacy=settings.setup_allow_legacy)
    seed_all(state.db, settings.config_dir)
    close_if_users(state.db)  # users.yaml may have seeded a person
    settle_onboarding(state.db)  # closed by `system`: nothing to onboard
    service = AuthService(state.db, device_key=load_or_create_key(settings.state_dir))
    path = settings.initial_admin_password_file
    if path is not None:
        password = path.read_text().rstrip("\r\n")
        if not service.apply_initial_admin_password(password):
            log.info("auth: initial admin password not applied (a password already exists)")
    state.services["auth"] = service
    has_run.remember(settings, state.db)  # CL-962
    owner.apply(settings, state.db)  # CL-327 (desktop flag only): a completed setup names the owner
    owner.announce(state.db, settings)  # CL-491: an install with no owner says so (nothing refused)
    hosts_state.announce(state.db, settings)  # CL-768 line 5: other computers are no longer used
    state.services["setup"] = SetupService(
        service, owner_user_id=settings.owner_user_id, settings=settings
    )
    return service


class SetupService:
    _settings: Settings | None = (
        None  # CL-327: set by `__init__`; a service built without it never takes the desktop road
    )

    def __init__(
        self,
        auth: AuthService,
        *,
        owner_user_id: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        settings: Settings | None = None,
    ) -> None:
        self.auth = auth
        # CL-268: the first account must be the owner's (None: not asked, as before). A value kept
        # at start: safe because it is read only with the desktop flag OFF, where it never changes
        # (CL-327: with the flag on the chosen id becomes the owner id and this is not consulted).
        self.owner_user_id = owner_user_id
        self._settings = settings
        self._pacer = AccountPacer(
            clock=clock
        )  # ONE global bucket: no per-source key is trustworthy

    def needs_setup(self) -> bool:
        close_if_users(self.auth.db)  # a CLI may have made a person since the start
        return st.is_open(self.auth.db)

    def create_admin(
        self,
        token: str,
        user_id: str,
        display_name: str,
        password: str,
        *,
        user_agent: str | None,
    ) -> tuple[UserRow, str]:
        """The first admin and its session token. Raises `ApiError`; no message echoes an input."""
        user_id = user_id.strip().lower()
        if not PRINCIPAL_ID_RE.match(user_id) or user_id in RESERVED_IDS:
            raise ApiError("validation_error", "id must match ^[a-z0-9][a-z0-9-]{1,31}$")
        check_password_length(password)
        if not self.needs_setup():
            raise ApiError("setup_done", "Setup is already done")
        digest = self._admit(token)
        # AFTER the token was accepted (`_admit` ran first: keep this order): a caller without the
        # setup code learns nothing from this refusal, the owner id is not shown to anyone who does
        # not hold it. The id also travels in the details (`expected`), so the page names it
        # without parsing the message. The id TYPED is never repeated.
        if self._owner_is_chosen():
            pass  # CL-327 (desktop only): the id chosen here becomes the owner id
        elif self.owner_user_id == OWNER_UNSET and user_id != OWNER_UNSET:
            # CL-752: a server whose configuration names no owner (the built-in id names no one): no
            # first account can be the owner, so the setup says what to set, where the refusal below
            # has always stood (the same word, the same status)
            raise ApiError(
                "validation_error",
                "This installation names no owner: set CHL_OWNER_USER_ID in its environment"
                " to the id the first account will carry, and start it again.",
                {"field": "id", "reason": "owner_unset"},
            )
        elif self.owner_user_id is not None and user_id != self.owner_user_id:
            raise ApiError(
                "validation_error",
                f"The first account must have the id '{self.owner_user_id}': that is the owner id"
                " this installation expects (CHL_OWNER_USER_ID in its environment)."
                " Any other id could not do any owner act.",
                {"field": "id", "reason": "owner", "expected": self.owner_user_id},
            )
        session = secrets.token_urlsafe(32)
        with self.auth.password_operation():
            hashed = self.auth.hash_password(password)
            try:
                user = self.auth.store.complete_setup(
                    token_digest=digest,
                    user_id=user_id,
                    display_name=display_name,
                    password_hash=hashed,
                    session_hash=token_hash(session),
                    session_expires_at=iso_after(SESSION_TTL_DAYS * 86400),
                    user_agent=(user_agent or "")[:200] or None,
                    # CL-681: an id chosen freely is judged where the audit refuses it today; the
                    # id the operator configured (CHL_OWNER_USER_ID) is not: when it looks like a
                    # key, the audit refuses it with its vague sentence (unchanged; CL-683)
                    judge_id=self._owner_is_chosen() or self.owner_user_id is None,
                )
            except SetupClosedError:
                raise ApiError("setup_done", "Setup is already done") from None
            except SetupTokenError as exc:  # expired, or rotated while the password was hashed
                raise _token_error(expired=exc.expired) from None
            except UserExistsError:
                raise ApiError("validation_error", "That id is not available") from None
            except (
                ReservedIdError
            ):  # CL-752: LAST on this road, the same word as the id check above
                raise ApiError(
                    "validation_error", "id must match ^[a-z0-9][a-z0-9-]{1,31}$"
                ) from None
        log.info("setup: the first admin was created")
        if self._owner_is_chosen() and self._settings is not None:
            owner.adopt(self._settings, user.id)  # the first account is the owner: no restart
        if self._settings is not None and self._settings.service_profile:
            owner.announce(self.auth.db, self._settings)  # CL-491: the state file follows the setup
        return user, session

    def _owner_is_chosen(self) -> bool:
        return self._settings is not None and self._settings.owner_chosen_at_setup

    def _admit(self, token: str) -> str:
        """Pacing, then the digest compare. Returns the digest of a token that matches and has not
        expired; wrong ones count as failures (back-off only: a quiet window recovers)."""
        if not self._pacer.try_begin(_PACE_KEY):
            raise too_many("too many attempts, try again later")
        ok: bool | None = False
        try:
            digest = st.digest_of(token)
            stored = st.get(self.auth.db, st.DIGEST)
            if stored is None or not st.digests_equal(stored, digest):
                if not self.needs_setup():  # the other post of a race won: this one is late
                    ok = None
                    raise ApiError("setup_done", "Setup is already done")
                raise _token_error(expired=False)
            expires = st.get(self.auth.db, st.EXPIRES)
            if expires is None or expires <= now_iso():
                ok = None  # an old, once valid token is not a guess
                if (
                    not self.needs_setup()
                ):  # the digest and the expiry are two reads: a post won between
                    raise ApiError("setup_done", "Setup is already done")
                raise _token_error(expired=True)
            ok = True
            return digest
        finally:
            self._pacer.end(_PACE_KEY, ok=ok)


def _token_error(*, expired: bool) -> ApiError:
    if expired:
        return ApiError("setup_token_expired", "The setup token has expired", status=401)
    return ApiError("setup_token_invalid", "The setup token is not valid", status=401)
