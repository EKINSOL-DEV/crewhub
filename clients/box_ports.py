"""A port a test box OWNS (CL-166): picked in a range below the kernel's ephemeral ports, bound once to prove it is free, and then RESERVED for the
test with a lock file that every other test run on this machine (the builders' lanes share one unix user and one port range) takes the same way.

Why not "bind, close, use": between the close and the moment the installer (or the fake docker) binds the port again, another process can take it
(seen as "port 25554 was taken after it was checked" under load, with a dozen lanes picking from the same 12000 ports). A lock file is held with
`flock` until the test is done (the kernel drops it when the process dies, so a killed run leaves nothing behind), and a port whose lock another test
holds is never picked. The lock directory is the REAL user's cache (from the password database, not `$HOME`, which each test gets privately), so
the lanes see each other; it holds only empty files named by port.
"""

import fcntl
import os
import pwd
import random
import socket
from pathlib import Path

FIRST, LAST = 20000, 31999  # below the kernel's ephemeral range (32768 and up)


def lock_dir() -> Path:
    base = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".cache" / "chl-test-ports"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    return base


class OwnedPort:
    """`port`, held until `release()` (a fixture's teardown). Not released by garbage collection: the lock is the file descriptor."""

    def __init__(self, port: int, fd: int) -> None:
        self.port = port
        self._fd = fd

    def release(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)  # closing drops the flock; the (empty) file stays, it is the same name next time
            self._fd = -1


def own_port(rng: random.Random | None = None) -> OwnedPort:
    """A free port nobody else's test holds: locked first (non-blocking), then proved free by a bind on loopback the way the installer binds (a port in TIME_WAIT after another test's server stopped is not free for it), then returned still locked."""
    pick = (rng or random).randrange
    directory = lock_dir()
    for _ in range(2000):
        port = FIRST + pick(LAST - FIRST + 1)
        fd = os.open(directory / str(port), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)  # another test owns it
            continue
        with socket.socket() as probe:  # NO SO_REUSEADDR, as the installer binds: a port a stopped test's server just left (TIME_WAIT) is refused by it
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                os.close(fd)  # something that is not a test uses it
                continue
        return OwnedPort(port, fd)
    raise RuntimeError("no free port in the test range: something holds them all")
