#!/usr/bin/env python3
"""Free TCP ports for one run of the e2e (check.sh, CL-164). Standard library only.

    free_ports.py <n> [--avoid PORT...]      prints n distinct free ports on 127.0.0.1, one per line
    free_ports.py --wait <url> <pid> <seconds>   0 once the url answers, 3 if the server <pid> died first, 1 on timeout

Each port is handed out by the kernel (bind to port 0), so two runs side by side get different ones; the sockets stay
open until all n are chosen (no two of the n are the same) and are closed just before the print. Never 8091-8099 or 9443
(DEV-RULES: those are the deployed stack's), and never a port in --avoid (one the caller already fixed).
There is a window between this script and the server that takes the port: check.sh starts the servers right after the
pick and, if one does not get its port ('address in use'), picks again and retries (3 tries); it never runs against the
wrong server.
"""

import socket
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

FORBIDDEN = frozenset({*range(8091, 8100), 9443})


def ephemeral() -> Iterator[tuple[int, socket.socket]]:
    """(port, the open socket holding it), as the kernel gives them."""
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        yield s.getsockname()[1], s


def pick(n: int, avoid: frozenset[int] = frozenset(), source: Iterator[tuple[int, socket.socket]] | None = None) -> list[int]:
    held: list[socket.socket] = []
    ports: list[int] = []
    try:
        for port, sock in source if source is not None else ephemeral():
            if port in FORBIDDEN or port in avoid or port in ports:
                sock.close()
                continue
            ports.append(port)
            held.append(sock)
            if len(ports) == n:
                return ports
        raise RuntimeError("the port source ran dry")
    finally:
        for s in held:
            s.close()


# -- --wait: is the server this run just started up? (CL-164)
def _dead(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return True


def wait_ready(url: str, pid: int, timeout: float) -> int:
    """0 once `url` answers (status < 500); 3 if the server process `pid` is gone (it did not get the port); 1 on timeout."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if _dead(pid):
            return 3
        try:
            with urllib.request.urlopen(url, timeout=2) as r:  # noqa: S310
                if r.status < 500:
                    return 0
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return 0
        except OSError:
            pass
        time.sleep(0.2)
    return 1


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--wait":
        if len(argv) != 4 or not argv[2].isdigit():
            print(__doc__)
            return 2
        return wait_ready(argv[1], int(argv[2]), float(argv[3]))
    if not argv or not argv[0].isdigit() or int(argv[0]) < 1:
        print(__doc__)
        return 2
    avoid: set[int] = set()
    if "--avoid" in argv:
        avoid = {int(a) for a in argv[argv.index("--avoid") + 1 :] if a.isdigit()}
    print("\n".join(str(p) for p in pick(int(argv[0]), frozenset(avoid))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
