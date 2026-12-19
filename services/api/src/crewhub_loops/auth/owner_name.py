"""CL-491 (PR B): name the FIRST owner of an install that has none, on the host.

`crewhub service owner <id>`.

An install has no owner when its setup was closed by `system` and the owner id in force names no
enabled admin (`owner.owner_state` == "none", PR A). Then no road names one: the browser setup is
closed for good, the service passes no `CHL_OWNER_USER_ID`, and an owner-only route needs an owner.
This is the one road. The host command (`clients/service_cmd.py`, `cmd_owner`) has already checked
that the caller owns the data folder and that no server runs (the owner lock); this module does the
rest, with the API's own code:

* it names only while the install has NO owner, and checks that again inside the write
  transaction (a second run, or anything that named one in between, is refused);
* the id must be an EXISTING, ENABLED person with the role admin, who proves it with their
  PASSWORD, checked by `AuthService.check_password`, the same function every login uses;
* ONE sentence for every failed proof (a wrong password, an unknown id, a disabled account, an
  account that is not an admin): the command never tells which ids exist;
* at most three tries per run, with a pause after each failure. The login's own pacer lives in the
  running server's memory; this runs with the server stopped, so the cap and the pause are this
  run's own;
* the password is read by the caller's prompt and held in one local variable: never argv, the
  environment, a log, the audit or an error text;
* when no enabled admin has a password at all, it says so in one fixed sentence (the caller gives
  the road that sets one) and asks for nothing;
* it writes ONE meta key (`owner.OWNER_NAMED`, inserted, never overwritten) and ONE audit row
  (`owner.named`), in one transaction.

THREAT MODEL (the coordinator's words): the password proof of this command protects against an
HONEST MISTAKE (naming someone else, the only user becoming the owner by itself); it is NOT a
boundary against whoever owns the data folder, because the host tool `crewhub-users` sets roles
without a password.
"""

import sqlite3
from collections.abc import Callable

from crewhub_loops.auth import owner
from crewhub_loops.auth import setup_token as st
from crewhub_loops.auth.service import AuthService
from crewhub_loops.db.connection import Database
from crewhub_loops.ids import PRINCIPAL_ID_RE
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso

ACTION = "owner.named"
TRIES = 3
PAUSE_S = 2.0

NOT_PROVED = (
    "that id and password do not name an enabled admin of this install: nothing was changed"
)
TOO_MANY = "three tries did not name an enabled admin: nothing was changed"
# CL-752: an id that can never be an owner (`ids.NOT_OWNERS`), e.g. an admin of a hand-made
# database carrying the built-in owner id
NEVER_OWNER = "that id can never be the owner of an install: nothing was changed"
ALREADY = "this install already has an owner: nothing was changed"
# CL-491 (review round 1, the coordinator: naming is ONCE in this release): the owner named here was
# later disabled or demoted (only the host tool `crewhub-users` can do that: the web refuses it for
# the owner), so the install has no owner again. The caller's sentence names the real way out (the
# same host tool, enable or set-role), with no id.
SETUP_OPEN = (
    "setup is still open: the first account made in the browser becomes the owner: nothing was"
    " changed"
)
DONE = (
    "{id} is now the owner of this install (written in its audit log). Start it again:"
    " crewhub service start"
)

OK, REFUSED = 0, 1


def _admins_with_password(db: Database) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND disabled = 0"
        " AND password_hash IS NOT NULL AND password_hash <> ''"
    )
    return int(row["n"]) if row is not None else 0


def owner_settings() -> Settings:
    """The settings the question is asked with: the service profile and the CODE's default owner id,
    built from those values alone (`model_construct`), never from the caller's shell, whose `CHL_`
    variables the server never sees (and a malformed one must not end this command)."""
    return Settings.model_construct(
        service_profile=True, owner_user_id=Settings.model_fields["owner_user_id"].default
    )


def answer(conn: sqlite3.Connection, settings: Settings) -> str:
    """The WHOLE question, asked the same way before the prompt and again under the write lock:
    `setup-open`, `present` (the owner in force is an enabled admin), `named-once` (no owner, but
    one was made before: named here, or the person who completed the browser setup, whom
    `resolve_owner` reads first, so a name written here would change nothing) or `none` (setup
    closed by `system` and no owner: this command may name one)."""
    from crewhub_loops.domain.agent_validation import owner_problem
    from crewhub_loops.domain.tx import Tx

    if st.get(conn, st.STATE) != "closed":
        return "setup-open"
    if owner_problem(Tx(conn), owner.resolve_owner(conn, settings)) is None:
        return "present"
    if st.get(conn, owner.OWNER_NAMED) is not None or owner.completed_by(conn) is not None:
        return "named-once"
    return "none"


_FIXED = {"present": ALREADY, "setup-open": SETUP_OPEN}


def name_owner(
    db: Database,
    user_id: str,
    *,
    read_password: Callable[[], str],
    out: Callable[[str], None],
    sleep: Callable[[float], None],
    no_admin_sentence: str,
    named_once_sentence: str,
    settings: Settings | None = None,
) -> int:
    """The whole road after the host checks: OK or REFUSED; a refusal changes nothing."""
    settings = settings or owner_settings()
    refusals = {**_FIXED, "named-once": named_once_sentence}
    with db.exclusive("command line: one read of the owner's name state") as conn:
        word = answer(conn, settings)
    if word != "none":
        out(refusals[word])
        return REFUSED
    if _admins_with_password(db) == 0:
        out(no_admin_sentence)
        return REFUSED
    auth = AuthService(db)
    candidate = user_id.strip().lower()
    row = auth.store.get_user(candidate) if PRINCIPAL_ID_RE.match(candidate) else None
    for attempt in range(TRIES):
        password = read_password()
        proved = auth.check_password(row, password)
        del password
        if proved and row is not None and row.role == "admin" and not row.disabled:
            return _write(db, settings, refusals, row.id, row.cred_version, out)
        out(NOT_PROVED)
        sleep(PAUSE_S)
        if attempt == TRIES - 1:
            out(TOO_MANY)
    return REFUSED


def _write(
    db: Database,
    settings: Settings,
    refusals: dict[str, str],
    user_id: str,
    cred_version: int,
    out: Callable[[str], None],
) -> int:
    from crewhub_loops.domain.audit import record
    from crewhub_loops.domain.tx import Tx

    with db.write() as conn:
        word = answer(conn, settings)  # the same question, now under the write lock
        if word != "none":
            out(refusals[word])  # a second run, or an owner made while this one asked
            return REFUSED
        current = conn.execute(
            "SELECT role, disabled, cred_version FROM users WHERE principal_id = ?", (user_id,)
        ).fetchone()
        if (
            current is None
            or current["role"] != "admin"
            or current["disabled"]
            or current["cred_version"] != cred_version
        ):
            out(
                NOT_PROVED
            )  # changed while the password was checked: the proof is for another account state
            return REFUSED
        if user_id in owner.NOT_OWNERS:  # CL-752: LAST, before anything is written
            out(NEVER_OWNER)
            return REFUSED
        conn.execute(
            # never ON CONFLICT: a row there was a refusal above
            "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
            (owner.OWNER_NAMED, user_id, now_iso()),
        )
        record(
            Tx(conn),
            actor_id=user_id,
            action=ACTION,
            target_id=user_id,
            outcome="changed",
            evidence={"before": "none", "proof": "password", "via": "host"},
        )
    out(DONE.format(id=user_id))
    return OK
