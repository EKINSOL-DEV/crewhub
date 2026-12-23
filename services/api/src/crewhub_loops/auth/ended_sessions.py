"""CL-963: sessions that somebody ended while the database could not write that.

Everything that judges a session asks here first (`AuthStore.get_session`, `session_alive`, the
password change, the terminal view), so such a session is refused at once. In memory: a restart
before there is room forgets it, which is why the page says to change the password later. Random
tokens, so one set for the process is enough."""

import logging
import threading

log = logging.getLogger(__name__)

# Only a session that is still in the database can be ended here, and a full disk opens no new one
MAX = 10_000
_lock = threading.Lock()
_ended: set[str] = set()


def remember(token_hash: str) -> None:
    with _lock:
        if len(_ended) < MAX:
            _ended.add(token_hash)
            return
    log.error("%d ended sessions wait to be removed: one more is not remembered", MAX)


def is_ended(token_hash: str) -> bool:
    """Ask BEFORE the row is read: what is no longer here, is gone from the database."""
    return token_hash in _ended


def waiting() -> list[str]:
    with _lock:
        return list(_ended)


def removed(token_hashes: list[str]) -> None:
    with _lock:
        _ended.difference_update(token_hashes)
