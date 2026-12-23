"""CL-768 line 5: an install that recorded other computers says, at every start, that it runs on
this computer only.

- **The API's log:** ONE warning line with the count (`NOT_LOCAL_COUNT`); no label, no id.
- **`crewhub service status`** (the service profile only): a word-only file `hosts-state` in the run
  folder holds `others N`; `clients/service_cmd.py` prints one yellow line from it. It is written
  as `owner-state` is (`auth/owner.py`): an exclusive temporary file, then one rename. It is REMOVED
  when there are no other computers and on any doubt, so an old count is never kept.

The count is `domain.hosts.other_computers`: the `deploy-folders` row is not another computer.
Never raises and never waits: a start goes on whatever happens here.
"""

import logging
import os
from pathlib import Path

from crewhub_loops.auth.hosts import NOT_LOCAL_COUNT
from crewhub_loops.db.connection import Database
from crewhub_loops.fault_record import outside
from crewhub_loops.settings import Settings

log = logging.getLogger(__name__)

STATE_FILE = "hosts-state"
UNREADABLE = "hosts: the other computers could not be counted, nothing is said"
UNWRITTEN = "hosts: the hosts state file was not written"


def write_state_file(folder: Path, others: int) -> None:
    """`others N` alone, put in place by one rename. The temporary file is created EXCLUSIVELY
    (`O_EXCL` with `O_NOFOLLOW`, 0600): anything already at its name is an `OSError` here, never a
    wait and never someone else's file."""
    temp = folder / f".{STATE_FILE}.{os.getpid()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    outside()
    fd = os.open(temp, flags, 0o600)  # from here on the file at `temp` is THIS run's own
    try:
        try:
            os.write(fd, f"others {others}\n".encode())
        finally:
            os.close(fd)
        os.replace(temp, folder / STATE_FILE)
    except OSError:
        try:
            os.unlink(temp)  # our own leftover, by its literal name
        except OSError:
            pass
        raise


def remove_state_file(folder: Path) -> bool:
    """True when no state file is left (removed, or there was none). Never raises."""
    outside()
    try:
        os.unlink(folder / STATE_FILE)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def announce(db: Database, settings: Settings) -> int | None:
    """At every start: the line when other computers are recorded, and on the service profile the
    state file (written with the count, or removed when there is none or on a doubt)."""
    from crewhub_loops.domain.hosts import other_computers  # no import cycle at load

    folder = settings.socket_path.parent
    try:
        others = other_computers(db)
    except Exception:  # noqa: BLE001 - a start never stops on this line
        log.warning(UNREADABLE)
        if settings.service_profile:
            remove_state_file(folder)
        return None
    if others > 0:
        log.warning(NOT_LOCAL_COUNT.format(n=others))
    if settings.service_profile:
        if others == 0:
            remove_state_file(folder)
        else:
            try:
                write_state_file(folder, others)
            except OSError:
                log.warning(UNWRITTEN)
                remove_state_file(folder)
    return others
