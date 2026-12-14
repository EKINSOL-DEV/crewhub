"""In-process wake-up for event streams: writers bump a version after commit, streams wait on it.

Writers run in worker threads, streams in the event loop, so waiters are woken with
`call_soon_threadsafe`. A stream reads `version`, queries the DB, then `wait_change(version)`;
a commit in between has already bumped the version, so the wait returns at once.
"""

import asyncio
import threading
import weakref
from contextlib import suppress

_BUSES: "weakref.WeakSet[Bus]" = (
    weakref.WeakSet()
)  # every bus of this process, so the server's exit hook reaches them without the app's state


def close_all() -> None:
    """The server is stopping (CL-274): close every bus, which wakes every open event stream so
    it ends at once. Safe to call twice and with no bus."""
    for bus in list(_BUSES):
        bus.close()


class Bus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._version = 0
        self._last_seq = 0
        self._closing = False
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        _BUSES.add(self)

    @property
    def closing(self) -> bool:
        """The server is shutting down: a stream ends instead of waiting for the next change."""
        return self._closing

    def close(self) -> None:
        """Set `closing` and wake every waiter (as `notify`, without a new version). Idempotent."""
        with self._lock:
            self._closing = True
            waiters, self._waiters = self._waiters, []
        for loop, event in waiters:
            with suppress(RuntimeError):  # that loop is closed: nobody is waiting any more
                loop.call_soon_threadsafe(event.set)

    @property
    def version(self) -> int:
        return self._version

    @property
    def last_seq(self) -> int:
        return self._last_seq

    def notify(self, seq: int) -> None:
        """Called after a commit that wrote events; `seq` is the highest seq of that commit."""
        with self._lock:
            self._version += 1
            self._last_seq = max(self._last_seq, seq)
            waiters, self._waiters = self._waiters, []
        for loop, event in waiters:
            with suppress(RuntimeError):  # that loop is closed: nobody is waiting any more
                loop.call_soon_threadsafe(event.set)

    async def wait_change(self, since: int, timeout: float) -> int:
        """Return the current version once it differs from `since`, or after `timeout` seconds."""
        event = asyncio.Event()
        with self._lock:
            if self._version != since or self._closing:
                return self._version
            self._waiters.append((asyncio.get_running_loop(), event))
        try:
            await asyncio.wait_for(event.wait(), timeout)
        except TimeoutError:
            pass
        finally:
            with self._lock:
                self._waiters = [w for w in self._waiters if w[1] is not event]
        return self._version
