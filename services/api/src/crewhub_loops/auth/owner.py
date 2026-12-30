"""The owner id of the DESKTOP app is the id of whoever completed first-run setup (CL-327).

Only with `Settings.owner_from_setup` (set by the desktop sidecar, nothing else). The source is
`meta.setup_completed_by`, written once, in the transaction that creates the first admin
(`AuthStore.complete_setup`); `system` (a database closed by seed or migration) is not an owner.
Before the first account `settings.owner_user_id` is the placeholder and no owner act is possible
(no enabled admin exists). With the flag off nothing here changes anything.

Two places keep the value: the process's `Settings` object (`state.settings`, read by the routes)
and the environment (`Settings()` is also built fresh by a few domain functions and by the
`provision` process). `adopt` sets both and nothing else.
"""

import logging
import os
import sqlite3
from pathlib import Path
from typing import Literal

from crewhub_loops.auth import setup_token as st
from crewhub_loops.db.connection import Database
from crewhub_loops.fault_record import outside
from crewhub_loops.ids import (
    NOT_OWNERS as NOT_OWNERS,  # re-exported: piece B and the tests read owner.NOT_OWNERS
)
from crewhub_loops.ids import PRINCIPAL_ID_RE
from crewhub_loops.settings import Settings

# NOT_OWNERS (`ids.py`): the ids that can never be an owner (CL-752: also the built-in owner id).

log = logging.getLogger(__name__)

# CL-491 (PR A): an install whose setup is CLOSED and whose owner id in force names no enabled admin
# has NO owner (the owner features are off). It says so: one line at every start, and on the service
# profile the state word in a host-private file of its run folder, which `crewhub service status`
# reads. Only the word, never an id. Nothing is refused and nothing is written to the database.
STATE_FILE = "owner-state"
OwnerState = Literal["present", "none", "setup-open"]
NONE_SERVICE = (
    "this install has no owner: restarting, renaming and confirming agents are off. An admin of"
    " this install names the owner on this computer with: crewhub service owner <id>"
)
NONE_SERVER = (
    "this install has no owner: CHL_OWNER_USER_ID names no enabled admin here ({why}). Set it to"
    " the id of an enabled admin and restart."
)
_WHY = {
    "missing": "missing",
    "not_admin": "not an admin",
    "disabled": "disabled",
    "reserved": "a reserved id, never an owner",
}


def completed_by(reader: Database | sqlite3.Connection) -> str | None:
    """The id that completed setup, when it is a person's id; else None."""
    value = st.get(reader, st.COMPLETED_BY)
    if value is None or not PRINCIPAL_ID_RE.match(value) or value in NOT_OWNERS:
        return None
    return value


# CL-491 (PR B): the meta key `crewhub service owner <id>` writes, once, on an install that had NO
# owner (setup closed by `system`): the id of an enabled admin who proved it with their password.
OWNER_NAMED = "owner_named"


def named(reader: Database | sqlite3.Connection) -> str | None:
    """The owner named on the host (`auth/owner_name.py`), when it is a person's id; else None."""
    value = st.get(reader, OWNER_NAMED)
    if value is None or not PRINCIPAL_ID_RE.match(value) or value in NOT_OWNERS:
        return None
    return value


def resolve_owner(reader: Database | sqlite3.Connection, settings: Settings) -> str:
    """The owner id for this process: the configured one, unless the flag is on: then the person
    who completed setup, else the person named on the host (CL-491), else the configured one."""
    if not settings.owner_chosen_at_setup:
        return settings.owner_user_id
    return completed_by(reader) or named(reader) or settings.owner_user_id


def adopt(settings: Settings, user_id: str) -> None:
    """Make `user_id` the owner id of this process (flag on only): the settings object and the
    environment agree, so a fresh `Settings()` reads the same."""
    if not settings.owner_chosen_at_setup:
        return
    settings.owner_user_id = user_id
    os.environ["CHL_OWNER_USER_ID"] = user_id


def apply(settings: Settings, reader: Database | sqlite3.Connection) -> str:
    """`adopt` what the database says (a start after setup, the `provision` process); returns the
    owner id now in force."""
    owner = resolve_owner(reader, settings)
    if owner != settings.owner_user_id:
        adopt(settings, owner)
    return owner


def owner_state(db: Database, settings: Settings) -> tuple[OwnerState, str | None]:
    """`setup-open` while setup is not closed (the install waits for its first account, as
    before); else `present` when the owner id in force is an enabled admin, or `none` with the
    reason of `owner_problem` (`missing`, `not_admin`, `disabled`). Read only."""
    from crewhub_loops.domain.agent_validation import owner_problem  # no import cycle at load

    if st.get(db, st.STATE) != "closed":
        return "setup-open", None
    problem = owner_problem(db, resolve_owner(db, settings))
    return ("present", None) if problem is None else ("none", problem)


UNREADABLE = "owner: the owner state could not be read, nothing is said"
UNWRITTEN = "owner: the owner state file was not written, nothing is said"
# CL-491 (PR B, from A's review): the removal is best effort, so the line says what happened
LEFT = {
    True: "no state file is left",
    False: "an old state file could not be removed (crewhub service status may show an old word)",
}


def write_state_file(folder: Path, word: OwnerState) -> None:
    """The word alone (no id), put in place by one rename (as `write_ready` does). The temporary
    file is created EXCLUSIVELY (`O_EXCL` with `O_NOFOLLOW`, 0600): anything already at its name
    (a FIFO, whose open for writing would block; a link; a regular file, which would keep ITS mode)
    is an `OSError` here, never a wait and never someone else's file."""
    temp = folder / f".{STATE_FILE}.{os.getpid()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    outside()
    fd = os.open(temp, flags, 0o600)  # from here on the file at `temp` is THIS run's own
    try:
        try:
            os.write(fd, f"{word}\n".encode())
        finally:
            os.close(fd)
        os.replace(temp, folder / STATE_FILE)
    except OSError:
        try:
            os.unlink(temp)  # our own leftover, by its literal name: a later start must not find it
        except OSError:
            pass
        raise


def remove_state_file(folder: Path) -> bool:
    """Fail quiet: no state file, so `crewhub service status` prints nothing new. True when no
    state file is left (removed, or there was none); False when it could not be removed (a run
    folder without write permission). Never raises."""
    outside()
    try:
        os.unlink(folder / STATE_FILE)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def announce(db: Database, settings: Settings) -> OwnerState | None:
    """At every start (`setup`) and when setup completes: the `none` line once, and on the service
    profile the state file. The desktop app is not touched (it chooses its owner at setup and sets
    its own placeholder). Never raises and never waits: a start goes on whatever happens here. On
    any doubt (the check could not be read, the file could not be written) the service profile's
    state file is REMOVED, so an old `none` is never kept on a doubt."""
    if settings.owner_from_setup and not settings.service_profile:
        return None
    folder = settings.socket_path.parent
    try:
        word, problem = owner_state(db, settings)
    except Exception:  # noqa: BLE001 - a start never stops on this line
        if settings.service_profile:
            log.warning("%s: %s", UNREADABLE, LEFT[remove_state_file(folder)])
        else:
            log.warning(UNREADABLE)
        return None
    if word == "none":
        if settings.service_profile:
            log.warning(NONE_SERVICE)
        else:
            log.warning(NONE_SERVER.format(why=_WHY.get(problem or "", "missing")))
    if settings.service_profile:
        try:
            write_state_file(folder, word)
        except OSError:
            log.warning("%s: %s", UNWRITTEN, LEFT[remove_state_file(folder)])
    return word
