#!/usr/bin/env python3
"""`crewhub-wait-ready FILE SECONDS` (CL-536 slice 6): the ExecStartPre of the job units. It waits, at most SECONDS (1 to 600), for FILE, the file the API writes into `XS/run`
when the keys of this machine and of the agents exist (`keys-ready`). Exit 0: the file is there (a plain file of this user, no link). Exit 1: it did not appear in time; the unit then
fails its start and `Restart=on-failure` starts it again after a growing pause, so a missing key is a RETRY, never a permanent stop. It only looks: it creates nothing, reads nothing
from the file, prints one fixed line on failure. Standard library only."""

from __future__ import annotations

import os
import stat
import sys
import time
from collections.abc import Callable

EXIT_OK, EXIT_NOT_YET, EXIT_USAGE = 0, 1, 2


def is_ready(path: str) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()


def main(argv: list[str], *, now: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep, look: Callable[[str], bool] = is_ready) -> int:
    if len(argv) != 2 or not argv[1].isdigit() or not 1 <= int(argv[1]) <= 600 or not os.path.isabs(argv[0]):
        print("usage: crewhub-wait-ready <absolute file> <seconds 1-600>", file=sys.stderr)
        return EXIT_USAGE
    path, deadline = argv[0], now() + int(argv[1])
    while True:
        if look(path):
            return EXIT_OK
        if now() >= deadline:
            print("crewhub-wait-ready: the service has not said that its keys exist yet; the unit is started again in a moment", file=sys.stderr)
            return EXIT_NOT_YET
        sleep(1.0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
